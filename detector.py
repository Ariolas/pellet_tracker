"""Machine à états de détection de remplissage + apprentissage adaptatif.

Ce module ne contient AUCUN import de Home Assistant : il est testable
unitairement (pytest) en manipulant directement des mesures et timestamps.

Principe :
  IDLE ──(hausse > bruit)──► HAUSSE ──(plus de variation pendant
  duree_stabilisation)──► evenement « remplissage » avec delta
  Un delta ≈ delta_un_sac (tolérance adaptative) sur une hausse RAPIDE
  (≤ fenetre_hausse_s) → comptage automatique ; sinon → « partiel » (notification).
  Une hausse longue (plusieurs sacs) n'est JAMAIS annulée : elle est confirmée
  après stabilisation, avec une confiance réduite (décision « partiel »).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Optional


class Etat(Enum):
    """États de la machine à états."""
    VEILLE = auto()        # suivi passif du niveau
    HAUSSE = auto()        # hausse rapide détectée, on attend la stabilisation
    STABILISATION = auto() # plus de hausse, chrono de confirmation lancé


class Decision(str, Enum):
    """Décision prise pour un événement de remplissage."""
    AUTO = "auto"        # delta ≈ 1 sac → comptage automatique
    PARTIEL = "partiel"   # delta hors fenêtre → notification avec boutons
    BRUIT = "bruit"      # delta finalement trop faible → ignoré


@dataclass
class ResultatRemplissage:
    """Émis quand un remplissage est confirmé (fin de stabilisation)."""
    niveau_avant: float   # % au moment où la hausse a commencé
    niveau_apres: float   # % à la confirmation
    delta: float         # variation en %
    decision: Decision


@dataclass
class EvenementRemplissage(ResultatRemplissage):
    """Événement persisté : date + décision + niveaux."""
    timestamp: float = field(default_factory=time.time)
    confirme: Optional[bool] = None  # None=auto, True/False = réponse utilisateur


class DetecteurRemplissage:
    """Machine à états unique de détection de remplissage.

    Args:
        delta_un_sac: % gagné pour un sac (valeur calibrée, affinée ensuite).
        seuil_bruit_pct: variations ≤ seuil considérées comme du bruit.
        duree_stabilisation_s: silence requis (s) avant de confirmer.
        fenetre_hausse_s: durée max de la hausse effective pour garder la
            confiance AUTO ; au-delà, la décision passe en PARTIEL (notification).
    """

    def __init__(
        self,
        delta_un_sac: float,
        seuil_bruit_pct: float = 1.5,
        duree_stabilisation_s: float = 180.0,
        fenetre_hausse_s: float = 120.0,
        apprentissage: Optional["ApprentissageAdaptatif"] = None,
    ) -> None:
        self.delta_un_sac = delta_un_sac
        self.seuil_bruit = seuil_bruit_pct
        self.duree_stabilisation = duree_stabilisation_s
        self.fenetre_hausse_s = fenetre_hausse_s
        self.apprentissage = apprentissage or ApprentissageAdaptatif(delta_un_sac)

        self._etat = Etat.VEILLE
        self._initialise = False                     # une première mesure a-t-elle été reçue ?
        self._niveau_avant: float = 0.0   # référence au début de la hausse
        self._dernier_niveau: float = 0.0  # dernier niveau vu
        self._t_debut_hausse: float = 0.0
        self._t_derniere_variation: float = 0.0

    # --- État courant (exposé au binary_sensor) ---
    @property
    def remplissage_en_cours(self) -> bool:
        return self._etat != Etat.VEILLE

    @property
    def etat(self) -> Etat:
        return self._etat

    @property
    def niveau_actuel(self) -> Optional[float]:
        """Dernier niveau valide vu (None avant la première mesure)."""
        return self._dernier_niveau if self._initialise else None

    @property
    def t_derniere_variation(self) -> float:
        """Horodatage de la dernière hausse (pour planifier le timer)."""
        return self._t_derniere_variation

    def confirmer_si_stable(self, timestamp: Optional[float] = None) -> Optional[ResultatRemplissage]:
        """Confirmation par timer : appelé même si le capteur n'émet plus.

        Le capteur ESPHome (heartbeat + median) peut cesser d'émettre après
        la stabilisation ; sans ce point d'entrée pour un timer externe,
        l'événement ne serait jamais confirmé.
        """
        if timestamp is None:
            timestamp = time.time()
        if self._etat != Etat.HAUSSE:
            return None
        if timestamp - self._t_derniere_variation >= self.duree_stabilisation:
            return self._confirmer(self._dernier_niveau, timestamp)
        return None

    # --- Classification d'un delta ---
    def classer_delta(self, delta: float) -> Decision:
        """Classe un delta confirmé grâce à la tolérance adaptative."""
        if delta <= self.seuil_bruit:
            return Decision.BRUIT
        tolerance = self.apprentissage.tolerance()
        if abs(delta - self.apprentissage.delta_un_sac) <= tolerance:
            return Decision.AUTO
        return Decision.PARTIEL

    # --- Alimentation de la machine ---
    def traiter_mesure(self, niveau_pct: float, timestamp: Optional[float] = None) -> Optional[ResultatRemplissage]:
        """Traite une nouvelle mesure du niveau (%).

        Retourne un ResultatRemplissage quand un remplissage est confirmé,
        sinon None. `timestamp` en epoch secondes (monotone côté appelant).
        """
        if timestamp is None:
            timestamp = time.time()
        niveau = float(niveau_pct)
        # Ignorer les valeurs invalides du capteur (indisponible, NaN)
        if niveau < 0 or niveau > 100 or math.isnan(niveau):
            return None

        # Première mesure : initialisation de la référence
        # (flag plutôt que `== 0.0` : un niveau réel de 0 % est valide)
        if not self._initialise:
            self._initialise = True
            self._dernier_niveau = niveau
            return None

        variation = niveau - self._dernier_niveau
        self._dernier_niveau = niveau

        if self._etat == Etat.VEILLE:
            if variation > self.seuil_bruit:
                # Début d'une hausse rapide potentielle
                self._etat = Etat.HAUSSE
                self._niveau_avant = niveau - variation
                self._t_debut_hausse = timestamp
                self._t_derniere_variation = timestamp
            return None

        if self._etat == Etat.HAUSSE:
            if variation > 0:
                # La hausse continue : on repousse le chrono de stabilisation.
                # PAS d'annulation ici : un remplissage long (plusieurs sacs
                # versés lentement, durée > fenetre_hausse_s) reste valide.
                # La fenêtre ne sert plus qu'à réduire la confiance dans
                # _confirmer (AUTO → PARTIEL au-delà de la fenêtre).
                self._t_derniere_variation = timestamp
                return None
            if timestamp - self._t_derniere_variation >= self.duree_stabilisation:
                # Hausse arrêtée et stable depuis assez longtemps → confirmation
                return self._confirmer(niveau, timestamp)
            return None

        return None  # (état STABILISATION non utilisé séparément, réservé)

    def _confirmer(self, niveau_apres: float, timestamp: float) -> ResultatRemplissage:
        """Confirme un remplissage et réinitialise la machine."""
        delta = niveau_apres - self._niveau_avant
        decision = self.classer_delta(delta)
        if (
            decision == Decision.AUTO
            and self._t_derniere_variation - self._t_debut_hausse > self.fenetre_hausse_s
        ):
            # Hausse effective longue (> fenetre_hausse_s), même avec delta ≈ 1 sac :
            # confiance réduite → PARTIEL (notification) au lieu du comptage auto.
            decision = Decision.PARTIEL
        self._etat = Etat.VEILLE
        resultat = ResultatRemplissage(
            niveau_avant=self._niveau_avant,
            niveau_apres=niveau_apres,
            delta=round(delta, 2),
            decision=decision,
        )
        return resultat


class ApprentissageAdaptatif:
    """Apprentissage de `delta_un_sac` par EMA + tolérance adaptative.

    - delta_un_sac affiné par moyenne mobile exponentielle (EMA, alpha).
    - tolérance = max(plancher, k * écart-type glissant des N derniers deltas
      confirmés) → fenêtre adaptative autour de delta_un_sac.
    """

    def __init__(
        self,
        delta_un_sac: float,
        alpha: float = 0.30,
        fenetre_std: int = 10,
        tolerance_min: float = 1.5,
        facteur_std: float = 2.0,
    ) -> None:
        self.delta_un_sac = float(delta_un_sac)
        self.alpha = float(alpha)
        self.fenetre_std = int(fenetre_std)
        self.tolerance_min = float(tolerance_min)
        self.facteur_std = float(facteur_std)
        self.deltas_confirmes: list[float] = []

    def confirmer(self, delta: float) -> float:
        """Enregistre un delta confirmé (sac réel) et affine l'EMA.

        Retourne la nouvelle valeur de delta_un_sac.
        """
        delta = float(delta)
        # EMA : la valeur apprise glisse lentement vers le delta observé
        self.delta_un_sac = round(
            self.alpha * delta + (1 - self.alpha) * self.delta_un_sac, 3
        )
        self.deltas_confirmes.append(delta)
        if len(self.deltas_confirmes) > self.fenetre_std:
            self.deltas_confirmes.pop(0)
        return self.delta_un_sac

    def tolerance(self) -> float:
        """Tolérance courante : plancher minimal OU k * écart-type glissant."""
        if len(self.deltas_confirmes) < 2:
            return self.tolerance_min
        moy = sum(self.deltas_confirmes) / len(self.deltas_confirmes)
        var = sum((d - moy) ** 2 for d in self.deltas_confirmes) / len(self.deltas_confirmes)
        return max(self.tolerance_min, round(self.facteur_std * math.sqrt(var), 3))

    def reinitialiser(self, delta_un_sac: float) -> None:
        """Réinitialise l'apprentissage (service reset_learning)."""
        self.delta_un_sac = float(delta_un_sac)
        self.deltas_confirmes.clear()


