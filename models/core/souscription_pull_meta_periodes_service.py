"""Propriétaire durable du pull des méta-périodes electricore — pull **unifié**
gardé par l'empreinte (#235, tranche 2 du PRD #231 — ADR 0030 décision 1,
amende ADR-0011/0015).

Politique d'écriture unique, appliquée à chaque `(souscription, mois)` déjà
amorcé :

- `source_hash` **inchangé** -> rien n'est touché (une correction manuelle du·
  de la facturiste survit à la relecture de données inchangées) ;
- empreinte **nouvelle** + verdict `réelle`/`estimée` -> écrase l'atterrissage
  réseau v3 **en bloc** (`souscription.periode._rafraichir_depuis_meta`) —
  jamais d'énergie fraîche sur TURPE périmé — et, **seulement si la Période
  n'est pas facturée**, remplace aussi les relevés en bloc (le re-pull promis
  par ADR 0015) ;
- `incalculable` ou mois absent du flux -> la valeur stockée est conservée,
  signalée au rapport (« je ne sais pas » n'écrase pas « je savais »).

Le create-missing-only **strict** d'ADR 0011 meurt : create-missing reste la
politique de **création** (une Période déjà amorcée n'est jamais recréée),
mais elle n'est plus systématiquement **ignorée** — elle est désormais
évaluée par l'empreinte ci-dessus.

Exemption chirurgicale du verrou de facturation (#14) : le **mesuré** d'une
Période ÉMISE redevient réécrivable par ce service (et par le·la facturiste
à la main, cf. `souscription.periode._LOCKED_FIELDS`). Le **facturé**
(provisions, jours, snapshot contractuel, relevés-justificatifs) reste
refusé — ce service n'écrit **jamais** `provision_*`.

Deux scopes partagent cette politique (ADR 0030 conséquences) :
- `pull(souscriptions, mois)` — scope **facturation** : un mois, crée les
  Périodes manquantes (passage du matin du mois, `_passer_matin` de la
  Campagne, #341) ;
- `refresh(souscriptions, mois_debut, mois_fin)` — scope **refresh** : plage
  de mois, ne crée jamais de Période (consommé par la Régularisation,
  tranche 4 du PRD #231, pour rafraîchir le mesuré des mois candidats avant
  de calculer les écarts).
"""

from __future__ import annotations

from datetime import timedelta

from odoo import fields, models

# Exceptions du mapping electricore : la traduction en UserError vit dans
# `traduire_exceptions_electricore()` (#360). Les trois noms d'exception
# restent importés : couture de test (`service_module.ContractVersionError(...)`).
from .electricore_client_fabrique import (  # noqa: F401
    ContractVersionError,
    IngestionEnCours,
    PreconditionNonRemplie,
    traduire_exceptions_electricore,
)

# Verdicts electricore jugés fiables pour écraser le mesuré stocké (ADR 0030
# décision 1) — les termes du glossaire electricore, accents compris
# (CONTEXT.md « Qualité »).
_QUALITES_FIABLES = ('réelle', 'estimée')


