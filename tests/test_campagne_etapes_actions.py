"""Tests des boutons d'étape de la Campagne de facturation (#158, ADR 0025).

Chaque étape délègue à une action déjà couverte ailleurs — aucune nouvelle
couture réseau : `_ouvrir_flux` (pull, cf. test_pull_meta_periodes.py) et
`_tirer_prestations` (sync F15, cf. test_sync_prestations.py) sont patchées
exactement comme dans ces suites. « Facturer » a son propre fichier,
test_campagne_facturer.py.

Dates dans la couverture de la grille de prix fixture (2024, tests/common.py).
"""

from datetime import date
from unittest.mock import MagicMock

from odoo.addons.souscriptions_odoo.models.core import souscription_refacturation as refacturation_module
from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .common import (
    SouscriptionsTestCase,
    client_flux_factice,
    patcher_client_fabrique,
    patcher_transport,
)
from .common import periode_meta as _periode_meta_partage


def _periode_meta(**kwargs):
    """Overrides locaux de campagne (RSC/PDL/mois de mars) par-dessus le stub
    partagé (`periode_meta`, tests/common.py, #356)."""
    overrides = dict(
        ref_situation_contractuelle='RSC-CAMPAGNE-BASE',
        pdl=None,
        mois_annee='2024-03',
        debut='2024-03-01',
        fin='2024-04-01',
        source_hash='hash-campagne',
    )
    overrides.update(kwargs)
    return _periode_meta_partage(**overrides)


@tagged('souscriptions', 'souscriptions_campagne', 'post_install', '-at_install')
class TestCampagneEtapePullMetaPeriodes(SouscriptionsTestCase):
    MOIS = date(2024, 3, 1)

    def setUp(self):
        super().setUp()
        self.souscription_base.with_context(rsc_automatisme=True).write(
            {'ref_situation_contractuelle': 'RSC-CAMPAGNE-BASE'}
        )
        self.campagne = self.env['souscription.campagne.facturation'].create({'mois': self.MOIS})

    def test_bouton_pull_agit_directement_et_retourne_une_notification(self):
        """AC #176 : le bouton n'ouvre plus de fenêtre — il tire directement
        (Périmètre de campagne du mois) et retourne un toast, pas une
        ouverture de fenêtre."""
        client = client_flux_factice('meta_periodes', [_periode_meta()])
        with patcher_client_fabrique(client):
            action = self.campagne.action_pull_meta_periodes()

        self.assertEqual(action['type'], 'ir.actions.client')
        self.assertEqual(action['tag'], 'display_notification')
        params = action['params']
        self.assertIn('Créées : 1', params['message'])
        self.assertIn('Rafraîchies : 0', params['message'])
        self.assertIn('Erreurs : 0', params['message'])
        self.assertEqual(params['type'], 'success')
        self.assertFalse(params['sticky'], "pas d'erreur -> toast auto-dismiss")

        periode = self.env['souscription.periode'].search(
            [('souscription_id', '=', self.souscription_base.id), ('mois', '=', self.MOIS)]
        )
        self.assertEqual(len(periode), 1)

    def test_bouton_pull_pose_demande(self):
        """Symétrie avec l'automate d'amorçage (#343, grill 19/07) : le clic
        manuel pose aussi `demande` sur cette étape 'derive' — même
        sémantique post-succès que la passe d'amorçage, et la campagne sort
        de la recherche du cron (`demande=False`)."""
        client = client_flux_factice('meta_periodes', [_periode_meta()])
        with patcher_client_fabrique(client):
            self.campagne.action_pull_meta_periodes()

        etape = self.campagne.etape_ids.filtered(lambda e: e.code == 'pull_meta_periodes')
        self.assertTrue(etape.demande)

    def test_bouton_pull_toast_sticky_quand_une_souscription_echoue(self):
        """AC #176 : skip-and-report préservé — un échec sur une souscription
        n'interrompt pas le lot, apparaît au compteur d'erreurs, et rend le
        toast sticky."""
        meta_invalide = _periode_meta(debut=None)  # déclenche une erreur de mapping (Date invalide)
        client = client_flux_factice('meta_periodes', [meta_invalide])
        with patcher_client_fabrique(client):
            action = self.campagne.action_pull_meta_periodes()

        params = action['params']
        self.assertIn('Erreurs : 1', params['message'])
        self.assertEqual(params['type'], 'warning')
        self.assertTrue(params['sticky'], 'une erreur -> toast sticky')

    def test_pull_idempotent_via_la_campagne(self):
        """AC #176 : rejouer le pull deux fois ne double pas la période
        (create-missing-only préservé, #77/#158)."""
        client = client_flux_factice('meta_periodes', [_periode_meta()])
        for _run in range(2):
            with patcher_client_fabrique(client):
                self.campagne.action_pull_meta_periodes()

        periode = self.env['souscription.periode'].search(
            [('souscription_id', '=', self.souscription_base.id), ('mois', '=', self.MOIS)]
        )
        self.assertEqual(len(periode), 1, 'idempotent : une seule période après deux runs')

    def test_bouton_generique_dispatch_vers_pull(self):
        """`action_executer` de la ligne d'étape « pull » délègue à
        `campagne.action_pull_meta_periodes` — un seul point de dispatch (#158)."""
        etape = self.campagne.etape_ids.filtered(lambda e: e.code == 'pull_meta_periodes')
        client = client_flux_factice('meta_periodes', [])
        with patcher_client_fabrique(client):
            action = etape.action_executer()
        self.assertEqual(action['tag'], 'display_notification')

    def test_methode_donnees_rend_le_tuple_sans_passer_par_le_toast(self):
        """#341, ADR 0036 décision 13 : `_pull_meta_periodes_donnees` — la
        méthode-données consommée par le bouton — est exercée directement,
        sans passer par le payload `display_notification`. Même gabarit que
        les deux autres pulls (sorties C15, sync F15)."""
        client = client_flux_factice('meta_periodes', [_periode_meta()])
        with patcher_client_fabrique(client):
            creees, rafraichies, inchangees, conservees, erreurs = self.campagne._pull_meta_periodes_donnees()

        self.assertEqual(len(creees), 1)
        self.assertFalse(rafraichies)
        self.assertFalse(inchangees)
        self.assertFalse(conservees)
        self.assertFalse(erreurs)


