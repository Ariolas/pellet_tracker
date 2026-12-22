# Changelog — pellet_tracker

Suivi des évolutions de l'intégration. Chaque entrée contient la synthèse
des changements effectués. Format inspiré de Keep a Changelog (version +
date), antichronologique.

## [0.17.11] — 2026-11-25

### Fonctionnalité : bouton « Retirer un sac » (−1)

- **button.py** — Nouveau bouton `PelletRetirerSacButton` (« Retirer un sac »,
  icône `mdi:minus`), symétrique du bouton « Ajouter un sac » : décrémente le
  compteur manuel `sacs_manuels` avec **plancher à 0**, silencieux (ni
  apprentissage, ni log, ni notification). Pour corriger un comptage
  automatique, la réponse « Correction (−1 sac) » de la notification de
  détection reste le mécanisme prévu.
- **coordinator.py** — Nouvelle méthode `async_retirer_sac_silencieux()`
  (sauvegarde via le mécanisme de persistance différée, `await _sauvegarder()`).
- **README.md** — Entité documentée dans la liste des boutons.
- Tests inchangés : 24/24 + 15/15 (aucune logique de détecteur modifiée).

## [0.17.10] — 2026-11-25

### Correction : les remplissages longs (plusieurs sacs) n'étaient jamais détectés

- **Symptôme** — Plusieurs remplissages sans aucune réaction, surtout quand
  le versement durait longtemps (cuve basse, plusieurs sacs à verser :
  « plus le remplissage est haut, plus il est ignoré »).
- **Cause** — Dans `DetecteurRemplissage.traiter_mesure`, toute hausse dont la
  durée totale dépassait `fenetre_hausse_s` (120 s par défaut) retombait
  silencieusement en VEILLE : aucun événement, aucune notification. Un
  versement de plusieurs sacs dépasse facilement 120 s ; à chaque palier
  suivant une nouvelle HAUSSE redémarrait puis était annulée à nouveau —
  le remplissage n'était jamais confirmé (le delta restant au final était
  même classé « bruit »).
- **Correctif (`detector.py`)** — Plus d'annulation à la fenêtre de hausse :
  une hausse reste en HAUSSE tant que des variations positives continuent, et
  la confirmation se fait normalement après le silence de stabilisation, avec
  le delta TOTAL depuis le début de la hausse. La fenêtre change de sens :
  elle ne sert plus qu'à la CONFIANCE — une hausse effective (dernier palier
  − premier palier) > `fenetre_hausse_s` fait passer la décision de AUTO à
  PARTIEL (notification au lieu du comptage automatique), même si delta ≈ 1 sac.
- **Tests** — 2 tests de régression (versement long par paliers confirmé avec
  le delta total ; hausse lente de 1 sac passée en PARTIEL) ; l'ancien test
  d'annulation supprimé. 24/24 tests OK, 15/15 conversion.
- **README** — Descriptions mises à jour (fenêtre de hausse = seuil de
  confiance, plus annulation).

## [0.17.9] — 2026-11-25

### Performance : sauvegardes .storage débouncées (flush périodique)

- **Problème** — Chaque changement d'état du capteur déclenchait une tâche
  de sauvegarde `.storage` (consommation indicative `niveau_consome_pct`) :
  potentiellement une écriture disque par mesure en période de chauffe.
- **`const.py`** — Nouvelle constante `STORAGE_FLUSH_INTERVAL_S = 30`
  (intervalle du flush périodique, en secondes).
- **`coordinator.py`** — Mécanisme de persistance différée : les mises à
  jour fréquentes ne font que poser un flag `dirty` (`_marquer_dirty`) ; un
  flush périodique (`async_track_time_interval`) persiste l'état si des
  modifications sont en attente, et un flush final est fait au déchargement
  (`async_unload`) → aucune donnée perdue. Les événements importants
  (remplissage détecté, réponse à une notification, service, franchissement
  d'alerte) déclenchent toujours une sauvegarde immédiate
  (`_sauvegarder_maintenant` depuis un callback, `await _sauvegarder()` depuis
  un contexte async), avec garde anti-concurrence (`_sauvegarde_en_cours`) et
  relance si l'état a été modifié pendant l'écriture (flag re-posé).
- **Impact** — Une seule écriture `.storage` par salve de mesures au lieu
  d'une écriture par mesure ; aucun changement fonctionnel (mêmes données
  persistées, toujours assurées au déchargement de l'intégration).
- **Tests** — Logique de câblage HA, non couverte hors instance HA ; 23/23
  tests unitaires inchangés et verts, 15/15 conversion.

## [0.17.8] — 2026-11-25

### Refactor interne : alerte de niveau bas extraite en classe pure testable

- **Pourquoi** — La logique d'alerte de niveau bas (franchissement descendant,
  hystérésis, rappels périodiques) vivait dans `coordinator.py`, c'est-à-dire
  dans le câblage HA non testable hors instance : c'est pourtant la partie qui
  a nécessité le plus de correctifs (0.17.3 → 0.17.6, hystérésis, rappels,
  persistance au redémarrage).
- **`detector.py`** — Nouvelle classe `AlerteNiveauBas` (pure, aucun import
  HA) et énumération `ActionAlerte` (`ALERTE` / `RAPPEL`). `traiter(niveau,
  maintenant)` retourne l'action à notifier et fait évoluer l'état interne
  (armement + horodatage du dernier envoi) ; `vers_dict()` / `restaurer()`
  assurent la persistance dans le `.storage` sous les MÊMES clés qu'avant
  (`alerte_sous_seuil`, `alerte_dernier_envoi`) → rétrocompatible avec les
  stockages existants, aucun changement de comportement attendu.
- **`coordinator.py`** — `_gerer_alerte_niveau` se réduit au câblage :
  persistance si l'état a changé (comparaison avant/après), notification si
  une action est retournée ; `_envoyer_alerte_niveau` distingue le titre
  « alerte » / « rappel ». L'état interne (`_niveau_sous_alerte`,
  `_alerte_dernier_envoi`) disparaît du coordinateur, remplacé par
  `self.alerte`.