class SouscriptionPullMetaPeriodesService(models.AbstractModel):
    _name = 'souscription.pull.meta.periodes.service'
    _description = "Pull unifié des méta-périodes electricore, gardé par l'empreinte (ADR 0030, #235)"

    def pull(self, souscriptions, mois):
        """Scope **facturation** (#233/#235) : un mois, crée les Périodes
        manquantes (create-missing) et rafraîchit les existantes selon la
        politique gardée par l'empreinte (docstring du module).

        Args:
            souscriptions: le périmètre déjà voulu par l'appelant — Périmètre
                de campagne du mois pour la Campagne (#341) — aucun filtre
                supplémentaire ici, seules les souscriptions à RSC résolue
                participent au flux.
            mois: n'importe quelle date du mois à tirer (année/mois seuls
                comptent).

        Returns:
            tuple[list[str], list[str], list[str], list[str], list[tuple]] :
            `(creees, rafraichies, inchangees, conservees, erreurs)`, même
            gabarit que les deux autres pulls (sorties C15, sync F15, #341)
            — consommées par la méthode-données de la Campagne puis
            emballées en toast (#158/#176). `erreurs` porte des triplets
            `(libellé, res_model, res_id)` (#366) — les quatre autres
            listes restent des libellés simples.
        """
        return self._pull_un_mois(souscriptions, mois, creer_manquantes=True)

    def refresh(self, souscriptions, mois):
        """Scope **refresh** (#235 AC6) : comme `pull()`, mais ne crée
        **jamais** de Période manquante. Consommé par la Régularisation pour
        rafraîchir le mesuré d'un mois candidat avant de calculer l'écart."""
        return self._pull_un_mois(souscriptions, mois, creer_manquantes=False)

    def _pull_un_mois(self, souscriptions, mois, *, creer_manquantes):
        """Un seul appel de flux `meta_periodes` pour `mois`, appliqué selon
        la politique gardée par l'empreinte à toutes les souscriptions à RSC
        de `souscriptions` — brique partagée par `pull()` et `refresh()`."""
        client = self.env['souscription.electricore.client'].client()
        Periode = self.env['souscription.periode']
        par_rsc = {s.ref_situation_contractuelle: s for s in souscriptions if s.ref_situation_contractuelle}

        creees, rafraichies, inchangees, conservees, erreurs = [], [], [], [], []
        if not par_rsc:
            return creees, rafraichies, inchangees, conservees, erreurs

        # `mois_cle_requete` : le mois demandé au serveur — sert à construire
        # `mois_str` et, en repli, à chercher les Périodes déjà amorcées dont
        # la RSC n'est pas revenue dans le lot (aucune `meta` disponible pour
        # ces cas, cf. plus bas). La recherche par (souscription, mois) d'une
        # RSC **présente** dans le flux dérive plutôt son `mois_cle` de
        # `meta.debut` (dans `_appliquer_une`, même idiome que
        # `_amorcer_depuis_meta`) — défensif si jamais le serveur tronque le
        # mois différemment de ce qui a été demandé.
        mois_cle_requete = fields.Date.to_date(mois).replace(day=1)
        mois_str = fields.Date.to_string(mois_cle_requete)
        rsc_traitees = set()

        with (
            traduire_exceptions_electricore(),
            self._ouvrir_flux(client, mois_str, list(par_rsc)) as stream,
        ):
            for meta in stream:
                souscription = par_rsc.get(meta.ref_situation_contractuelle)
                if souscription is None:
                    continue  # RSC hors du filtre demandé, ignorée silencieusement
                rsc_traitees.add(meta.ref_situation_contractuelle)
                try:
                    # Savepoint par élément (skip-and-report, ADR 0011) :
                    # un échec de mapping/contrainte sur une RSC ne doit
                    # ni écrire de résultat partiel ni casser le curseur
                    # pour les RSC suivantes du même lot.
                    with self.env.cr.savepoint():
                        self._appliquer_une(
                            Periode,
                            souscription,
                            meta,
                            creer_manquantes=creer_manquantes,
                            creees=creees,
                            rafraichies=rafraichies,
                            inchangees=inchangees,
                            conservees=conservees,
                        )
                except Exception as exc:
                    # Skip-and-report durable (#341, ADR 0036 décision
                    # 8a) : l'erreur va au chatter de la souscription
                    # fautive, au point d'échec, pour les deux chemins
                    # (passage du matin comme bouton « Rafraîchir maintenant »).
                    souscription.message_post(body=f'Pull méta-périodes ({mois_str}) : échec — {exc}')
                    # Triplet (libellé, modèle, id) — pas juste le libellé
                    # (#366) : porte de quoi construire un lien HTML vers
                    # l'enregistrement fautif au moment du post au journal
                    # de la Campagne, sans changer le gabarit des quatre
                    # autres listes (labels seuls).
                    erreurs.append(
                        (f'{souscription.name} ({mois_str}) : {exc}', 'souscription.souscription', souscription.id)
                    )

        # Mois absent du flux (ADR 0030 décision 1) : une Période déjà
        # amorcée dont la RSC n'est pas revenue dans ce lot est conservée et
        # signalée — « je ne sais pas » n'écrase pas « je savais ».
        rsc_absentes = [rsc for rsc in par_rsc if rsc not in rsc_traitees]
        if rsc_absentes:
            souscription_ids = [par_rsc[rsc].id for rsc in rsc_absentes]
            existantes = Periode.search(
                [
                    ('souscription_id', 'in', souscription_ids),
                    ('mois', '=', mois_cle_requete),
                ]
            )
            for periode in existantes:
                conservees.append(f'{periode.souscription_id.name} ({periode.mois_annee}) : mois absent du flux')
            if creer_manquantes:
                sans_periode = (
                    self.env['souscription.souscription'].browse(souscription_ids) - existantes.souscription_id
                )
                for souscription in sans_periode:
                    Periode._creer_sans_donnee(souscription, mois_cle_requete)
                    creees.append(f'{souscription.name} ({mois_str}) : aucune donnée Enedis')

        return creees, rafraichies, inchangees, conservees, erreurs

    def _appliquer_une(
        self, Periode, souscription, meta, *, creer_manquantes, creees, rafraichies, inchangees, conservees
    ):
        """Applique la politique gardée par l'empreinte (ADR 0030 décision 1)
        à un couple `(souscription, mois)` face à une `meta` du flux — le mois
        se dérive de `meta.debut` (même idiome que `_amorcer_depuis_meta`)."""
        mois_cle = fields.Date.to_date(meta.debut).replace(day=1)
        existante = Periode.search(
            [
                ('souscription_id', '=', souscription.id),
                ('mois', '=', mois_cle),
            ],
            limit=1,
        )

        if not existante:
            if creer_manquantes:
                Periode._amorcer_depuis_meta(souscription, meta)
                creees.append(f'{souscription.name} ({meta.mois_annee})')
            return  # scope refresh : ne crée jamais (#235 AC6)

        # Hors empreinte : signalements (electricore ADR-0060) et formule du mois
        # (#783) se recopient à chaque tirage, tant que la Période n'est pas émise.
        if not existante._est_facturee_emise():
            hors_empreinte = {**existante._vals_signalements(meta), **existante._vals_formule(meta)}
            if not hors_empreinte['formule_enedis']:
                hors_empreinte.pop('formule_enedis')  # Enedis ne dit rien : la Période garde ce qu'elle a
            changes = {champ: valeur for champ, valeur in hors_empreinte.items() if existante[champ] != valeur}
            if changes:
                existante.write(changes)

        if existante.source_hash and existante.source_hash == meta.source_hash:
            inchangees.append(f'{souscription.name} ({meta.mois_annee})')
            return

        qualite = meta.qualite or 'incalculable'
        if qualite not in _QUALITES_FIABLES and existante.qualite != 'absente':
            conservees.append(f'{souscription.name} ({meta.mois_annee}) : qualité {qualite}')
            return

        existante._rafraichir_depuis_meta(meta)
        rafraichies.append(f'{souscription.name} ({meta.mois_annee})')

    def _ouvrir_flux(self, client, mois_str, rsc):
        """Point de transport unique : ouvre le flux `meta_periodes` (context
        manager). Seul endroit qui parle réseau — c'est la couture patchée en
        tests (réponses en boîte, rien d'autre n'est mocké)."""
        return client.meta_periodes(mois=mois_str, rsc=rsc)

    # === Pull des sorties C15 (#246, ADR 0031 décisions 1-2, tranche 1 du
    # chantier résiliations #21) : `date_fin` gouvernée par le fait C15, à
    # auteur unique. Application directe, pas de modèle-file — la sortie
    # porte deux scalaires qui se projettent intégralement (date -> date_fin,
    # provenance -> chatter). `sorties()` est un RPC (pas un flux) : une RSC
    # encore présente ou inconnue n'apparaît simplement pas dans la réponse
    # (cas nominal « pas sortie »), jamais d'erreur.

    def pull_sorties(self, souscriptions):
        """Pull des sorties C15 sur toutes les souscriptions non résiliées à
        RSC de `souscriptions` — périmètre déjà voulu par l'appelant (bouton
        autonome ; le câblage dans l'ordre de la campagne relève de la
        tranche 3 du chantier #21).

        Idempotence par comparaison de champ (`_appliquer_une_sortie`) :
        absente -> écrit + chatter (code C15, date brute) ; identique ->
        noop strict (aucune écriture, aucune trace) ; différente (Enedis
        redate) -> corrige + trace. `CFNS` est strictement équivalent à
        `RES` : le code n'apparaît qu'au message, jamais de branche
        comportementale.

        Args:
            souscriptions: le périmètre déjà voulu par l'appelant — seules
                les souscriptions à RSC résolue participent à l'appel.

        Returns:
            tuple[list[str], list[str], list[str], list[tuple]]: `(ecrites,
            corrigees, inchangees, erreurs)` consommées par la notification
            du bouton. `erreurs` porte des triplets `(libellé, res_model,
            res_id)` (#366) — les trois autres listes restent des libellés
            simples.
        """
        client = self.env['souscription.electricore.client'].client()
        par_rsc = {s.ref_situation_contractuelle: s for s in souscriptions if s.ref_situation_contractuelle}

        ecrites, corrigees, inchangees, erreurs = [], [], [], []
        if not par_rsc:
            return ecrites, corrigees, inchangees, erreurs

        with traduire_exceptions_electricore():
            lignes = self._appeler_sorties(client, list(par_rsc))

        for ligne in lignes:
            souscription = par_rsc.get(ligne.ref_situation_contractuelle)
            if souscription is None:
                continue  # RSC hors du filtre demandé, ignorée silencieusement
            try:
                # Savepoint par élément (skip-and-report, ADR 0011) : une
                # ligne invalide ne doit ni écrire de résultat partiel ni
                # casser le curseur pour les lignes suivantes du même lot.
                with self.env.cr.savepoint():
                    self._appliquer_une_sortie(
                        souscription, ligne, ecrites=ecrites, corrigees=corrigees, inchangees=inchangees
                    )
            except Exception as exc:
                # Skip-and-report durable (#341, ADR 0036 décision 8a) :
                # même geste que le pull méta-périodes — chatter de la
                # souscription fautive, au point d'échec, chemin manuel
                # comme futur automate.
                souscription.message_post(body=f'Pull sorties C15 : échec — {exc}')
                erreurs.append(
                    (
                        f'{souscription.name} ({ligne.ref_situation_contractuelle}) : {exc}',
                        'souscription.souscription',
                        souscription.id,
                    )
                )

        return ecrites, corrigees, inchangees, erreurs

    def _appliquer_une_sortie(self, souscription, ligne, *, ecrites, corrigees, inchangees):
        """Idempotence par comparaison de champ (ADR 0031 décision 2).

        Convention de borne : le C15 est demi-ouvert (« sortie le J » =
        absente dès J) -> dernier jour servi, `date_fin = date_sortie - 1
        jour` — la conversion vit à cette couture et nulle part ailleurs
        (préserve la lecture inclusive déjà codée par `_compute_etat` et le
        périmètre de campagne)."""
        date_fin = ligne.date_sortie - timedelta(days=1)
        if souscription.date_fin == date_fin:
            inchangees.append(souscription.name)
            return  # noop strict : aucune écriture, aucune trace nulle part

        ancienne = souscription.date_fin
        souscription.date_fin = date_fin
        if ancienne:
            souscription.message_post(
                body=(
                    f'Sortie C15 ({ligne.evenement_declencheur}) : date de fin corrigée '
                    f'{ancienne} → {date_fin} (date de sortie Enedis brute : {ligne.date_sortie}).'
                )
            )
            corrigees.append(souscription.name)
        else:
            souscription.message_post(
                body=(
                    f'Sortie C15 ({ligne.evenement_declencheur}) : date de fin {date_fin} '
                    f'(date de sortie Enedis brute : {ligne.date_sortie}).'
                )
            )
            ecrites.append(souscription.name)

    def _appeler_sorties(self, client, rsc):
        """Point de transport unique du pull des sorties C15 : un RPC (pas un
        flux) sur `sorties(rsc=...)` (`electricore_client` 0.5.0) — rend un
        sous-ensemble du lot envoyé, jamais plus, ordre non garanti. Seul
        endroit qui parle réseau pour ce pull ; couture patchée en tests."""
        return client.sorties(rsc=rsc)