@tagged('souscriptions', 'souscriptions_campagne', 'post_install', '-at_install')
class TestCampagneEtapeSyncF15(SouscriptionsTestCase):
    MOIS = date(2024, 3, 1)

    def setUp(self):
        super().setUp()
        self.fake_client = MagicMock(url='https://electricore.example.test', api_key='fake-api-key')
        patcher = patcher_client_fabrique(self.fake_client)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.souscription_base.with_context(rsc_automatisme=True).write(
            {'ref_situation_contractuelle': 'RSC-CAMPAGNE-F15'}
        )
        self.campagne = self.env['souscription.campagne.facturation'].create({'mois': self.MOIS})

    def test_bouton_sync_f15_delegue_a_laction_deja_couverte(self):
        """AC : le step sync F15 déclenche la sync, indépendamment du pull —
        même couture (_tirer_prestations, #147), aucune nouvelle."""
        ligne = {
            'reference': 'F15-CAMPAGNE-001',
            'pdl': 'PDL_TEST_STANDARD',
            'ref_situation_contractuelle': 'RSC-CAMPAGNE-F15',
            'id_ev': 'F180B',
            'libelle_ev': 'Mise en service',
            'taux_tva_applicable': '20.00',
            'prix_unitaire': 30.37,
            'quantite': 1.0,
        }
        with patcher_transport(
            refacturation_module.SouscriptionRefacturation, '_tirer_prestations', return_value=[ligne]
        ):
            self.campagne.action_sync_f15()

        presta = self.env['souscription.refacturation'].search([('reference', '=', 'F15-CAMPAGNE-001')])
        self.assertEqual(presta.souscription_id, self.souscription_base)

    def test_bouton_generique_dispatch_vers_sync_f15(self):
        etape = self.campagne.etape_ids.filtered(lambda e: e.code == 'sync_f15')
        with patcher_transport(refacturation_module.SouscriptionRefacturation, '_tirer_prestations', return_value=[]):
            action = etape.action_executer()
        self.assertEqual(action['type'], 'ir.actions.client')

    def test_lancer_sync_f15_debloque_verif_refacturations(self):
        """Le pull F15 gate sa vérif : « vérif refacturations » est bloquée
        tant que sync F15 n'a pas tourné, puis prête une fois lancé."""
        sync = self.campagne.etape_ids.filtered(lambda e: e.code == 'sync_f15')
        verif = self.campagne.etape_ids.filtered(lambda e: e.code == 'verif_refacturations')
        self.assertFalse(sync.fait)
        self.assertEqual(verif.etat_prerequis, 'bloquee')

        with patcher_transport(refacturation_module.SouscriptionRefacturation, '_tirer_prestations', return_value=[]):
            sync.action_executer()
        self.campagne.etape_ids.invalidate_recordset()

        self.assertTrue(sync.fait)
        self.assertEqual(verif.etat_prerequis, 'prete')