- **Tests** — 8 nouveaux tests unitaires dans `tests/test_detector.py` :
  franchissement descendant, bande morte (ni alerte ni réarmement), rappels
  périodiques et leur cadence, double garde (armé ET sous le seuil), alerte
  désactivée, persistance aller-retour (redémarrage sous le seuil = pas
  d'alerte « neuve »), rétrocompatibilité d'un vieux `.storage` sans
  horodatage. **23/23 tests OK** (+ 15/15 conversion, inchangés).
- **Notes de version** — Aucun changement fonctionnel pour l'utilisateur ;
  la logique d'alerte devient testable unitairement comme le détecteur.

## [0.17.7] — 2026-11-19

### Correction bloquante : échec de chargement de l'intégration (0.17.6)

- **Symptôme** — Après la 0.17.6, l'intégration ne se chargeait plus du
  tout : `ImportError: cannot import name 'dt_util' from
  'homeassistant.util'`. L'import en tête de `coordinator.py` faisait
  planter tout le domaine (aucune entité, aucune alerte).
- **Cause** — `dt_util` a été importé depuis `homeassistant.util` pour
  horodater les notifications ; l'emplacement de ce module utilitaire
  varie selon les versions de Home Assistant et n'est plus disponible
  sous ce chemin sur les instances récentes.
- **`coordinator.py`** — Nouvelle méthode `_heure_locale` : sans aucun
  utilitaire datetime de HA. Fuseau lu depuis la config de l'instance
  (`hass.config.time_zone`) et appliqué via `zoneinfo` (bibliothèque
  standard Python), avec repli sur l'heure de la machine si le fuseau
  est indéterminable. Résultat identique pour l'utilisateur (jj/mm
  hh:mm, heure locale de l'instance).
- **Leçon** — Les imports de modules utilitaires HA non essentiels
  sont à éviter dans les en-têtes : toute instabilité de leur chemin
  casse l'intégration entière.
- **Notes de version** — 30/30 tests inchangés et verts.

## [0.17.6] — 2026-11-19

### Diagnostic : heure dans la notification d'alerte de niveau bas

- **`coordinator.py`** — La notification d'alerte de niveau bas inclut
  désormais l'heure locale (fuseau de l'instance HA) au format
  `jj/mm hh:mm` : « Niveau de la cuve à 9.8 % (seuil d'alerte 10.0 %)
  à 19/11 14:32. Pensez à remplir. » Objectif : distinguer un
  franchissement réel d'un rappel périodique et vérifier le cadencage
  des envois (intervalle de rappel) lors des retours terrain.
- **Notes de version** — Affichage uniquement ; 30/30 tests inchangés
  et verts.

## [0.17.5] — 2026-11-19

### Correction : rappels d'alerte envoyés au-dessus du seuil

- **Symptôme** — Notifications de niveau bas affichant des niveaux à
  14, 15, 16 % avec un seuil réglé à 10 %, à intervalle régulier.
- **Cause** — La branche « rappel périodique » de `_gerer_alerte_niveau`
  s'exécutait pour toute mesure sous `seuil + hystérésis` sans vérifier
  ni l'état d'armement (`_niveau_sous_alerte`) ni la position du niveau
  par rapport au seuil : dès que 60 min s'étaient écoulées depuis le
  dernier envoi, un rappel partait avec le niveau courant — y compris
  dans la bande morte, alerte désarmée. La persistance de l'horodatage
  introduite en 0.17.4 a rendu ce vice bien plus visible (l'horodatage
  survit désormais aux réarmements et aux redémarrages).
- **`coordinator.py`** — Double garde sur le rappel : uniquement si
  l'alerte est armée ET le niveau réellement sous le seuil. La bande
  morte `[seuil, seuil+hystérésis]` est désormais silencieuse dans tous
  les cas (ni alerte depuis 0.17.3, ni rappel) ; si le niveau repasse
  sous le seuil alors que l'alerte est toujours armée, les rappels
  reprennent à leur échéance.
- **Notes de version** — Logique du coordinateur (câblage HA), non
  couverte par les tests hors HA ; 30/30 tests inchangés et verts.

## [0.17.4] — 2026-11-19

### Correction : état d'alerte persistant (redémarrage sous le seuil)

- **Symptôme** — Deux alertes de niveau bas à ~30 min d'écart avec un
  rappel réglé à 60 min, sans remontée du niveau (donc sans réarmement
  possible). Cause : chaque redémarrage/rechargement de HA recrée le
  coordinateur avec un état d'alerte vierge — le franchissement du seuil
  était « oublié » et la première mesure sous le seuil repartait pour
  un nouveau franchissement (alerte immédiate, indépendante du rythme
  des rappels). L'installation de la 0.17.3 (redémarrage) tombe pile
  dans ce cas.
- **`coordinator.py`** — L'état d'alerte est désormais persisté dans le
  `.storage` : `alerte_sous_seuil` (franchissement en cours) et
  `alerte_dernier_envoi` (horodatage du dernier envoi). Restauration au
  `async_setup`, sauvegarde à chaque transition (franchissement,
  réarmement — uniquement si l'état change réellement) et à chaque envoi.
- **Comportement** — Après un redémarrage sous le seuil : plus aucune
  alerte « neuve » ; seuls les rappels périodiques (si activés) et à
  leur échéance continuent. Un franchissement réel reste immédiat.
- **Compatibilité** — Clés nouvelles optionnelles (`get` avec défaut) :
  aucun impact sur les `.storage` existants.
- **Notes de version** — Logique du coordinateur (câblage HA), non
  couverte par les tests hors HA ; 30/30 tests inchangés et verts.

## [0.17.3] — 2026-11-19

### Correction : alerte de niveau bas déclenchée au-dessus du seuil

- **Symptôme** — Alertes envoyées à 14 % avec un seuil d'alerte à 10 %.
  Toute mesure située dans la bande morte `[seuil, seuil+hystérésis]` —
  donc AU-DESSUS du seuil — était traitée comme un franchissement
  descendant et déclenchait la notification.
- **`coordinator.py`** — `_gerer_alerte_niveau` : la branche
  « franchissement descendant » ne comparait jamais le niveau au seuil
  lui-même (uniquement « pas déjà en alerte »). Ajout du test
  `niveau < niveau_alerte` : une mesure dans la bande morte ne fait plus
  rien (ni alerte, ni réarmement, ni rappel anticipé) ; l'hystérésis
  conserve son rôle (réarmement sur remontée franche au-dessus de
  seuil + hystérésis).
- **Impact** — Scénarios corrigés : démarrage ou retour d'alerte avec un
  niveau entre seuil et seuil+hystérésis (alerte fantôme), remplissage
  partiel remontant dans la bande morte (alerte « niveau bas » alors
  que la cuve remonte).
- **Notes de version** — Logique du coordinateur (câblage HA) : non
  couverte par les tests hors HA ; 30/30 tests inchangés et verts.

## [0.17.2] — 2026-11-05

### Hystérésis d'alerte : réglage dédié (demande utilisateur)

- **Contexte** — La 0.17.1 corrigeait les alertes en rafale avec une
  marge de réarmement réutilisant le seuil de bruit ; l'utilisateur
  préfère un réglage **d'hystérésis séparé**, placé à proximité du
  niveau d'alerte.
- **`const.py`** — `CONF_HYSTERESIS_ALERTE` +
  `DEFAULT_HYSTERESIS_ALERTE` (2 % de la cuve).
- **`coordinator.py`** — Réarmement si le niveau remonte au-dessus de
  `niveau d'alerte + hystérésis d'alerte` (plus de couplage avec le
  seuil de bruit).
- **`config_flow.py`** — Nouveau champ dans les options, juste sous
  « Niveau d'alerte » (0 à 100, flottant, défaut 2) ; 0 = pas de marge
  (comportement d'avant la 0.17.1, déconseillé avec un capteur bruité).
- **`translations/`** — Libellé « Hystérésis d'alerte (% de la cuve) »
  (fr/en), placé à côté du niveau d'alerte.
- **`README.md`** — Ligne dans la table « Alerte de niveau bas ».

### Notes de version

- 30/30 tests verts ; aucune autre logique touchée.
- Réglage recommandé : hystérésis ≥ au bruit observé du capteur
  (5 chez l'utilisateur).

## [0.17.1] — 2026-11-05

### Correction : alerte de niveau bas en rafale

- **Problème remonté par l'utilisateur** — Notification reçue à CHAQUE
  mise à jour du capteur sous le seuil, au lieu d'une alerte unique
  puis des rappels espacés.
- **Cause** — Le franchissement descendant n'avait aucune hystérésis :
  un capteur bruité dont le niveau oscille autour du seuil d'alerte
  re-franchissait à chaque oscillation (montée = réarmement silencieux,
  redescente = nouvelle alerte). Le rappel à X minutes fonctionnait
  mais était court-circuité par les re-franchissements.
- **Correctif** — L'état d'alerte ne se réarme QUE si le niveau
  remonte au-dessus de `seuil d'alerte + seuil de bruit` : la marge
  d'hystérésis réutilise le seuil de bruit, la valeur qui exprime
  déjà « sous cette variation, c'est du bruit du capteur » (5 % chez
  l'utilisateur), sans nouvel option à régler. Une fois sous le seuil,
  les rappels respectent l'intervalle configuré ; une remontée franche
  (remplissage) réarme normalement.

### Notes de version

- 30/30 tests verts ; aucune autre logique touchée.

## [0.17.0] — 2026-11-05

### Alerte de niveau bas, avec rappels optionnels

- **Demande utilisateur** — Une case « Alerte de niveau » + un champ
  « Niveau d'alerte » (0–100 %) : cochée, une notification (niveau
  actuel) part sur les appareils configurés dès que le niveau descend
  sous le seuil. Une case « Répétition de l'alerte » + un champ
  « Intervalle de rappel » (minutes) : cochée, l'alerte est renvoyée
  toutes les X minutes jusqu'à ce que le niveau remonte au-dessus du
  seuil.
- **`const.py`** — `CONF_ALERTE_NIVEAU`, `CONF_NIVEAU_ALERTE`,
  `CONF_ALERTE_REPETITION`, `CONF_INTERVAL_RAPPEL`, défauts
  `DEFAULT_NIVEAU_ALERTE` (20 %) et `DEFAULT_INTERVAL_RAPPEL` (60 min).
- **`coordinator.py`** — `_gerer_alerte_niveau` : déclenchement au
  **franchissement descendant** (pas à chaque mesure sous le seuil,
  pour éviter le spam), état silencieux rétabli dès la remontée ;
  rappels périodiques si activés et intervalle échu ; notification
  « Niveau de la cuve à X % (seuil d'alerte Y %) ». Vérifié à chaque
  mesure et à l'amorçage au démarrage (niveau déjà sous le seuil →
  alerte immédiate).
- **`config_flow.py`** — Quatre nouveaux champs en options (cases
  `BooleanSelector` + saisies) ; la répétition est inerte si l'alerte
  est décochée (documenté).
- **`translations/`** — Libellés fr/en des quatre champs ; fichiers
  entièrement réécrits proprement au passage (la chirurgie sed y
  accumulait des dégâts).
- **`README.md`** — Section options « Alerte de niveau bas » + puce
  Fonctionnement.

### Notes de version

- 30/30 tests verts ; logique de détection inchangée.
- Une alerte reste possible après un redémarrage survenu pendant un
  épisode bas (la remontée d'état repart de zéro) : accepté, la
  répétition reprend de toute façon.

## [0.16.0] — 2026-10-28

### Nouveau bouton « Ajouter un sac » (+1, silencieux)

- **`button.py`** — Bouton sur l'appareil « Suivi granulés » : ajoute
  un sac au compteur « Sacs consommés » (compteur manuel, même socle
  que le service `add_bag`). Conçu pour les remplissages non détectés.
- **Spécification utilisateur respectée à la lettre** : compteur
  uniquement — **ni apprentissage** (aucun delta observé), **ni log,
  ni notification**, aucune mise à jour du « Dernier remplissage » ni
  du diagnostic « Dernier remplissage confirmé ». Nouvelle méthode
  coordinator `async_ajouter_sac_silencieux` dédiée, qui contourne
  volontairement `_compter_sac` (celui-ci journalise).
- **`README.md`** — Bouton documenté ; correction de trois coquilles
  préexistantes (fragment orphelin dans Fonctionnement, « bloc
  Configuration » renommé Diagnostic comme la réalité depuis la
  0.9.3, formulation).

### Notes de version

- 30/30 tests verts ; aucune logique de détection touchée.

## [0.15.0] — 2026-10-20

### Notifications PARTIEL : flux en deux étapes + ajustement du seuil de bruit

- **Design validé par l'utilisateur** — Les notifications de hausse
  partielle passent à un flux en deux étapes (Android plafonne à 3
  boutons par notification, documentation officielle du companion) :
  1. **« Remplissage ou faux positif ? »** — boutons Remplissage /
     Faux positif ;
  2. si **Remplissage** : « Compter un sac ? » — Sac complet (+1 sac et
     apprentissage), Sac partiel (fermeture silencieuse), Fin de sac
     (+1 sac sans apprentissage) ;
     si **Faux positif** : « Faux positif détecté, augmenter le seuil
     de bruit ? » — Oui = seuil + 1 % (plafonné à 20 %), Non =
     fermeture silencieuse.
- **`coordinator.py`** — Nouvelles actions `pellet_remplissage` et
  `pellet_faux_positif` (étape 1), plus `pellet_seuil_oui` /
  `pellet_seuil_non` (question du seuil) ; attente de type
  `remplissage` (étape 2) qui hérite des champs de l'étape 1 ;
  réponse `faux_positif` tracée sur l'événement (`confirme` = False) ;
  notifications scindées (`_notifier_auto`, `_notifier_partiel`,
  `_notifier_remplissage`, `_notifier_faux_positif`) ;
  `_augmenter_seuil_bruit` met à jour les options de l'entry
  (persistantes, visibles dans l'interface, rechargement automatique)
  avec effet immédiat en mémoire, retour par notification.
- **Rétrocompatibilité** — Les boutons des notifications émises par
  les versions ≤ 0.14.0 (Sac complet / Sac partiel / Fin de sac
  directs sur la hausse) restent fonctionnels : une réponse directe
  sur une attente d'étape 1 est traitée comme la réponse d'étape 2.
- **`const.py`** — `SEUIL_BRUIT_MAX = 20.0`, partagé avec le
  `config_flow.py` (la borne haute des options n'est plus en dur).

### Notes de version

- 30/30 tests verts ; logique de détection inchangée.
- Le seuil modifié par bouton est visible dans les options de
  l'intégration — le réglage reste réversible manuellement.

## [0.14.0] — 2026-10-20

### Corrections issues d'une revue de code externe

- **`tests/test_conversion.py`** — Deux lignes du footer `__main__`
  (print + sys.exit) s'étaient glissées dans le corps de
  `test_scenario_telemetre_rien_quand_distance_stable` : le test
  exécutait le footer au milieu de la passe, affichant un total
  « 15/15 » de façade et **interrompant la suite** — les 9 tests
  suivants (conversions delta, formatage) n'avaient jamais été
  exécutés depuis leur création. Lignes supprimées, footer réparé.
  Premier passage réel : un test de formatage contenait une
  attente fausse (arrondi flottant de 0.0375) — corrigé, les
  15 tests passent pour de vrai (15 PASS individuels vérifiés).
- **`const.py`** — `DEFAULT_NOTIFY` supprimé : vestige personnel
  jamais importé depuis la refonte des notifications (0.6.0), qui
  aurait ciblé un appareil inexistant si quelqu'un l'avait réutilisé.

### Services : ciblage multi-installations

- **`__init__.py`** — Les trois services (`add_bag`, `reset_counter`,
  `reset_learning`) acceptent un champ optionnel `config_entry_id`
  (sélecteur HA `config_entry` filtré sur l'intégration) : avec
  plusieurs poêles suivis, on cible l'installation visée ; à défaut,
  la première active est visée (comportement inchangé pour une
  installation unique). Limitation précédente non documentée :
  le service frappait toujours la première installation.
- **`services.yaml`** — Champ ajouté aux trois services (libellé
  français, sélecteur d'installation).
- **`README.md`** — Table des services et note sur le ciblage.

### Notes de version

- 30/30 tests verts, vérifiés cette fois-ci passe par passe.
- Leçon de process inscrite : un total affiché par un runner est
  une donnée à vérifier (chaque test doit apparaître), pas juste
  un nombre en fin de sortie.

## [0.13.0] — 2026-10-20

### Affichage : précision adaptative + pourcentage de cuve

- **Contexte remonté par l'utilisateur** — Notification « Hausse de 0.0
  de niveau détectée » : avec une trémie d'étendue 0,5 (unité capteur)
  et un seuil de bruit à 5 %, une hausse légitime de 5–10 % de la cuve
  vaut 0,025–0,05 dans l'unité du capteur — invisible à l'arrondi à
  une décimale (une décimale = 20 % de toute la cuve à cette échelle).
  La détection était correcte ; seul l'affichage était trompeur.
- **`detector.py`** — Fonction pure `formater_niveau` : jusqu'à 3
  décimales significatives, zéros finaux retirés (0.032 → « 0.032 »,
  3.7 → « 3.7 », 8.0 → « 8 »).
- **`coordinator.py`** — Notifications AUTO et PARTIEL affichent le
  delta en précision adaptative ET le pourcentage de cuve :
  « Hausse de 0.03 de niveau détectée (6.0 % de la cuve, ≈ 0.1 sac).
  Compter un sac ? » — le % de cuve est directement comparable au
  seuil de bruit, indépendamment de l'unité du capteur. Notification
  de réinitialisation d'apprentissage également en précision
  adaptative.
- **Tests** — 3 nouveaux tests de formatage (15/15 en conversion).

### Seuil de bruit : borne haute étendue

- **`config_flow.py`** — La borne supérieure du seuil de bruit passe
  de 10 à **20 %** (options), pour les capteurs bruyants à grande
  étendue. README mis à jour.

### Notes de version

- 30/30 tests verts (15 détecteur + 15 conversion) ; logique de
  détection inchangée.

## [0.12.0] — 2026-10-20

### Nouveau diagnostic : « Dernier remplissage confirmé »

- **`sensor.py`** — Nouvelle entité dans le bloc Diagnostic : la valeur
  de **hausse détectée** (niveau brut) du dernier remplissage confirmé,
  directement comparable au « Delta d'un sac (appris) » (ex. 3,8
  constatés contre 3,7 appris). Attributs : `date` (confirmation),
  `rempli_le` (remplissage détecté), `reponse`, `delta_pct` (valeur
  interne %).
- **Règle d'inscription** (demande utilisateur) : uniquement à la
  confirmation d'un événement **qui a déclenché un apprentissage** :
  - **Acquitter** (comptage automatique confirmé) → inscrit ;
  - **Sac complet** → inscrit ;
  - **Correction** → jamais (la valeur reste la précédente) ;
  - **Fin de sac** → jamais (sac compté mais sans apprentissage) ;
  - **Sac partiel / silence** → jamais.
- **`coordinator.py`** — Helper `_confirmer_delta` + propriété
  `dernier_delta_confirme` ; appelé depuis les branches Acquitter et
  Sac complet de `on_notification_action`.
- **`storage.py`** — Défaut `dernier_delta_confirme: None` (persisté ;
  l'entité affiche « inconnu » avant la première confirmation).

### Notes de version

- À noter : l'apprentissage EMA d'un AUTO s'applie dès la détection
  (comportement inchangé) ; en cas de Correction, ce diagnostic ne
  s'inscrit pas mais l'EMA a déjà consommé le delta — limitation
  connue et documentée depuis la 0.9.0.
- 27/27 tests verts (logique de détection inchangée).

## [0.11.0] — 2026-10-20

### « Dernier remplissage » : prévalidation à la détection, annulation sur correction

- **Problème remonté par l'utilisateur** — L'entité event se validait
  à chaque sac DÉTECTÉ, y compris les faux positifs : une hausse de
  bruit corrigée via la notification laissait une fausse date de
  « dernier remplissage ».
- **Modèle à prévalidation (mise à jour optimiste avec compensation)** :
  - **Détection AUTO (confiance haute)** : la date de détection est
    inscrite immédiatement comme dernier remplissage, l'event se
    déclenche ; la valeur précédente est sauvegardée. Le silence ne
    déclenche aucune action — l'acceptation est l'état par défaut,
    sans délai d'expiration ;
  - **Acquitter** : la prévalidation devient définitive (date de
    détection conservée, sauvegarde libérée) ;
  - **Correction** : la date est restaurée vers le remplissage
    précédent, l'entité revient en arrière SANS re-déclencher l'event
    (comparaison par horodatage : une annulation n'émet pas de nouveau
    remplissage vers les automations) ;
  - **Sac complet / Fin de sac** (remplissages partiels) : validation
    uniquement à la réponse, à la date de celle-ci ;
  - **Sac partiel / notification sans réponse** : jamais pris en compte.
- **`coordinator.py`** — Données persistées `dernier_remplissage_valide`
  (dates de validation ET de remplissage, delta, décision, niveaux,
  réponse) et `precedent_remplissage_valide` (backup pour l'annulation).
- **`event.py`** — Déclenchement sur horodatage strictement plus
  récent ; acquittements et annulations ne font que rafraîchir l'état.
  Attribut `reponse` (`prevalide` tant que l'acquittement est en
  attente). Restauration après redémarrage sans re-déclenchement.
- **`storage.py`** — Défauts des deux nouvelles clés.

### Notes de version

- Survit aux redémarrages : une Correction reste possible indéfiniment
  (tant qu'aucun remplissage plus récent n'a eu lieu).
- Limite connue : la trace du déclenchement initial reste dans
  l'historique HA (un event émis ne s'efface pas) ; seul l'état
  courant est restauré.
- L'historique complet des détections (y compris faux positifs
  corrigés) reste consultable dans `.storage` (`evenements`, réponse
  tracée).
- 27/27 tests verts (logique de détection inchangée).

## [0.10.0] — 2026-10-20

### Affichage entier des sacs

- **`sensor.py`** — Le comptage se faisant par remplissages constatés
  (0.9.0), les décimales n'ont plus de sens :
  - « Sacs consommés » : valeur entière (sacs initiaux + total
    compté, tous entiers par nature — plus d'arrondi `round(…, 2)`) ;
XX

### Suppression du binary_sensor « Remplissage en cours »

- **`binary_sensor.py` supprimé**, plateforme retirée de `PLATFORMS`
  (`const.py`). Le remplissage réel dure quelques secondes, sous
  l'intervalle des relevés : l'état n'indiquait jamais le remplissage
  réel mais l'attente de confirmation. Le remplissage est un événement
  ponctuel, déjà couvert par l'entité `event` « Dernier remplissage ».
- **La machine à états interne est inchangée** (`detector.py`,
  `remplissage_en_cours`) : elle sert à la détection et au suivi de
  consommation, pas à l'affichage. Aucun test n'est impacté (27/27).
- **Ménage requis dans HA** : l'entité orpheline restera dans le
  registre (« restauration impossible ») — à supprimer manuellement
  (page de l'entité → Supprimer), ainsi que toute carte Lovelace
  qui la référençait.

### Notes de version

- Déploiement : remplacer les fichiers et redémarrer complètement HA.
- Les entrées TODO correspondantes sont traitées et retirées du suivi.

## [0.9.3] — 2026-10-20

### Correction bloquante (remontée par l'instance HA, log décisif)

- **`sensor.py`** — Les trois entités de calibration (« Niveau bas
  (cuve vide) », « Niveau haut (cuve pleine) », « Delta d'un sac
  (base) ») étaient en catégorie `EntityCategory.CONFIG` : Home
  Assistant **refuse les entités sensor en catégorie CONFIG** au moment
  de l'ajout (`Entity ... cannot be added as the entity category is
  set to config`) — catégorie réservée aux entités qui modifient la
  configuration (number, select, switch...). Les trois entités
  échouaient donc à chaque démarrage et s'affichaient « indisponible »
  (entrée de registre jamais fournie), sans toucher aux autres entités
  (ajout indépendant, erreurs journalisées une à une).
- **Correctif** : passage en catégorie `DIAGNOSTIC` — celle des valeurs
  en lecture seule, déjà utilisée avec succès par « Delta d'un sac
  (appris) ». Les trois entités apparaissent dans le bloc
  **Diagnostic** de l'appareil, regroupées avec le delta appris.
- La classe est renommée conceptuellement (valeurs de calibration) ;
  docstring et commentaires documentent la règle HA pour éviter la
  régression.
- **`AGENTS.md`** — Règle ajoutée : les entités sensor ne peuvent pas
  utiliser `EntityCategory.CONFIG` (rejet HA à l'ajout) ; en lecture
  seule, la catégorie est `DIAGNOSTIC`.

### Notes de version

- 27/27 tests verts (logique de détection inchangée).
- Déploiement : remplacer les fichiers et redémarrer complètement HA.
  Les entrées de registre existantes sont mises à jour automatiquement
  lors du ré-enregistrement (unique_id inchangés).

## [0.9.2] — 2026-10-20

### Publication : dépôt GitHub

- **`manifest.json`** — Clés HACS requises renseignées avec les vraies
  URLs : `documentation` → https://github.com/Ariolas/pellet_tracker,
  `issue_tracker` → https://github.com/Ariolas/pellet_tracker/issues.
  `codeowners` passe de `@prive` (placeholder) à `@Ariolas`.
- **`README.md`** — Section d'installation HACS : URL concrète du dépôt.
- Historique git purgé avant publication : `AGENTS.md` et `TODO.md`
  (gestion interne) sont absents de tous les commits et du dépôt local
  (filter-branch + gc) ; le `.gitignore` les exclut des évolutions
  futures.

### Notes de version

- Aucune logique touchée : 27/27 tests verts.
- Reste optionnel (TODO) : `brand/` avec `icon.png` et validation
  `hacs/action` pour une éventuelle soumission au catalogue HACS par
  défaut — inutile pour une utilisation en dépôt personnalisé.

## [0.9.1] — 2026-10-20

### Documentation accessible depuis Home Assistant

- **Fusion dans `README.md`** — Home Assistant ne rend pas les fichiers
  Markdown d'un composant custom dans son interface ; la seule surface
  de lecture intégrée est la page du dépôt rendue par **HACS**, qui
  affiche exclusivement le `README.md`. La référence complète des champs
  de configuration (créée en `Documentation.md`) migre donc dans le
  README : installation (manuelle et HACS), assistant initial, options,
  services, protocoles de mesure terrain, fonctionnement et entités.
  `Documentation.md` est supprimé (source unique, l'historique git le
  conserve). Le README est désormais **le** document de référence
  utilisateur.
- **`hacs.json`** — Créé avec `content_in_root: true` (les fichiers de
  l'intégration sont à la racine du dépôt) et le nom « Pellet Tracker » :
  le dossier est prêt à être publié tel quel comme dépôt personnalisé
  HACS, auquel cas cette documentation s'affiche directement dans HA.
- **`AGENTS.md`** — Structure mise à jour (`hacs.json`, rôle du README)
  et règle ajoutée : toute documentation utilisateur doit être intégrée
  au README, pas dans des fichiers séparés.
- **`TODO.md`** — L'entrée « URLs du manifest » précise les exigences
  HACS de publication (`documentation`, `issue_tracker`, `brand/`).

### Notes de version

- Aucune logique touchée : 27/27 tests verts, aucune entité ni flow
  modifiés.
- Rappel : pour HACS, le dépôt doit être hébergé (GitHub/Gitea) — l'étape
  locale est prête, l'hébergement reste à créer (voir TODO).

## [0.9.0] — 2026-10-20

### Changement de modèle : sacs consommés = sacs COMPTÉS, plus estimés

- **Sémantique** — « Sacs consommés » n'est plus calculé par la baisse de
  niveau (estimation) : il est incrémenté uniquement quand un remplissage
  est constaté. La baisse de niveau reste suivie à titre indicatif
  (`niveau_consome_pct` persisté) mais n'incrémente jamais le compteur.
- **`coordinator.py`** — `sacs_consommes` = auto + confirmés + manuels.
- **`sensor.py`** — `state_class` de « Sacs consommés » passe de
  `TOTAL_INCREASING` à `TOTAL` : une correction peut faire baisser le
  total.

### Notifications à boutons remaniées

- **AUTO (delta ≈ 1 sac, confiance haute = fenêtre de tolérance)** :
  le sac est compté et appris immédiatement, notification affirmant le
  comptage avec deux boutons :
  - **Acquitter** : comptage validé, rien à faire ;
  - **Correction (-1 sac)** : retire le sac compté. Note : l'apprentissage
    EMA, déjà intégré, n'est pas réversible — il est conservé.
- **PARTIEL (delta ≠ 1 sac ou doute)** : rien n'est compté d'office,
  notification avec trois boutons :
  - **Sac complet** : compte le sac ET apprend sur ce delta ;
  - **Sac partiel** : ne compte rien, n'apprend rien ;
  - **Fin de sac** : compte le sac SANS apprentissage (le delta ne
    représente pas un sac entier : fin de sac entamé).
- **`const.py`** — Nouvelles actions `pellet_acquitter`,
  `pellet_correction`, `pellet_sac_complet`, `pellet_sac_partiel`,
  `pellet_fin_de_sac` (remplacent `pellet_confirm_1sac` /
  `pellet_annule`).
- **Traçabilité** — La réponse utilisateur est enregistrée sur
  l'événement (`reponse` : acquitte / correction / sac_complet /
  sac_partiel / fin_de_sac) en plus de `confirme`.
- Les notifications en attente (`attente_confirmation`) mémorisent leur
  type (`auto` / `partiel`) et le nombre de sacs déjà comptés ; une
  réponse périmée ou d'un ancien format est ignorée proprement.

### Notes de version

- **Migration** : le compteur « Sacs consommés » repartira de zéro si
  l'ancien comptage était basé sur la baisse de niveau — utiliser
  `sacs_initiaux` ou le service `add_bag` pour recaler, puis
  `reset_counter` au besoin.
- La détection et l'apprentissage ne changent pas : 27/27 tests verts.
- À valider dans l'instance : boutons des notifications (les trois
  réponses d'une même notification mobile sont exclusives — le premier
  appui l'emporte).

## [0.8.2] — 2026-10-20

### Correction bloquante (remontée par l'instance HA)

- **Abonnement des entités au coordinateur** — Appui sur le bouton
  « Réinitialiser l'apprentissage » : `Attribute hass is None for
  <entity unknown.unknown=unknown>`. Cause : chaque entité s'abonnait
  au coordinateur dans son `__init__` (avant d'être ajoutée à HA) et ne
  se désabonnait jamais ; une entité finalement non ajoutée laissait un
  callback mort, et le premier `_notify_entities` (déclenché par le
  bouton) appelait `async_write_ha_state` sur cette entité fantôme —
  sans `hass` ni `entity_id`. Un seul callback mort bloquait toute la
  boucle de mise à jour.
- **Correctif** — `coordinator.on_update` retourne maintenant une
  fonction de désabonnement ; les entités (`sensor.py`,
  `binary_sensor.py`, `event.py`) s'abonnent dans
  `async_added_to_hass` et se désabonnent dans
  `async_will_remove_from_hass`. Une entité jamais ajoutée ne s'abonne
  plus du tout : plus de fantôme possible, quelle que soit la cause.
- **Effet secondaire positif** — L'abonnement calcule immédiatement la
  valeur : les entités affichent leurs données dès l'ajout, sans
  attendre le premier changement d'état du capteur.

### Notes de version

- 27/27 tests verts (aucune logique de détection touchée).
- À déployer avec redémarrage complet de HA.

## [0.8.1] — 2026-10-20

### Correction bloquante (remontée par l'instance HA)

- **`sensor.py`, `button.py`** — `AttributeError: EntityCategory has no
  attribute 'CONFIGURATION'` au chargement de la plateforme `sensor` :
  l'attribut correct de l'enum HA est **`EntityCategory.CONFIG`**
  (les valeurs sont `CONFIG`, `DIAGNOSTIC`, `SYSTEM`). La plateforme
  `sensor` ne se chargeait pas du tout (boutons et configuration
  concernés). `DIAGNOSTIC`, utilisé ailleurs, était correct.
  L'erreur ne pouvait pas être détectée hors instance : la compilation
  ne vérifie pas les attributs d'un enum externe.

### Notes de version

- 27/27 tests verts (logique inchangée).
- Leçon de process : les attributs d'API HA (enums, constantes) doivent
  être vérifiés dans le code du core avant usage, comme cela a été fait
  pour les sélecteurs — c'est désormais implicite via le README de
  développement (AGENTS.md, vérifications).

## [0.8.0] — 2026-10-20

### Fonctionnalité : bouton « Réinitialiser l'apprentissage »

- **`button.py`** — Nouvelle entité bouton dans le bloc Configuration de
  l'appareil : exécute `reset_learning` sans passer par les outils de
  développement. Icône d'alerte (`mdi:restart-alert`). Effet : efface
  les deltas confirmés (la tolérance adaptative repart de zéro) et
  réinitialise le delta appris au delta de base.
- **`coordinator.py`** — `async_reset_learning` envoie désormais une
  notification de retour (si des cibles sont configurées) : elle
  confirme l'action et rappele la base de repart et l'effacement des
  deltas — l'avertissement d'usage accompagne l'action, puisque les
  entités bouton ne peuvent pas déclencher de dialogue de confirmation
  dans l'interface HA.
- **`translations/`** — La description des options porte l'avertissement :
  le bouton est à réserver à un changement de capteur ou à une
  recalibration des niveaux bas/haut (fr/en).
- **`README.md`** — Entité documentée avec son avertissement d'usage.

### Notes de version

- Décision de design (inchangée) : le cœur (machine à états, seuil de
  bruit, tolérance) reste en % interne ; seules la saisie et l'affichage
  sont en niveau brut (cf. 0.7.0).
- Compilation OK, 27/27 tests existants verts ; entité et notification
  à valider dans l'instance.

## [0.7.0] — 2026-10-20

### Fonctionnalité : « Delta d'un sac » exprimé en niveau (mesure brute)

- **Sémantique** — Le delta d'un sac n'est plus un pourcentage mais une
  **différence de niveau brute** (l'unité du capteur : cm pour un
  télémètre) : plus simple à mesurer — niveau avant remplissage, niveau
  après, la soustraction donne la valeur à saisir. Le champ de
  configuration (assistant + options), le service `reset_learning` et
  l'entité « Delta d'un sac (appris) » sont tous en niveau brut.
- **`detector.py`** — `ConvertisseurNiveau` gère la conversion aux
  frontières : `delta_niveau_vers_pct` (saisie → interne) et
  `delta_pct_vers_niveau` (interne → affichage). La machine à états, le
  seuil de bruit et la tolérance adaptative restent en % interne —
  aucun test du détecteur n'a changé, 5 nouveaux tests de conversion.
- **`coordinator.py`** — Le delta saisi est converti en % interne au
  chargement ; les notifications affichent le delta en niveau brut
  (« +12,5 de niveau ») ; `reset_learning` accepte un paramètre en
  niveau brut (converti). La valeur apprise persistée reste en % interne
  (réinterprétation inutile des données existantes).
- **`sensor.py`** — Nouvelles entités **dans le bloc « Configuration »
  de l'appareil** (catégorie HA `CONFIGURATION`, lecture seule — la
  saisie se fait dans les options) : « Niveau bas (cuve vide) »,
  « Niveau haut (cuve pleine) », « Delta d'un sac (base) ».
  « Delta d'un sac (appris) » (diagnostique) affiche désormais la
  valeur apprise en niveau brut, avec attributs `tolerance_niveau`,
  `deltas_confirmes`, `delta_base`.
- **`event.py`** — Attribut `delta_niveau` ajouté au dernier remplissage.
- **`services.yaml`, `translations/`** — Descriptions et libellés mis au
  pluriel des niveaux bruts (fr/en).

### Notes de version

- **Migration requise** : une installation existante doit resaisir son
  delta d'un sac en niveau brut dans les options (la valeur `8.0`
  stockée était en %). Avec des bornes (vide/pleine) d'étendue 100, la
  valeur numérique reste identique (coïncidence du changement d'unité).
- Vérifié hors HA : compilation, 15/15 tests détecteur + 12/12 tests
  conversion. Flows et entités à valider dans l'instance.

## [0.6.0] — 2026-10-20

### Fonctionnalité : sélection des appareils de notification

- **`config_flow.py`** — La cible de notification n'est plus un champ
  texte libre : c'est une **liste déroulante à sélection multiple**,
  alimentée dynamiquement par les services `notify.*` réellement
  enregistrés dans l'instance (assistant initial et options). Seules
  des cibles valides peuvent être choisies ; une sélection vide
  désactive simplement les notifications. Les cibles historiques
  disparues sont élaguées à l'ouverture des options (un service
  supprimé ne peut de toute façon plus être appelé).
- **`coordinator.py`** — `notify_targets` devient une liste : toutes les
  notifications (remplissage auto, partiel avec boutons, confirmation)
  partent vers **tous** les appareils sélectionnés. Normalisation de la
  valeur historique (chaîne unique → liste). Nouvelle méthode
  `async_test_notification()`.
- **`button.py`** — Nouvelle entité « Tester la notification »
  (plateforme `button` ajoutée à `PLATFORMS`) : un clic envoie une
  notification de test sur les appareils sélectionnés. Idiome HA
  standard — les fenêtres de configuration ne peuvent pas contenir de
  boutons cliquables. La description des options y renvoie.
- **`translations/`** — Libellés « Appareils de notification
  (sélection multiple) » + description des options (fr/en).

### Notes de version

- Vérifié avant implémentation : HA core n'expose pas de sélecteur
  « service notification » (`ServiceSelector` inexistant dans
  `homeassistant/helpers/selector.py`, contrairement à
  `SelectSelector(multiple=True)` — pattern officiel du core, 46 usages).
- Compatibilité : une configuration existante (chaîne unique) est
  normalisée en liste sans intervention ; le champ devient `Optional`
  (défaut vide) au lieu d'un texte pré-rempli factice
  (`notify.mobile_app_mon_tel`).
- Compilation OK, 22 tests existants verts ; flows et bouton non
  testables sans instance HA.
## [0.5.0] — 2026-10-20

### Fonctionnalité : « Delta d'un sac » modifiable dans les options

- **`config_flow.py`** — Le champ « Delta d'un sac » (base de départ :
  % gagné par sac de 15 kg, affiné ensuite par l'apprentissage EMA)
  existait uniquement dans l'assistant initial. Il est maintenant
  présent dans les options (modifiable sans réinstallation), en tête de
  liste. Validation identique (0,1 à 100).
- **`const.py`** — Clé `CONF_DELTA_UN_SAC` : la chaîne `"delta_un_sac"`
  n'est plus dupliquée en dur dans `config_flow.py` et `coordinator.py`.
- **`coordinator.py`** — Nouvelle propriété `delta_initial` (lecture
  options → data → défaut) ; le coordinateur et le service
  `reset_learning` s'y raccordent : la RAZ de l'apprentissage repart de
  la base actuelle, y compris si elle a été modifiée dans les options.
- **`sensor.py`** — L'entité « Delta d'un sac (appris) » passe en
  catégorie `DIAGNOSTIC` : lecture seule assumée dans l'interface
  (icône sous « Diagnostic », pas de personnalisation de la valeur).
  Son attribut `delta_initial` reflète la base effective (options
  incluses).
- **`translations/`** — Libellé fr/en du champ dans les options.

### Notes de version

- Sémantique inchangée : la base saisie ne remplace jamais la valeur
  apprise — elle sert de point de départ tant que l'apprentissage n'a
  pas produit de valeur confirmée (storage), et de référence pour le
  service `reset_learning`.
- Compilation et 22 tests existants verts ; logique machine à états non
  concernée.

## [0.4.0] — 2026-10-20

### Fonctionnalité : entité « Delta d'un sac (appris) »

- **`sensor.py`** — Nouvelle entité « Delta d'un sac (appris) » exposant
  la calibration EMA apprise, pour suivre l'apprentissage en direct et
  détecter une dérive sans ouvrir le `.storage`. Attributs de diagnostic :
  `tolerance_pct` (tolérance adaptative courante), `deltas_confirmes`
  (nombre de deltas dans la fenêtre glissante), `delta_initial`
  (calibration saisie à l'installation). Rattachée au même appareil,
  même mécanique unique_id/DeviceInfo.

### Corrections

- **`binary_sensor.py`** — Device class du « Remplissage en cours » :
  `OCCUPANCY` (présence d'une personne, sémantique trompeuse) remplacée
  par `UPDATE`, plus proche du sens « mise à jour de la cuve en cours ».
  Icône et libellés d'état HA adaptés en conséquence.
- **`manifest.json`** — Suppression des clés `documentation` et
  `issue_tracker` (URLs placeholders mortes) : les boutons « Documentation »
  et « Signaler un problème » disparaissent de la page de l'intégration au
  lieu d'ouvrir une erreur de navigateur. À rétablir avec de vraies URLs
  le jour où le projet est hébergé.

### Notes de version

- Entité purement additive (lecture seule) : aucun impact sur le stockage
  ou la détection. Compilation et 22 tests existants verts ; rien à
  tester côté machine à états (non concernée).

## [0.3.0] — 2026-10-20

### Fonctionnalité : support des capteurs de distance (télémètre)

Le capteur de niveau peut être un télémètre : il renvoie la distance entre
le capteur et la surface des granulés, donc **sa valeur augmente quand la
cuve se vide** — sens inverse d'un niveau classique. Jusqu'ici, toute la
logique supposait « valeur qui monte = remplissage » : pour un télémètre,
la consommation aurait été comptée comme un remplissage.

- **`detector.py`** — Nouvelle classe pure `ConvertisseurNiveau` :
  convertit la mesure brute en % de remplissage à partir des deux
  valeurs de référence (cuve vide / cuve pleine). Formule indépendante
  de l'ordre des bornes (fonctionne aussi pour un capteur dont la valeur
  monte quand la cuve se remplit, ex. peson), % borné à [0, 100],
  arrondi à 2 décimales, garde-fou si les deux valeurs sont égales.
- **`coordinator.py`** — La conversion est appliquée à chaque mesure
  (ancienne et nouvelle) AVANT tout traitement : suivi de consommation,
  machine à états, amorçage au démarrage. Le reste de l'intégration ne
  voit que du %.
- **`config_flow.py`** — Deux nouveaux champs dans la fenêtre de
  paramétrage : « valeur du capteur cuve vide » et « valeur du capteur
  cuve pleine » (assistant initial + options, modifiables sans
  réinstallation). Validation : les deux valeurs doivent différer.
- **`const.py`** — Clés `CONF_VALEUR_VIDE` / `CONF_VALEUR_PLEINE` et
  défauts `0 / 100` : pour un capteur qui expose déjà un niveau 0–100 %,
  la conversion est l'identité (comportement inchangé des installations
  existantes).
- **`translations/`** — Libellés fr/en des deux champs + message d'erreur.
- **`tests/test_conversion.py`** — 7 nouveaux tests : télémètre
  (distance/2 = mi-hauteur), bornage hors plage, identité capteur %,
  ordre inversé (poids), garde-fou valeurs égales, scénario bout en bout
  consommation puis remplissage AUTO, capteur silencieux.

### Notes de version

- Vérifié hors HA : compilation, 15/15 tests détecteur + 7/7 tests
  conversion.
- Non vérifié : chargement réel dans une instance Home Assistant. Pour un
  télémètre existant, saisir les deux distances aux extrêmes dans les
  options, sinon la conversion reste identité (0/100) et le comportement
  est celui de la 0.2.0.


### Corrections bloquantes

- **`__init__.py`** — Remplacement de `async_track_event` (fonction
  inexistante dans `homeassistant.helpers.event`) par
  `hass.bus.async_listen(EVENT_MOBILE_APP_ACTION, ...)`. L'import précédent
  levait une `ImportError` qui empêchait tout chargement de l'intégration.
- **Cycle de vie des services** — Les services du domaine
  (`add_bag`, `reset_counter`, `reset_learning`) sont maintenant retirés
  lorsque la dernière config entry est déchargée ; une
  `ServiceValidationError` explicite est levée si un service est appelé
  sans entry active (auparavant : `IndexError` silencieuse, services
  fantômes après suppression).

### Corrections majeures

- **`coordinator.py`** — Le delta appris (`delta_un_sac`) est désormais
  synchronisé dans les données persistées à chaque confirmation
  (`_persister_delta_appris`). Auparavant la valeur restait `None` dans le
  `.storage` et tout l'apprentissage EMA était perdu à chaque redémarrage.
- **`coordinator.py`** — `attente_confirmation` mémorise l'index de
  l'événement concerné : la réponse Oui/Non d'une notification marque le bon
  événement même si d'autres remplissages sont historisés entre-temps
  (auparavant : `evenements[-1]`, fragile).
- **`coordinator.py`** — Nouveau compteur `sacs_confirmes` distinct des
  `sacs_manuels` (service `add_bag`), pour distinguer confirmations mobiles
  et saisies manuelles.
- **`coordinator.py`** — Nettoyage des callbacks d'entités au déchargement
  (`async_unload`), plus de références mortes.
- **`storage.py`** — Valeur par défaut `sacs_confirmes: 0` ajoutée à l'état
  initial.
- **`translations/`** — Fichiers `fr.json` / `en.json` déplacés de
  `translations/translations/` vers `translations/` : Home Assistant
  n'aurait trouvé aucun libellé (traductions complètement ignorées).

### Fonctionnalités

- **Entités** (`sensor.py`, `binary_sensor.py`, `event.py`) — Ajout d'un
  `unique_id` par entité (`{entry_id}_{clé}`) et d'un `DeviceInfo` commun :
  les entités sont désormais enregistrées dans l'entity registry
  (personnalisation, statistics long terme) et regroupées sous un appareil
  « Suivi granulés ».
- **Options** (`config_flow.py`) — Valeurs par défaut importées depuis
  `const.py` (fin des 1.5 / 180 / 120 dupliqués en dur). Nouvelles options
  configurables après installation : cible de notification (modifiable sans
  réinstaller), `alpha_ema`, `fenetre_std`, `tolerance_min_pct` — ces
  paramètres existaient dans `const.py` mais n'étaient jamais câblés.
  Libellés fr/en ajoutés pour ces champs.

### Tests et documentation

- **`tests/test_detector.py`** — 15 tests unitaires de la machine à états
  et de l'apprentissage (initialisation, remplissages AUTO/PARTIEL, hausse
  lente, stabilisation, confirmation par timer sans nouvelle mesure,
  EMA, tolérance adaptative, réinitialisation). Exécutables avec pytest ou
  en autonome (`python tests/test_detector.py`), sans Home Assistant.
- **`README.md`** — Documentation : installation dans `custom_components`,
  configuration, fonctionnement, entités, services, lancement des tests.
- **`AGENTS.md`** — Règles de travail du projet (structure, conventions,
  vérifications, processus d'évolution).
- **`const.py`, `detector.py`** — Ajout du newline final manquant.

### Notes de version

- Vérifié hors HA : compilation des 10 modules, 15/15 tests, JSON valides.
- Non vérifié : chargement réel dans une instance Home Assistant (absente
  de l'environnement de travail). À valider au premier démarrage.

## [0.1.0] — 2026-10-20

### Import initial

Intégration `pellet_tracker` v0.1.0 (état d'origine) :

- Machine à états de détection de remplissage (`detector.py`) :
  VEILLE → HAUSSE → confirmation après stabilisation, apprentissage
  adaptatif EMA + tolérance glissante, conçue sans dépendance HA.
- Coordonnateur HA (`coordinator.py`) : écoute du capteur de niveau, timer
  de confirmation découplé des mesures, notifications mobiles avec boutons
  Oui/Non, suivi du % consommé cumulé.
- Persistance `.storage` (`storage.py`) : compteurs, apprentissage,
  historique borné à 200 événements.
- Config flow + options (`config_flow.py`), traductions fr/en.
- Entités : niveau %, sacs consommés, sacs restants (sensor), remplissage
  en cours (binary_sensor), dernier remplissage (event).
- Services : `add_bag`, `reset_counter`, `reset_learning` (`services.yaml`).
- Dépôt git local initialisé (branche `main`, commit `0e891f5`).
