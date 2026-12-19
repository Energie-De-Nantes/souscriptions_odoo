"""L'écran du mois (#409, PRD #403) : un parcours qui se lit d'un coup d'œil —
données reçues, prêtes ou à la main, émises, envoyées, réglées. Chaque
compteur filtre la liste en dessous, dans le même écran ; « Facturer le mois »
montre un récapitulatif avant de lancer."""

from datetime import date

from freezegun import freeze_time
from odoo.tests.common import tagged

from .common import SouscriptionsTestCase


@tagged('souscriptions', 'souscriptions_mois', 'post_install', '-at_install')
class TestEcranDuMois(SouscriptionsTestCase):
    MOIS = date(2024, 3, 1)

    def setUp(self):
        super().setUp()
        self.sans_donnee = self.souscription_base.copy({'pdl': 'PDL_TEST_SANS_DONNEE', 'ref_compteur': 'C3'})
        for souscription, rsc in (
            (self.souscription_base, 'RSC-MOIS-BASE'),
            (self.souscription_hphc, 'RSC-MOIS-HPHC'),
            (self.sans_donnee, 'RSC-MOIS-SANS'),
        ):
            souscription.with_context(rsc_automatisme=True).ref_situation_contractuelle = rsc
        self.campagne = self.env['souscription.campagne.facturation'].create({'mois': self.MOIS})
        self.prete = self._periode(self.souscription_base, energie_base_kwh=280.0)
        # Une raison durable : relancer la facturation ne la fait pas partir.
        self.a_la_main = self._periode(self.souscription_hphc, lignes_a_la_main=True)

    def _periode(self, souscription, **kwargs):
        return self.create_test_periode(souscription, date_debut=self.MOIS, date_fin=date(2024, 4, 1), **kwargs)

    def _facturer(self):
        self.campagne.action_facturer()
        with self.enter_registry_test_mode():
            self.env.ref('souscriptions_odoo.ir_cron_facturer_mois').method_direct_trigger()
        self.env.invalidate_all()

    def test_les_compteurs_partagent_le_perimetre(self):
        c = self.campagne
        self.assertEqual(c.nb_perimetre, 3)
        self.assertEqual(c.nb_recues, 2, 'le contrat sans Période attend ses données')
        self.assertEqual((c.nb_pretes, c.nb_a_la_main), (1, 1))
        self.assertEqual((c.nb_emises, c.nb_envoyees, c.nb_reglees), (0, 0, 0))

    def test_une_facture_avance_dans_le_parcours(self):
        self._facturer()
        self.assertEqual((self.campagne.nb_pretes, self.campagne.nb_emises), (0, 1))

        self.prete.facture_id.is_move_sent = True
        self.campagne.invalidate_recordset()
        self.assertEqual((self.campagne.nb_emises, self.campagne.nb_envoyees), (0, 1))

    def test_un_compteur_filtre_la_liste_en_dessous(self):
        self.campagne.action_filtrer_a_la_main()
        self.assertEqual(self.campagne.periode_ids, self.a_la_main)

        self.campagne.action_filtrer_pretes()
        self.assertEqual(self.campagne.periode_ids, self.prete)

    def test_facturer_le_mois_montre_un_recapitulatif(self):
        self.campagne.lettre_mois = '<p>Bonjour</p>'
        action = self.campagne.action_facturer_mois()
        recap = self.env[action['res_model']].with_context(action['context']).create({})

        self.assertEqual(recap.nb_pretes, 1)
        self.assertEqual(recap.nb_a_la_main, 1)
        self.assertAlmostEqual(recap.montant_prevu, self.prete.montant_prevu, places=2)
        self.assertTrue(recap.lettre_ecrite)

        recap.action_confirmer()
        self.assertTrue(self.campagne.facturation_en_cours)

    def test_le_recapitulatif_compare_au_mois_precedent(self):
        precedent = self.env['souscription.campagne.facturation'].create({'mois': date(2024, 2, 1)})
        self.create_test_periode(
            self.souscription_base, date_debut=date(2024, 2, 1), date_fin=self.MOIS, energie_base_kwh=100.0
        )
        precedent.action_facturer()
        with self.enter_registry_test_mode():
            self.env.ref('souscriptions_odoo.ir_cron_facturer_mois').method_direct_trigger()

        recap = self.env['souscription.facturer.mois'].with_context(default_campagne_id=self.campagne.id).create({})
        self.assertGreater(recap.montant_precedent, 0)


@tagged('souscriptions', 'souscriptions_mois', 'post_install', '-at_install')
class TestRelevesACommander(SouscriptionsTestCase):
    """Relevés M023 (#409) : le mois dit quand les commander, et où on en est."""

    def _mois(self):
        return self.env['souscription.campagne.facturation'].create({'mois': date(2024, 3, 1)})

    def test_trop_tot_avant_le_jour_de_commande(self):
        with freeze_time('2024-04-02'):
            self.assertIn('trop tôt', self._mois().releves_consigne)

    def test_a_commander_ensuite(self):
        with freeze_time('2024-04-03'):
            self.assertIn('à commander', self._mois().releves_consigne)

    def test_commandes_se_voit(self):
        with freeze_time('2024-04-05'):
            mois = self._mois()
            mois.action_releves_commandes()
            self.assertEqual(mois.releves_commandes_le, date(2024, 4, 5))
            self.assertIn('commandés le', mois.releves_consigne)

    def test_le_jour_de_commande_se_regle(self):
        self.env.company.jour_commande_m023 = 10
        with freeze_time('2024-04-05'):
            self.assertIn('trop tôt', self._mois().releves_consigne)