@tagged('souscriptions', 'souscriptions_campagne', 'post_install', '-at_install')
class TestCampagneStatutFacturationPeriodeOuverture(SouscriptionsTestCase):
    """#284 : une Période d'ouverture (`facture_legacy_ref`, #107) porte une
    facture déjà créée ET émise dans l'ancien système (Odoo 17) — statut
    terminal `émise`, jamais `à facturer`, sinon le compteur dérivé reste bloqué
    à vie sur ces souscriptions."""

    MOIS = date(2024, 3, 1)
    FIN_MOIS = date(2024, 3, 31)

    def setUp(self):
        super().setUp()
        self.souscription_base.with_context(rsc_automatisme=True).write(
            {'ref_situation_contractuelle': 'RSC-CAMPAGNE-OUVERTURE'}
        )
        self.campagne = self.env['souscription.campagne.facturation'].create({'mois': self.MOIS})
        self.create_test_periode(
            self.souscription_base,
            date_debut=self.MOIS,
            date_fin=self.FIN_MOIS,
            facture_legacy_ref='FACT-PROD-2024-0099',
        )

    def test_periode_ouverture_classee_emise(self):
        self.assertEqual(self.campagne._statut_facturation(self.souscription_base), 'emise')

    def test_periode_ouverture_absente_du_reste_a_faire_et_du_travail(self):
        self.assertNotIn(self.souscription_base, self.campagne._reste_a_faire('facturer'))
        self.assertNotIn(self.souscription_base, self.campagne._souscriptions_a_facturer())


@tagged('souscriptions', 'souscriptions_campagne', 'post_install', '-at_install')
class TestCampagneEtapePreparerPrelevements(SouscriptionsTestCase):
    """#186, PRD #183 : étape après « Facturer », son domaine
    s'appuie sur `account.move.mode_paiement` porté par la Facture (#185,
    slice 1 de cette même PR)."""

    MOIS = date(2024, 3, 1)
    FIN_MOIS = date(2024, 3, 31)

    def setUp(self):
        super().setUp()
        # Seule souscription_base
        # est RSC-acquise (en_service), donc seule facturable — hphc reste
        # en_instance, hors du décompte « facturer ».
        self.souscription_base.with_context(rsc_automatisme=True).write(
            {'ref_situation_contractuelle': 'RSC-CAMPAGNE-PRELEV'}
        )
        self.campagne = self.env['souscription.campagne.facturation'].create({'mois': self.MOIS})

    def _etape(self):
        return self.campagne.etape_ids.filtered(lambda e: e.code == 'preparer_prelevements')

    def _facturer_le_mois(self):
        """Amène `facturer` à « fait » (prérequis de l'étape testée)
        en postant la facture du mois de souscription_base."""
        periode = self.create_test_periode(self.souscription_base, date_debut=self.MOIS, date_fin=self.FIN_MOIS)
        facture = periode._facturer()
        self.campagne.etape_ids.invalidate_recordset()
        return facture

    def test_etape_apparait_apres_facturer_avec_prerequis(self):
        """AC : dans le DAG, après « Facturer », gated dessus. Depuis
        #248 (ADR 0031 décision 4), `regulariser_clotures` s'intercale aussi
        après `facturer` (les deux étapes partagent ce prérequis, DAG
        pas pipeline) : on vérifie l'ordre relatif plutôt que l'adjacence
        stricte."""
        codes = list(self.env['souscription.campagne.etape']._selection_code())
        codes_ordonnes = [c for c, _ in codes]
        self.assertEqual(codes_ordonnes[-1], 'preparer_prelevements')
        self.assertLess(codes_ordonnes.index('facturer'), codes_ordonnes.index('preparer_prelevements'))

        etape = self._etape()
        self.assertEqual(etape.etat_prerequis, 'bloquee', 'facturer pas encore faite')

        self._facturer_le_mois()
        etape.invalidate_recordset()
        self.assertEqual(etape.etat_prerequis, 'prete')

    def test_action_bloquee_si_facturer_pas_faite(self):
        with self.assertRaises(UserError):
            self.campagne.action_preparer_prelevements()

    def test_bouton_retourne_une_liste_postees_residu_positif_mode_prelevement(self):
        """AC : postées, résidu > 0, mode = prélèvement, TOUTES périodes
        (pas seulement le mois de la campagne)."""
        self.souscription_base.mode_paiement = 'prelevement'
        facture_mois = self._facturer_le_mois()

        # Facture d'un mois antérieur, restée due : doit apparaître (le batch
        # mensuel embarque les rattrapages, comme en prod).
        periode_janvier = self.create_test_periode(
            self.souscription_base, date_debut=date(2024, 1, 1), date_fin=date(2024, 1, 31)
        )
        facture_janvier = periode_janvier._facturer()

        action = self.campagne.action_preparer_prelevements()
        self.assertEqual(action['res_model'], 'account.move')
        resultat = self.env['account.move'].search(
            action['domain'] + [('id', 'in', (facture_mois | facture_janvier).ids)]
        )
        self.assertEqual(set(resultat.ids), {facture_mois.id, facture_janvier.id})

    def test_facture_mode_vide_ou_soldee_jamais_dans_la_liste(self):
        """AC : le mode vide n'entre jamais dans ce domaine (il relève de la
        vue « Règlements en attente », #185) ; une facture soldée (chèque
        énergie, 0 €) non plus."""
        # mode_paiement vide (jamais mis à prélèvement) -> exclue malgré
        # résidu > 0.
        facture_mois = self._facturer_le_mois()
        self.assertFalse(self.souscription_base.mode_paiement)

        action = self.campagne.action_preparer_prelevements()
        resultat = self.env['account.move'].search(action['domain'] + [('id', '=', facture_mois.id)])
        self.assertFalse(resultat, 'mode vide : jamais dans ce domaine')

    def test_fait_reste_a_faire_tant_quun_residu_positif_sans_paiement(self):
        """AC : « fait » dérivé des factures DU MOIS et de leurs paiements —
        aucun champ de verrou. Reste à faire tant qu'une facture prélèvement
        du mois a un résidu > 0 ; fait une fois le paiement enregistré."""
        self.souscription_base.mode_paiement = 'prelevement'
        facture_mois = self._facturer_le_mois()
        etape = self._etape()

        self.assertGreater(facture_mois.amount_residual, 0.0)
        self.assertFalse(etape.fait)
        self.assertEqual(etape.nb_reste_a_faire, 1)

        journal = self.env['account.journal'].search([('type', '=', 'bank')], limit=1)
        wizard = (
            self.env['account.payment.register']
            .with_context(active_model='account.move', active_ids=facture_mois.ids)
            .create({'journal_id': journal.id})
        )
        wizard._create_payments()
        facture_mois.invalidate_recordset(['amount_residual'])
        etape.invalidate_recordset()

        self.assertAlmostEqual(facture_mois.amount_residual, 0.0, places=2)
        self.assertTrue(etape.fait)
        self.assertEqual(etape.nb_reste_a_faire, 0)

    def test_bouton_generique_dispatch_vers_preparer_prelevements(self):
        self.souscription_base.mode_paiement = 'prelevement'
        self._facturer_le_mois()
        etape = self._etape()

        action = etape.action_executer()

        self.assertEqual(action['type'], 'ir.actions.act_window')
        self.assertEqual(action['res_model'], 'account.move')

    def test_aucun_champ_verrou_ajoute_sur_periode_ou_facture(self):
        """AC (esprit ADR 0025) : aucun nouveau champ de verrou sur Période ni
        sur account.move au-delà du related `mode_paiement` (#185, plomberie
        dérivée, jamais un verrou)."""
        for modele in ('souscription.periode', 'account.move'):
            for nom_champ in self.env[modele]._fields:
                self.assertNotIn('prelevement', nom_champ.lower(), f'{modele}.{nom_champ} : champ inattendu')