class ActionAlerte(str, Enum):
    """Action déclenchée par l'alerte de niveau bas."""

    ALERTE = "alerte"   # franchissement descendant du seuil
    RAPPEL = "rappel"   # rappel périodique, niveau toujours sous le seuil


class AlerteNiveauBas:
    """Alerte de niveau bas : franchissement descendant + hystérésis + rappels.

    Machine PURE (aucun import HA, testable unitairement) : le coordinateur
    lui transmet chaque niveau (%) avec l'horodatage, elle retourne l'action
    à notifier (ou None) et fait évoluer son état interne.

    Règles :
      - franchissement : niveau < seuil alors que l'alerte n'est pas armée
        → ActionAlerte.ALERTE ;
      - réarmement : niveau >= seuil + hystérésis → l'alerte se désarme.
        La bande morte [seuil, seuil + hystérésis[ ne fait RIEN : ni alerte
        (une mesure au-dessus du seuil ne déclenche pas) ni réarmement
        (un capteur bruité oscillant autour du seuil ne fait pas de rafale) ;
      - rappel : armée, niveau < seuil, répétition activée et intervalle
        écoulé depuis le dernier envoi → ActionAlerte.RAPPEL.

    L'état (armé + horodatage du dernier envoi) est persistable en JSON via
    vers_dict() / restaurer() : un redémarrage sous le seuil ne repart pas
    d'un état vierge (pas d'alerte « neuve » fantôme ; les rappels reprennent
    à leur échéance).
    """

    def __init__(
        self,
        seuil_pct: float,
        hysteresis_pct: float,
        repetition: bool,
        interval_rappel_s: float,
        actif: bool,
    ) -> None:
        self.seuil = float(seuil_pct)
        self.hysteresis = float(hysteresis_pct)
        self.repetition = bool(repetition)
        self.interval_rappel_s = float(interval_rappel_s)
        self.actif = bool(actif)
        self._arme = False                        # franchissement en cours (sous le seuil)
        self._dernier_envoi: Optional[float] = None  # horodatage du dernier envoi

    @property
    def arme(self) -> bool:
        """Alerte armée : niveau passé sous le seuil, pas encore réarmée."""
        return self._arme

    def traiter(self, niveau_pct: float, maintenant: float) -> Optional[ActionAlerte]:
        """Traite un niveau (%) à l'instant `maintenant` (epoch secondes).

        Retourne l'action à notifier (ALERTE au franchissement, RAPPEL à
        l'échéance), ou None. Met à jour l'état interne : l'appelant persiste
        via vers_dict() quand l'état a changé (comparaison avant/après).
        """
        if not self.actif:
            return None
        niveau = float(niveau_pct)
        if niveau >= self.seuil + self.hysteresis:
            # Remontée franche au-dessus de seuil + hystérésis : réarmement,
            # retour au silence.
            self._arme = False
            return None
        if not self._arme and niveau < self.seuil:
            # Franchissement descendant : niveau SOUS le seuil → alerte.
            self._arme = True
            self._dernier_envoi = maintenant
            return ActionAlerte.ALERTE
        # Déjà sous le seuil : rappel périodique si activé et échu. Double
        # garde : armé ET niveau réellement sous le seuil — une mesure dans
        # la bande morte ne rappelle pas.
        if (
            self._arme
            and niveau < self.seuil
            and self.repetition
            and self._dernier_envoi is not None
            and maintenant - self._dernier_envoi >= self.interval_rappel_s
        ):
            self._dernier_envoi = maintenant
            return ActionAlerte.RAPPEL
        return None

    def vers_dict(self) -> dict:
        """État persistable (.storage JSON) : armement + dernier envoi.

        Mêmes clés que l'historique (rétrocompatible avec les .storage
        écrits avant cette extraction).
        """
        return {
            "alerte_sous_seuil": self._arme,
            "alerte_dernier_envoi": self._dernier_envoi,
        }

    def restaurer(self, data: dict) -> None:
        """Restaure l'état depuis le dict persisté (clés historiques)."""
        self._arme = bool(data.get("alerte_sous_seuil", False))
        dernier = data.get("alerte_dernier_envoi")
        self._dernier_envoi = float(dernier) if dernier is not None else None


