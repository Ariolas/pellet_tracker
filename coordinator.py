"""Coordonnateur : écoute le capteur, anime le détecteur, déclenche les
notifications et met à jour les données exposées aux entités."""
from __future__ import annotations

import logging
import secrets
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Any, Optional

from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)

from .const import (
    CONF_NOTIFY, CONF_SEUIL_BRUIT, CONF_FENETRE_HAUSSE,
    CONF_DUREE_STABILISATION, CONF_ALPHA_EMA, CONF_FENETRE_STD,
    CONF_TOLERANCE_MIN, CONF_VALEUR_VIDE, CONF_VALEUR_PLEINE,
    CONF_ALERTE_NIVEAU, CONF_NIVEAU_ALERTE,
    CONF_HYSTERESIS_ALERTE, DEFAULT_HYSTERESIS_ALERTE,
    CONF_ALERTE_REPETITION, CONF_INTERVAL_RAPPEL,
    CONF_DELTA_UN_SAC,
    DEFAULT_SEUIL_BRUIT, DEFAULT_DUREE_STABILISATION,
    DEFAULT_FENETRE_HAUSSE, DEFAULT_ALPHA_EMA, DEFAULT_FENETRE_STD,
    DEFAULT_TOLERANCE_MIN, DEFAULT_DELTA_UN_SAC,
    DEFAULT_VALEUR_VIDE, DEFAULT_VALEUR_PLEINE,
    DEFAULT_NIVEAU_ALERTE, DEFAULT_INTERVAL_RAPPEL,
    EVENT_MOBILE_APP_ACTION,
    ACTION_ACQUITTER, ACTION_CORRECTION,
    ACTION_SAC_COMPLET, ACTION_SAC_PARTIEL, ACTION_FIN_DE_SAC,
    ACTION_REMPLISSAGE, ACTION_FAUX_POSITIF, ACTION_SEUIL_OUI, ACTION_SEUIL_NON,
    SEUIL_BRUIT_MAX, STORAGE_FLUSH_INTERVAL_S,
)
from .detector import (
    ActionAlerte, AlerteNiveauBas, ApprentissageAdaptatif, ConvertisseurNiveau,
    Decision, formater_niveau, DetecteurRemplissage, Etat, EvenementRemplissage,
    ResultatRemplissage,
)
from .storage import PelletStorage

_LOGGER = logging.getLogger(__name__)
_ACTIONS = (ACTION_ACQUITTER, ACTION_CORRECTION,
            ACTION_SAC_COMPLET, ACTION_SAC_PARTIEL, ACTION_FIN_DE_SAC,
            ACTION_REMPLISSAGE, ACTION_FAUX_POSITIF, ACTION_SEUIL_OUI, ACTION_SEUIL_NON)


def _cibles_notify(valeur: Any) -> list[str]:
    """Normalise la valeur de CONF_NOTIFY en liste de cibles.

    Historique : la valeur était une chaîne unique ; les flows récents
    produisent une liste (sélection multiple).
    """
    if valeur is None:
        return []
    if isinstance(valeur, str):
        return [valeur]
    return list(valeur)