@tagged('souscriptions', 'souscriptions_campagne', 'post_install', '-at_install')
class TestCampagneEtapeMotDuMois(SouscriptionsTestCase):
    """#314, ADR 0034 amendée (« Le marketing gate la facturation,
    délibérément ») : porte manuelle, troisième racine du DAG — même
    mécanique que Vérif périodes/Vérif refacturations
    (coche Validé + validé_par/validé_le, aucune action, aucun reste-à-faire).
    """

    MOIS = date(2024, 3, 1)

    def setUp(self):
        super().setUp()
        self.campagne = self.env['souscription.campagne.facturation'].create({'mois': self.MOIS})

    def _etape(self, code):
        return self.campagne.etape_ids.filtered(lambda e: e.code == code)

    def test_mot_du_mois_est_une_racine_sans_prerequis(self):
        """AC : apparaît comme racine du DAG, aucun prérequis."""
        etape = self._etape('mot_du_mois')
        self.assertEqual(etape.type_etape, 'porte')
        self.assertEqual(etape.etat_prerequis, 'prete')
        self.assertFalse(etape.bloquee_par)

    def test_valider_avec_une_lettre_vide_est_accepte(self):
        """AC : valider la porte avec une lettre VIDE est accepté — « rien à
        dire ce mois-ci » est une décision légitime, jamais bloquée par le
        contenu du champ `lettre_mois`."""
        self.assertFalse(self.campagne.lettre_mois)
        etape = self._etape('mot_du_mois')

        etape.write({'valide': True})

        self.assertTrue(etape.fait)
        self.assertEqual(etape.valide_par_id, self.env.user)
        self.assertTrue(etape.valide_le)