class ConvertisseurNiveau:
    """Convertit la mesure brute du capteur en % de remplissage.

    Le capteur peut être un télémètre : il renvoie la distance entre
    le capteur (en haut de cuve) et la surface des granulés. Plus la cuve
    se vide, plus la valeur augmente — le sens est donc inversé par
    rapport à un niveau classique.

    Args:
        valeur_vide: mesure du capteur quand la cuve est VIDE
                     (pour un télémètre : la distance la plus grande).
        valeur_pleine: mesure du capteur quand la cuve est PLEINE
                      (pour un télémètre : la distance la plus petite).

    La formule est indépendante de l'ordre des deux valeurs : elle
    fonctionne aussi pour un capteur dont la valeur augmente quand la
    cuve se remplit (ex. poids). Avec (100, 0), la conversion est
    l'identité — comportement inchangé pour un capteur en %.
    """

    def __init__(self, valeur_vide: float, valeur_pleine: float) -> None:
        self.valeur_vide = float(valeur_vide)
        self.valeur_pleine = float(valeur_pleine)

    @property
    def etendue(self) -> float:
        """Écart entre cuve vide et cuve pleine (signé, jamais nul ici)."""
        return self.valeur_vide - self.valeur_pleine

    def en_pct(self, mesure: float) -> float:
        """Retourne le % de remplissage, borné à [0, 100].

        Si les deux valeurs de référence sont égales (configuration
        incomplète), la mesure est retournée telle quelle plutôt que de
        diviser par zéro.
        """
        etendue = self.etendue
        if etendue == 0:
            return float(mesure)
        pct = (self.valeur_vide - float(mesure)) / etendue * 100.0
        # arrondi a 2 decimales : evite la poussiere de flottant issue de
        # la conversion (identite exacte en mode capteur %)
        return round(max(0.0, min(100.0, pct)), 2)

    def delta_niveau_vers_pct(self, delta: float) -> float:
        """Convertit un delta exprimé en niveau brut (ex. cm) en %.

        Le delta d'un sac est saisi en niveau brut : plus facile à
        mesurer (niveau avant remplissage - niveau après). La machine
        à états travaillant en %, la conversion se fait ici.
        """
        etendue = self.etendue
        if etendue == 0:
            return float(delta)
        return round(abs(float(delta)) / abs(etendue) * 100.0, 3)

    def delta_pct_vers_niveau(self, delta_pct: float) -> float:
        """Convertit un delta interne (%) en niveau brut, pour l'affichage."""
        etendue = self.etendue
        if etendue == 0:
            return float(delta_pct)
        return round(abs(float(delta_pct)) / 100.0 * abs(etendue), 3)


def formater_niveau(valeur: float) -> str:
    """Formate une valeur de niveau pour l'affichage : jusqu'à 3
    décimales significatives, zéros finaux retirés.

    L'unité du capteur peut être petite (ex. trémie de 0,5 en unité
    capteur) : une décimale unique y serait illisible (une hausse
    légitimement au-dessus du seuil de bruit s'afficherait « 0.0 »).
    Exemples : 3.7 → « 3.7 », 0.032 → « 0.032 », 8.0 → « 8 ».
    """
    texte = f"{float(valeur):.3f}".rstrip("0").rstrip(".")
    return texte or "0"