class PelletCoordinator:
    """Centralise toute la logique de suivi pour une config entry.

    Modèle de comptage : un sac consommé est compté quand son
    REMPLISSAGE est constaté (détecté avec confiance → comptage auto,
    ou confirmé via les boutons de notification). La baisse du niveau
    n'est qu'une estimation, elle n'incrémente jamais le compteur.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.storage = PelletStorage(hass, entry.entry_id)

        # Paramètres de la config entry (avec valeurs par défaut)
        self.notify_targets = _cibles_notify(
            entry.options.get(CONF_NOTIFY, entry.data.get(CONF_NOTIFY))
        )
        seuil_bruit = entry.options.get(CONF_SEUIL_BRUIT, DEFAULT_SEUIL_BRUIT)
        duree_stab = entry.options.get(CONF_DUREE_STABILISATION, DEFAULT_DUREE_STABILISATION)
        fenetre_hausse = entry.options.get(CONF_FENETRE_HAUSSE, DEFAULT_FENETRE_HAUSSE)
        alpha = entry.options.get(CONF_ALPHA_EMA, DEFAULT_ALPHA_EMA)
        fenetre_std = entry.options.get(CONF_FENETRE_STD, DEFAULT_FENETRE_STD)
        tolerance_min = entry.options.get(CONF_TOLERANCE_MIN, DEFAULT_TOLERANCE_MIN)
        # Le capteur peut être un télémètre : la mesure brute est convertie
        # en % de remplissage avant d'alimenter la machine à états.
        valeur_vide = entry.options.get(
            CONF_VALEUR_VIDE, entry.data.get(CONF_VALEUR_VIDE, DEFAULT_VALEUR_VIDE)
        )
        valeur_pleine = entry.options.get(
            CONF_VALEUR_PLEINE, entry.data.get(CONF_VALEUR_PLEINE, DEFAULT_VALEUR_PLEINE)
        )
        # Alerte de niveau bas : franchissement descendant + rappels
        self.alerte_niveau_active = bool(entry.options.get(CONF_ALERTE_NIVEAU, False))
        self.niveau_alerte = entry.options.get(CONF_NIVEAU_ALERTE, DEFAULT_NIVEAU_ALERTE)
        self.alerte_repetition = bool(entry.options.get(CONF_ALERTE_REPETITION, False))
        self.interval_rappel = entry.options.get(CONF_INTERVAL_RAPPEL, DEFAULT_INTERVAL_RAPPEL)
        self.hysteresis_alerte = entry.options.get(CONF_HYSTERESIS_ALERTE, DEFAULT_HYSTERESIS_ALERTE)
        self.convertisseur = ConvertisseurNiveau(valeur_vide, valeur_pleine)
        # Le delta d'un sac est saisi en NIVEAU BRUT (mesurable directement :
        # niveau avant/après remplissage) et converti en % interne.
        delta_initial = entry.options.get(
            CONF_DELTA_UN_SAC, entry.data.get(CONF_DELTA_UN_SAC, DEFAULT_DELTA_UN_SAC)
        )
        delta_initial_pct = self.convertisseur.delta_niveau_vers_pct(delta_initial)

        self.data: dict[str, Any] = {}
        self.apprentissage = ApprentissageAdaptatif(
            delta_un_sac=delta_initial_pct,
            alpha=alpha,
            fenetre_std=fenetre_std,
            tolerance_min=tolerance_min,
        )
        self.detecteur = DetecteurRemplissage(
            delta_un_sac=delta_initial_pct,
            seuil_bruit_pct=seuil_bruit,
            duree_stabilisation_s=duree_stab,
            fenetre_hausse_s=fenetre_hausse,
            apprentissage=self.apprentissage,
        )
        self._listeners: list[Any] = []
        self._update_callbacks: list[Any] = []
        self._unsub_timer: Any = None  # timer de confirmation (capteur silencieux)
        self._dirty = False                # modifications non encore sauvegardées
        self._sauvegarde_en_cours = False  # une écriture .storage est en vol
        self._unsub_flush: Any = None      # timer du flush périodique
        # Alerte de niveau bas : la logique (franchissement, hystérésis, rappels)
        # vit dans AlerteNiveauBas (classe pure, testée unitairement) ; ici on
        # ne fait que câbler : niveaux → action → notification + persistance.
        self.alerte = AlerteNiveauBas(
            seuil_pct=self.niveau_alerte,
            hysteresis_pct=self.hysteresis_alerte,
            repetition=self.alerte_repetition,
            interval_rappel_s=self.interval_rappel * 60,
            actif=self.alerte_niveau_active,
        )

    # ------------------------------------------------------------------ setup
    async def async_setup(self) -> None:
        """Charge la persistance, restaure l'apprentissage, écoute le capteur."""
        self.data = await self.storage.async_charger()
        if self.data.get("delta_un_sac") is not None:
            # La valeur persistée est en % interne (apprentissage), pas en
            # niveau brut : elle se réapplique telle quelle.
            self.apprentissage.delta_un_sac = self.data["delta_un_sac"]
        self.apprentissage.deltas_confirmes = self.data.get("deltas_confirmes", [])
        # État d'alerte persisté : un redémarrage sous le seuil ne doit pas
        # repartir d'un état vierge et renvoyer une alerte « neuve ».
        # On restaure le franchissement et l'horodatage du dernier envoi :
        # la prochaine notification viendra du rappel périodique (le cas
        # échéant), pas d'un re-franchissement fantôme.
        self.alerte.restaurer(self.data)

        # Flush périodique des sauvegardes différées (flag dirty)
        self._unsub_flush = async_track_time_interval(
            self.hass, self._on_flush, timedelta(seconds=STORAGE_FLUSH_INTERVAL_S)
        )

        capteur = self.entry.data["sensor_niveau"]
        self._listeners.append(
            async_track_state_change_event(self.hass, [capteur], self._on_capteur)
        )
        # Amorçage avec l'état courant du capteur : sans cela, le niveau
        # resterait None/0 jusqu'au premier changement d'état après redémarrage
        etat_capteur = self.hass.states.get(capteur)
        if etat_capteur is not None and etat_capteur.state not in ("unknown", "unavailable"):
            try:
                niveau_pct = self.convertisseur.en_pct(float(etat_capteur.state))
                self.detecteur.traiter_mesure(niveau_pct, time.time())
                # Alerte dès l'amorçage si le niveau est déjà sous le seuil
                self._gerer_alerte_niveau(niveau_pct)
            except ValueError:
                pass
        _LOGGER.info("pellet_tracker actif, capteur écouté : %s (vide=%s, pleine=%s)",
                     capteur, self.convertisseur.valeur_vide,
                     self.convertisseur.valeur_pleine)

    async def async_unload(self) -> None:
        self._gerer_timer_annulation()
        if self._unsub_flush is not None:
            self._unsub_flush()
            self._unsub_flush = None
        for off in self._listeners:
            off()
        self._listeners.clear()
        # Les entités sont déjà déchargées à ce stade : on lâche leurs callbacks
        self._update_callbacks.clear()
        # Dernier flush : aucune modification en attente ne doit être perdue
        if self._dirty:
            await self.storage.async_sauver(self.data)
            self._dirty = False

    # -------------------------------------------------- persistance différée
    def _marquer_dirty(self) -> None:
        """Marque l'état modifié : la sauvegarde est différée au prochain flush.

        Utilisé pour les mises à jour fréquentes (consommation indicative à
        chaque mesure du capteur) : évite une tâche d'écriture par mesure.
        """
        self._dirty = True

    def _sauvegarder_maintenant(self) -> None:
        """Lance une sauvegarde immédiate depuis un callback synchrone.

        Réservé aux événements importants (remplissage, réponse utilisateur,
        service, franchissement d'alerte) : leur persistance ne doit pas
        attendre le prochain flush périodique.
        """
        self.hass.async_create_task(self._sauvegarder())

    async def _sauvegarder(self) -> None:
        """Sauvegarde l'état (.storage), une seule écriture à la fois.

        Toute modification faite pendant l'écriture re-pose le flag dirty et
        relance une sauvegarde ensuite : aucune modification n'est perdue.
        """
        if self._sauvegarde_en_cours:
            self._dirty = True
            return
        self._sauvegarde_en_cours = True
        self._dirty = False
        try:
            await self.storage.async_sauver(self.data)
        finally:
            self._sauvegarde_en_cours = False
        if self._dirty:
            # modifié pendant l'écriture → relancer une sauvegarde
            self.hass.async_create_task(self._sauvegarder())

    @callback
    def _on_flush(self, _now: Any) -> None:
        """Flush périodique : sauvegarde l'état si des modifications sont en attente."""
        if self._dirty and not self._sauvegarde_en_cours:
            self.hass.async_create_task(self._sauvegarder())

    # -------------------------------------------------- entités (rAF pattern)
    @callback
    def on_update(self, cb: Any) -> Any:
        """Enregistre un callback d'actualisation d'entité.

        Retourne la fonction de désabonnement : les entités s'abonnent
        dans async_added_to_hass et se désabonnent dans
        async_will_remove_from_hass, pour ne jamais laisser de callback
        mort (entité non ajoutée ou retirée) dans la boucle.
        """
        self._update_callbacks.append(cb)

        @callback
        def _unsub() -> None:
            try:
                self._update_callbacks.remove(cb)
            except ValueError:
                pass  # déjà retiré

        return _unsub

    @callback
    def _notify_entities(self) -> None:
        for cb in self._update_callbacks:
            cb()

    # -------------------------------------------------- écoute du capteur
    @callback
    def _on_capteur(self, event: Event) -> None:
        """Chaque changement d'état du capteur alimente la machine à états.

        La mesure brute (distance pour un télémètre) est convertie en %
        de remplissage AVANT tout traitement : c'est le % qui baisse quand
        la cuve se vide, jamais la valeur brute.
        """
        ancien: Optional[State] = event.data.get("old_state")
        nouveau: Optional[State] = event.data.get("new_state")
        if nouveau is None or nouveau.state in ("unknown", "unavailable"):
            return
        try:
            niveau = self.convertisseur.en_pct(float(nouveau.state))
        except ValueError:
            return

        maintenant = time.time()
        if ancien and ancien.state not in ("unknown", "unavailable"):
            try:
                ancien_niveau = self.convertisseur.en_pct(float(ancien.state))
            except ValueError:
                ancien_niveau = niveau
        else:
            ancien_niveau = niveau
        variation = niveau - ancien_niveau

        # --- Suivi indicatif de la consommation (ne compte PAS les sacs :
        # seul un remplissage constaté incrémente le compteur) ---
        if not self.detecteur.remplissage_en_cours and variation < 0:
            self.data["niveau_consome_pct"] = self.data.get("niveau_consome_pct", 0.0) - variation
            # Mise à jour fréquente : on marque juste l'état modifié, le flush
            # périodique (ou le déchargement) persistera — pas d'écriture par mesure
            self._marquer_dirty()

        # --- Machine à états + (re)planification du timer de confirmation ---
        resultat = self.detecteur.traiter_mesure(niveau, maintenant)
        self._gerer_timer(maintenant)
        if resultat is not None:
            self._traiter_resultat(resultat, maintenant)
        # Alerte de niveau bas (franchissement + rappels éventuels)
        self._gerer_alerte_niveau(niveau)
        self._notify_entities()

    def _traiter_resultat(self, resultat: ResultatRemplissage, maintenant: float) -> None:
        """Historise un remplissage confirmé, compte et notifie selon la décision."""
        evenement = EvenementRemplissage(
            niveau_avant=resultat.niveau_avant,
            niveau_apres=resultat.niveau_apres,
            delta=resultat.delta,
            decision=resultat.decision,
            timestamp=maintenant,
        )
        # ATTENTION : pas d'Enum dans le dict persisté (le .storage est du
        # JSON, une Enum y lèverait TypeError) → on stocke .value
        ev_dict = {
            "timestamp": evenement.timestamp,
            "delta": evenement.delta,  # % interne
            "decision": evenement.decision.value,
            "niveau_avant": evenement.niveau_avant,
            "niveau_apres": evenement.niveau_apres,
            "confirme": evenement.confirme,
        }

        if evenement.decision == Decision.AUTO:
            # Hausse ≈ 1 sac avec confiance (fenêtre de tolérance) :
            # comptage immédiat + apprentissage, notification affirmant
            # le comptage avec boutons Acquitter / Correction.
            self._compter_sac(source="auto")
            self.apprentissage.confirmer(evenement.delta)
            self._persister_delta_appris()
            ev_dict["confirme"] = True
            self.data["evenements"].append(ev_dict)
            attente = {
                "action_id": f"pellet_{secrets.token_hex(4)}",
                "delta": evenement.delta,
                "timestamp": maintenant,
                "evenement_index": len(self.data["evenements"]) - 1,
                "type": "auto",
                "compte": 1,  # sacs déjà comptés par la décision AUTO
            }
            self.data["attente_confirmation"] = attente
            # Prévalidation (confiance haute) : la date de détection est
            # inscrite IMMÉDIATEMENT comme dernier remplissage ; une
            # Correction via la notification la restaurera (rollback).
            # Le silence ne fait rien : acceptation par défaut.
            self.data["precedent_remplissage_valide"] = self.data.get("dernier_remplissage_valide")
            self.data["dernier_remplissage_valide"] = {
                "timestamp": maintenant,
                "rempli_le": evenement.timestamp,
                "delta": evenement.delta,
                "decision": "auto",
                "niveau_avant": evenement.niveau_avant,
                "niveau_apres": evenement.niveau_apres,
                "reponse": None,  # prévalidé : acquittement en attente
            }
            self.hass.async_create_task(
                self._notifier_auto(evenement.delta, attente["action_id"])
            )
        elif evenement.decision == Decision.PARTIEL:
            # Hausse ≠ 1 sac ou doute : rien n'est compté, la notification
            # propose Sac complet / Sac partiel / Fin de sac.
            self.data["evenements"].append(ev_dict)
            attente = {
                "action_id": f"pellet_{secrets.token_hex(4)}",
                "delta": evenement.delta,
                "timestamp": maintenant,
                "evenement_index": len(self.data["evenements"]) - 1,
                "type": "partiel",
                "compte": 0,  # rien compté tant que l'utilisateur n'a pas répondu
            }
            self.data["attente_confirmation"] = attente
            self.hass.async_create_task(
                self._notifier_partiel(evenement.delta, attente["action_id"])
            )
        else:
            _LOGGER.info("Remplissage ignoré (delta %.2f%% ≈ bruit)", evenement.delta)

    def _persister_delta_appris(self) -> None:
        """Synchronise le delta appris dans les données persistées.

        Sans cela, data["delta_un_sac"] resterait None et l'apprentissage
        serait perdu à chaque redémarrage.
        """
        self.data["delta_un_sac"] = self.apprentissage.delta_un_sac


    # -------------------------------------------------- alerte de niveau bas
    @callback
    def _gerer_alerte_niveau(self, niveau: float) -> None:
        """Alerte de niveau bas, déclenchée au FRANCHISSEMENT descendant.

        Toute la logique (franchissement, hystérésis, rappels périodiques)
        vit dans AlerteNiveauBas (classe pure, testée) : ici on câble
        seulement — persistance de l'état si modifié, notification si une
        action est retournée.
        """
        if not self.alerte.actif:
            return
        avant = self.alerte.vers_dict()
        action = self.alerte.traiter(niveau, time.time())
        apres = self.alerte.vers_dict()
        if avant != apres:
            # Armement ou dernier envoi modifié → persistance (.storage JSON,
            # mêmes clés que l'historique : rétrocompatible). Événement rare
            # mais l'état d'alerte doit survivre à un redémarrage : immédiat.
            self.data.update(apres)
            self._sauvegarder_maintenant()
        if action is not None:
            self.hass.async_create_task(self._envoyer_alerte_niveau(niveau, action))

    async def _envoyer_alerte_niveau(self, niveau: float, action: ActionAlerte) -> None:
        """Notification d'alerte de niveau bas (niveau actuel + seuil + heure).

        L'horodatage du dernier envoi est posé par AlerteNiveauBas.traiter()
        et persisté par _gerer_alerte_niveau : après un redémarrage sous le
        seuil, seul un rappel échu (et non une alerte « neuve ») notifie.
        """
        titre = "Poêle à granulés : niveau bas"
        if action == ActionAlerte.RAPPEL:
            titre = "Poêle à granulés : niveau bas (rappel)"
        # Heure locale au moment de l'envoi (diagnostic : distinguer un
        # franchissement réel d'un rappel, cadencer les envois)
        await self._notifier(
            titre,
            (
                f"Niveau de la cuve à {niveau:.1f} % "
                f"(seuil d'alerte {self.niveau_alerte:.1f} %) "
                f"à {self._heure_locale()}. "
                "Pensez à remplir."
            ),
        )

    def _heure_locale(self) -> str:
        """Heure locale de l'instance au format jj/mm hh:mm.

        Volontairement sans les utilitaires datetime de HA (dt_util a
        changé d'emplacement selon les versions et son import casse
        le chargement de toute l'intégration) : fuseau lu depuis la
        config de l'instance (hass.config.time_zone) et appliqué via
        zoneinfo (stdlib), avec repli sur l'heure du conteneur.
        """
        try:
            tz = ZoneInfo(str(self.hass.config.time_zone))
        except Exception:  # fuseau inconnu → heure de la machine
            tz = None
        return datetime.now(tz).strftime("%d/%m %H:%M")
    # -------------------------------------------------- timer de confirmation
    def _gerer_timer(self, maintenant: float) -> None:
        """(Re)planifie le timer : le capteur peut cesser d'émettre après
        le remplissage (heartbeat ESPHome), la confirmation ne doit pas
        dépendre de l'arrivée d'une nouvelle mesure."""
        self._gerer_timer_annulation()
        if self.detecteur.etat == Etat.HAUSSE:
            delai = self.detecteur.duree_stabilisation - (
                maintenant - self.detecteur.t_derniere_variation
            )
            self._unsub_timer = async_call_later(
                self.hass, max(delai, 1.0), self._on_timer
            )

    def _gerer_timer_annulation(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None

    @callback
    def _on_timer(self, _now: Any) -> None:
        """Fin de la durée de stabilisation sans nouvelle mesure → confirmation."""
        self._unsub_timer = None
        resultat = self.detecteur.confirmer_si_stable(time.time())
        if resultat is not None:
            self._traiter_resultat(resultat, time.time())
            self._notify_entities()

    # -------------------------------------------------- actions
    def _confirmer_delta(self, delta: float, reponse: str, rempli_le: float) -> None:
        """Mémorise le dernier delta confirmé (événement d'apprentissage).

        Nourrit le diagnostic « Dernier remplissage confirmé » : la hausse
        détectée est inscrite UNIQUEMENT à la confirmation d'un événement
        qui a fait apprendre l'intégration — Acquitter (AUTO confirmé) ou
        Sac complet. Jamais sur Correction, Fin de sac (compté sans
        apprentissage), Sac partiel ou silence.
        """
        self.data["dernier_delta_confirme"] = {
            "delta": delta,  # % interne
            "reponse": reponse,
            "rempli_le": rempli_le,
            "timestamp": time.time(),  # date de confirmation
        }

    def _compter_sac(self, source: str = "manuel", nombre: int = 1) -> None:

        """Incrémente le compteur de sacs (auto, confirmation ou service)."""
        if source == "auto":
            self.data["sacs_ajoutes"] = self.data.get("sacs_ajoutes", 0) + nombre
        elif source == "confirmation":
            self.data["sacs_confirmes"] = self.data.get("sacs_confirmes", 0) + nombre
        else:
            self.data["sacs_manuels"] = self.data.get("sacs_manuels", 0) + nombre
        _LOGGER.info("Sac compté (%s) — total auto=%s confirmes=%s manuels=%s",
                     source, self.data.get("sacs_ajoutes", 0),
                     self.data.get("sacs_confirmes", 0),
                     self.data.get("sacs_manuels", 0))

    async def _notifier(self, title: str, message: str,
                        data: Optional[dict[str, Any]] = None) -> None:
        """Envoie une notification sur toutes les cibles configurées."""
        if not self.notify_targets:
            _LOGGER.warning("Aucune cible de notification configurée")
            return
        for cible in self.notify_targets:
            service_data: dict[str, Any] = {"title": title, "message": message}
            if data:
                service_data["data"] = data
            await self.hass.services.async_call(
                "notify",
                cible.removeprefix("notify."),
                service_data,
                blocking=True,
            )

    async def _notifier_auto(self, delta: float, action_id: str) -> None:
        """Comptage automatique (confiance haute, déjà compté) :
        Acquitter / Correction."""
        delta_niveau = self.convertisseur.delta_pct_vers_niveau(delta)
        message = (
            f"Remplissage détecté : +{formater_niveau(delta_niveau)} de niveau "
            f"({delta:.1f} % de la cuve, ≈ 1 sac) compté automatiquement."
        )
        actions = [
            {"action": f"{ACTION_ACQUITTER}:{action_id}", "title": "Acquitter"},
            {"action": f"{ACTION_CORRECTION}:{action_id}", "title": "Correction (-1 sac)"},
        ]
        await self._sauvegarder()
        await self._notifier("Poêle à granulés", message,
                             data={"tag": action_id, "actions": actions})

    async def _notifier_partiel(self, delta: float, action_id: str) -> None:
        """Étape 1 (hausse partielle) : Remplissage ou faux positif ?"""
        delta_niveau = self.convertisseur.delta_pct_vers_niveau(delta)
        ratio = delta / max(self.apprentissage.delta_un_sac, 0.1)
        message = (
            f"Hausse de {formater_niveau(delta_niveau)} de niveau détectée "
            f"({delta:.1f} % de la cuve, ≈ {ratio:.1f} sac). "
            "Remplissage ou faux positif ?"
        )
        actions = [
            {"action": f"{ACTION_REMPLISSAGE}:{action_id}", "title": "Remplissage"},
            {"action": f"{ACTION_FAUX_POSITIF}:{action_id}", "title": "Faux positif"},
        ]
        await self._sauvegarder()
        await self._notifier("Poêle à granulés : hausse détectée", message,
                             data={"tag": action_id, "actions": actions})

    async def _notifier_remplissage(self, delta: float, action_id: str) -> None:
        """Étape 2 (remplissage confirmé) : Sac complet / Sac partiel /
        Fin de sac."""
        delta_niveau = self.convertisseur.delta_pct_vers_niveau(delta)
        ratio = delta / max(self.apprentissage.delta_un_sac, 0.1)
        message = (
            f"Remplissage confirmé (hausse de {formater_niveau(delta_niveau)} de niveau, "
            f"≈ {ratio:.1f} sac). Compter un sac ?"
        )
        actions = [
            {"action": f"{ACTION_SAC_COMPLET}:{action_id}", "title": "Sac complet"},
            {"action": f"{ACTION_SAC_PARTIEL}:{action_id}", "title": "Sac partiel"},
            {"action": f"{ACTION_FIN_DE_SAC}:{action_id}", "title": "Fin de sac"},
        ]
        await self._sauvegarder()
        await self._notifier("Poêle à granulés : remplissage", message,
                             data={"tag": action_id, "actions": actions})


    async def _notifier_faux_positif(self, action_id: str, delta: float) -> None:
        """Relance de notification après un faux positif signalé.

        « Faux positif détecté : augmenter le seuil de bruit ? » avec
        boutons Oui (+1 %) / Non (fermeture silencieuse).
        """
        seuil = self.entry.options.get(CONF_SEUIL_BRUIT, DEFAULT_SEUIL_BRUIT)
        delta_niveau = self.convertisseur.delta_pct_vers_niveau(delta)
        await self._notifier(
            "Poêle à granulés : faux positif",
            (
                f"Faux positif détecté (hausse de {formater_niveau(delta_niveau)} de niveau, "
                f"{delta:.1f} % de la cuve). Augmenter le seuil de bruit ({seuil:.1f} %) ?"
            ),
            data={
                "tag": action_id,
                "actions": [
                    {"action": f"{ACTION_SEUIL_OUI}:{action_id}", "title": "Oui (+1 %)"},
                    {"action": f"{ACTION_SEUIL_NON}:{action_id}", "title": "Non"},
                ],
            },
        )

    async def _augmenter_seuil_bruit(self, seuil_actuel: Optional[float]) -> None:
        """Faux positif confirmé : seuil de bruit + 1 %.

        Les options de l'entry sont mises à jour (persistantes et
        visibles dans l'interface) : le listener recharge l'entry avec
        le nouveau seuil. Effet immédiat en mémoire avant même le
        rechargement. Plafonné à SEUIL_BRUIT_MAX.
        """
        seuil = float(seuil_actuel) if seuil_actuel else DEFAULT_SEUIL_BRUIT
        nouveau = min(round(seuil + 1.0, 1), SEUIL_BRUIT_MAX)
        if nouveau <= seuil:
            await self._notifier(
                "Poêle à granulés",
                f"Seuil de bruit déjà au maximum ({SEUIL_BRUIT_MAX:.0f} %).",
            )
            return
        self.detecteur.seuil_bruit = nouveau  # effet immédiat en mémoire
        options = dict(self.entry.options)
        options[CONF_SEUIL_BRUIT] = nouveau
        await self.hass.config_entries.async_update_entry(self.entry, options=options)
        await self._notifier(
            "Poêle à granulés",
            f"Seuil de bruit porté à {nouveau:.1f} %.",
        )
    async def async_test_notification(self) -> None:
        """Notification de test sur toutes les cibles configurées.

        Utilisée par le bouton « Tester la notification ».
        """
        await self._notifier(
            "Poêle à granulés",
            "Notification de test de pellet_tracker : tout fonctionne.",
        )

    @callback
    def on_notification_action(self, event: Event) -> None:
        """Gère les réponses aux boutons des notifications.

        AUTO (compté d'office) :
          - Acquitter  → comptage validé, rien à faire ;
          - Correction → retire le sac compté (l'apprentissage EMA,
            déjà intégré, n'est pas réversible).

        PARTIEL, en deux étapes (Android limite à 3 boutons) :
          - étape 1 : Remplissage → étape 2, ou Faux positif →
            question « augmenter le seuil de bruit ? » (Oui = +1 %,
            Non = fermeture silencieuse) ;
          - étape 2 : Sac complet (compte ET apprend), Sac partiel
            (fermeture silencieuse), Fin de sac (compte sans
            apprentissage).
        """
        action: str = event.data.get("action", "")
        if not action.startswith(_ACTIONS):
            return
        action_name, _, action_id = action.partition(":")
        attente = self.data.get("attente_confirmation")
        if not attente or attente.get("action_id") != action_id:
            return  # réponse périmée ou déjà traitée

        # Faux positif signalé : réponse à la question du seuil de bruit.
        if attente.get("type") == "faux_positif":
            self.data["attente_confirmation"] = None
            if action_name == ACTION_SEUIL_OUI:
                self.hass.async_create_task(
                    self._augmenter_seuil_bruit(attente.get("seuil"))
                )
            else:
                _LOGGER.info("Faux positif : fermeture silencieuse, seuil de bruit inchangé")
            return

        reponse = None
        if attente.get("type") == "auto":
            if action_name == ACTION_ACQUITTER:
                reponse = "acquitte"
                # La prévalidation devient définitive : date de détection
                # conservée (pas de nouvelle écriture), backup libéré.
                self.data["precedent_remplissage_valide"] = None
                if isinstance(self.data.get("dernier_remplissage_valide"), dict):
                    self.data["dernier_remplissage_valide"]["reponse"] = "acquitte"
                self._confirmer_delta(attente["delta"], "acquitte", attente["timestamp"])
            elif action_name == ACTION_CORRECTION:
                reponse = "correction"
                compte = attente.get("compte", 1)
                self.data["sacs_ajoutes"] = max(0, self.data.get("sacs_ajoutes", 0) - compte)
                # Annulation de la prévalidation : retour au dernier
                # remplissage précédent (l'entité event revient à la date
                # antérieure sans re-déclencher d'event).
                self.data["dernier_remplissage_valide"] = self.data.get("precedent_remplissage_valide")
                self.data["precedent_remplissage_valide"] = None
                _LOGGER.info(
                    "Correction utilisateur : %s sac(s) retiré(s) du comptage auto, prévalidation annulée",
                    compte,
                )
        elif attente.get("type") in ("partiel", "remplissage"):
            # Flux en deux étapes (Android limite à 3 boutons par
            # notification) :
            #   étape 1 (partiel)   : Remplissage / Faux positif ;
            #   étape 2 (remplissage): Sac complet / Sac partiel / Fin de
            #   sac — aussi la réponse directe aux anciennes notifications
            #   (0.14.0 et avant), rétrocompatible.
            if attente.get("type") == "partiel":
                if action_name == ACTION_REMPLISSAGE:
                    # Étape 2 : l'attente est REMPLACÉE (type remplissage),
                    # pas levée — l'evenement_index suit.
                    self.data["attente_confirmation"] = {
                        **attente,
                        "action_id": f"pellet_{secrets.token_hex(4)}",
                        "type": "remplissage",
                    }
                    _LOGGER.info("Remplissage confirmé (+%.2f%%) : comment compter ?",
                                 attente["delta"])
                    self.hass.async_create_task(
                        self._notifier_remplissage(
                            attente["delta"],
                            self.data["attente_confirmation"]["action_id"],
                        )
                    )
                    self._sauvegarder_maintenant()
                    self._notify_entities()
                    return
                if action_name == ACTION_FAUX_POSITIF:
                    # Faux positif : trace sur l'événement, puis relance
                    # de la question « augmenter le seuil de bruit ? ».
                    index = attente.get("evenement_index")
                    evenements = self.data.get("evenements", [])
                    if index is not None and 0 <= index < len(evenements):
                        evenements[index]["reponse"] = "faux_positif"
                        evenements[index]["confirme"] = False
                    self.data["attente_confirmation"] = {
                        "action_id": f"pellet_{secrets.token_hex(4)}",
                        "delta": attente["delta"],
                        "timestamp": attente.get("timestamp"),
                        "type": "faux_positif",
                        "seuil": self.entry.options.get(
                            CONF_SEUIL_BRUIT, DEFAULT_SEUIL_BRUIT
                        ),
                    }
                    _LOGGER.info("Faux positif signalé (+%.2f%%) : question du seuil",
                                 attente["delta"])
                    self.hass.async_create_task(
                        self._notifier_faux_positif(
                            self.data["attente_confirmation"]["action_id"],
                            attente["delta"],
                        )
                    )
                    self._sauvegarder_maintenant()
                    self._notify_entities()
                    return
            delta = attente["delta"]
            if action_name == ACTION_SAC_COMPLET:
                reponse = "sac_complet"
                self._compter_sac(source="confirmation")
                self.apprentissage.confirmer(delta)
                self._persister_delta_appris()
                self._confirmer_delta(delta, "sac_complet", attente["timestamp"])
                _LOGGER.info("Remplissage confirmé « sac complet » "
                             "(+%.2f%%) → 1 sac compté, apprentissage", delta)
            elif action_name == ACTION_FIN_DE_SAC:
                reponse = "fin_de_sac"
                self._compter_sac(source="confirmation")
                _LOGGER.info("Remplissage « fin de sac » (+%.2f%%) → 1 sac compté, "
                             "sans apprentissage", delta)
            elif action_name == ACTION_SAC_PARTIEL:
                reponse = "sac_partiel"
                _LOGGER.info("Remplissage « sac partiel » : aucun sac compté, fermeture silencieuse")

        if reponse is None:
            # type inconnu (ancien format) ou action non pertinente : on purge
            self.data["attente_confirmation"] = None
            return
        self.data["attente_confirmation"] = None

        # Trace la réponse de l'utilisateur sur l'événement correspondant
        index = attente.get("evenement_index")
        evenements = self.data.get("evenements", [])
        ev = (
            evenements[index]
            if index is not None and 0 <= index < len(evenements)
            else {}
        )
        if ev:
            ev["reponse"] = reponse
            ev["confirme"] = reponse in ("acquitte", "sac_complet", "fin_de_sac")

        # Sac complet / Fin de sac : création de la validation à la date de
        # la réponse (pas de prévalidation pour les partiels). Acquitter
        # n'entre pas ici : la prévalidation AUTO est déjà en place.
        if reponse in ("sac_complet", "fin_de_sac"):
            self.data["dernier_remplissage_valide"] = {
                "timestamp": time.time(),      # date de validation
                "rempli_le": ev.get("timestamp"),  # date du remplissage détecté
                "delta": attente.get("delta", ev.get("delta")),
                "decision": ev.get("decision"),
                "niveau_avant": ev.get("niveau_avant"),
                "niveau_apres": ev.get("niveau_apres"),
                "reponse": reponse,
            }


        self._sauvegarder_maintenant()
        self._notify_entities()

    # -------------------------------------------------- données calculées
    @property
    def sacs_consommes(self) -> float:
        """Sacs consommés : total COMPTÉ, pas estimé.

        Un sac est consommé quand son remplissage est constaté :
        détection automatique à confiance haute, confirmation par
        bouton de notification, ou service add_bag manuel.
        """
        return (
            self.data.get("sacs_ajoutes", 0)
            + self.data.get("sacs_confirmes", 0)
            + self.data.get("sacs_manuels", 0)
        )

    @property
    def sacs_restants(self) -> Optional[float]:
        """Autonomie : niveau actuel / % gagné par sac (None avant 1re mesure)."""
        delta = max(self.apprentissage.delta_un_sac, 0.1)
        niveau = self.detecteur.niveau_actuel
        if niveau is None:
            return None
        return round(niveau / delta, 2)

    @property
    def dernier_evenement(self) -> Optional[dict]:
        evts = self.data.get("evenements", [])
        return evts[-1] if evts else None

    @property
    def delta_initial(self) -> float:
        """Delta d'un sac de base, en NIVEAU BRUT (saisie configuration)."""
        return self.entry.options.get(
            CONF_DELTA_UN_SAC,
            self.entry.data.get(CONF_DELTA_UN_SAC, DEFAULT_DELTA_UN_SAC),
        )

    @property
    def delta_initial_pct(self) -> float:
        """Delta d'un sac de base, converti en % interne."""
        return self.convertisseur.delta_niveau_vers_pct(self.delta_initial)

    @property
    def dernier_remplissage_valide(self) -> Optional[dict]:
        """Dernier remplissage VALIDÉ par l'utilisateur (ou None).

        Mis à jour uniquement sur Acquitter / Sac complet / Fin de sac :
        l'entité event « Dernier remplissage » se déclenche dessus, pas sur
        les détections (un faux positif corrigé ne doit pas polluer la date).
        """
        return self.data.get("dernier_remplissage_valide")

    @property
    def dernier_delta_confirme(self) -> Optional[dict]:
        """Dernier delta confirmé, ayant déclenché un apprentissage.

        Diagnostique « Dernier remplissage confirmé » : uniquement sur
        Acquitter (AUTO confirmé) ou Sac complet. None tant qu'aucune
        confirmation d'apprentissage n'a eu lieu.
        """
        return self.data.get("dernier_delta_confirme")

    # -------------------------------------------------- services

    async def async_ajouter_sac_silencieux(self, nombre: int = 1) -> None:
        """Ajout manuel silencieux : compteur uniquement.

        Utilisé par le bouton « Ajouter un sac (+1) » : ni apprentissage
        (aucun delta observé), ni log, ni notification — contrairement au
        service add_bag qui journalise l'opération.
        """
        self.data["sacs_manuels"] = self.data.get("sacs_manuels", 0) + nombre
        await self._sauvegarder()
        self._notify_entities()

    async def async_retirer_sac_silencieux(self, nombre: int = 1) -> None:
        """Retrait manuel silencieux : compteur uniquement, plancher à 0.

        Bouton « Retirer un sac (−1) » : symétrique du bouton « Ajouter un
        sac » — ni apprentissage, ni log, ni notification. Décrémente le
        compteur manuel uniquement ; pour corriger un comptage automatique,
        passer par la réponse « Correction (−1 sac) » de la notification.
        """
        self.data["sacs_manuels"] = max(0, self.data.get("sacs_manuels", 0) - nombre)
        await self._sauvegarder()
        self._notify_entities()

    async def async_add_bag(self, nombre: int = 1) -> None:
        """Service pellet_tracker.add_bag."""
        self._compter_sac(source="manuel", nombre=nombre)
        await self._sauvegarder()
        self._notify_entities()

    async def async_reset_counter(self) -> None:
        """Service pellet_tracker.reset_counter."""
        self.data.update({
            "sacs_ajoutes": 0,
            "sacs_confirmes": 0,
            "sacs_manuels": 0,
            "niveau_consome_pct": 0.0,
        })
        await self._sauvegarder()
        self._notify_entities()

    async def async_reset_learning(self, delta_un_sac: Optional[float] = None) -> None:
        """Service pellet_tracker.reset_learning : repart de la calibration.

        Le paramètre optionnel est en NIVEAU BRUT (comme à la configuration)
        et converti en % interne.
        """
        delta_pct = (
            self.convertisseur.delta_niveau_vers_pct(delta_un_sac)
            if delta_un_sac else self.delta_initial_pct
        )
        self.apprentissage.reinitialiser(delta_pct)
        self._persister_delta_appris()
        self.data["deltas_confirmes"] = []
        await self._sauvegarder()
        self._notify_entities()

        # Retour utilisateur : l'action efface l'historique d'apprentissage,
        # on le confirme par notification (si des cibles sont configurées).
        await self._notifier(
            "Poêle à granulés",
            (
                "Apprentissage réinitialisé : le delta repart de la base "
                f"({formater_niveau(self.convertisseur.delta_pct_vers_niveau(self.apprentissage.delta_un_sac))} "
                "de niveau par sac). Les deltas confirmés sont effacés."
            ),
        )
