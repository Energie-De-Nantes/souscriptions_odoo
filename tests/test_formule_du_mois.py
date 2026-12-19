"""La formule du mois vient de la méta-période (#416, electricore #783) : celle du
premier jour de la Période. Si elle change dans le mois, tout le mois reste à la
formule du 1er, avec une alerte qui dit quand et pour quoi."""

from datetime import date

from odoo.tests.common import tagged

from .common import SouscriptionsTestCase, client_flux_factice, patcher_client_fabrique, periode_meta

RSC = 'RSC-FORMULE'


@tagged('souscriptions', 'souscriptions_formule_mois', 'post_install', '-at_install')
class TestFormuleDuMois(SouscriptionsTestCase):
    def setUp(self):
        super().setUp()
        self.souscription_base.with_context(rsc_automatisme=True).ref_situation_contractuelle = RSC

    def _tirer(self, **meta):
        vals = dict(ref_situation_contractuelle=RSC, mois_annee='2024-03', debut='2024-03-01', fin='2024-04-01')
        client = client_flux_factice('meta_periodes', [periode_meta(**{**vals, **meta})])
        with patcher_client_fabrique(client):
            self.env['souscription.pull.meta.periodes.service'].pull(self.souscription_base, date(2024, 3, 1))
        return self.env['souscription.periode'].search(
            [('souscription_id', '=', self.souscription_base.id), ('mois', '=', date(2024, 3, 1))]
        )

    def test_la_periode_prend_la_formule_de_son_mois(self):
        periode = self._tirer(formule_tarifaire_fournisseur='hp_hc', energie_hp_kwh=180.0, energie_hc_kwh=100.0)
        self.assertEqual(periode.type_tarif_periode, 'hphc')
        self.assertNotIn('reglages', periode.raisons or '')

    def test_un_changement_en_cours_de_mois_donne_une_alerte(self):
        periode = self._tirer(
            formule_tarifaire_fournisseur='base',
            date_changement_formule_fournisseur='2024-03-15',
            nouvelle_formule_tarifaire_fournisseur='hp_hc',
        )
        self.assertEqual(periode.type_tarif_periode, 'base', 'tout le mois à la formule du 1er')
        self.assertIn('15/03/2024', periode.alertes)

    def test_le_contrat_qui_change_ne_touche_pas_la_formule_du_mois(self):
        periode = self._tirer(formule_tarifaire_fournisseur='base')
        self.souscription_base.type_tarif = 'hphc'
        self.assertEqual(periode.type_tarif_periode, 'base')
        self.assertNotIn('reglages', periode.raisons or '')

    def test_une_periode_emise_ne_change_jamais_de_formule(self):
        periode = self._tirer(formule_tarifaire_fournisseur='base')
        periode.facture_legacy_ref = 'FAC/EMISE'
        self._tirer(formule_tarifaire_fournisseur='hp_hc', source_hash='autre')
        self.assertEqual(periode.type_tarif_periode, 'base')

    def test_sans_formule_enedis_la_periode_suit_le_contrat(self):
        periode = self._tirer()
        self.assertEqual(periode.type_tarif_periode, 'base')
        self.assertFalse(periode.formule_enedis)

    def test_la_formule_arrive_meme_a_empreinte_inchangee(self):
        """La formule n'entre pas dans l'empreinte d'electricore : une Période déjà
        tirée la reçoit quand même au tirage suivant."""
        periode = self._tirer()
        self._tirer(formule_tarifaire_fournisseur='hp_hc')
        self.assertEqual(periode.formule_enedis, 'hphc')
        self.assertEqual(periode.type_tarif_periode, 'hphc')

    def test_un_contrat_lisse_garde_sa_provision_quand_sa_formule_change(self):
        self.souscription_base.write({'lisse': True, 'provision_mensuelle_kwh': 300.0})
        periode = self._tirer(formule_tarifaire_fournisseur='base')
        self.souscription_base.write({'type_tarif': 'hphc', 'provision_hp_kwh': 200.0, 'provision_hc_kwh': 100.0})
        self.assertEqual((periode.type_tarif_periode, periode.provision_base_kwh), ('base', 300.0))
        self.assertNotIn('provision', periode.raisons or '')

    def test_reprendre_le_contrat_garde_la_formule_d_enedis(self):
        periode = self._tirer(formule_tarifaire_fournisseur='hp_hc', energie_hp_kwh=180.0, energie_hc_kwh=100.0)
        periode.coeff_pro_periode = 0.07  # un autre écart, pour que la reprise ait lieu
        periode.action_reprendre_contrat()
        self.assertEqual(periode.type_tarif_periode, 'hphc')

    def test_une_formule_qui_change_fait_tomber_la_signature(self):
        periode = self._tirer(formule_tarifaire_fournisseur='base', qualite='incalculable', energie_base_kwh=None)
        periode.verification_note = 'Estimation saisie'
        periode.action_verifier()
        self._tirer(formule_tarifaire_fournisseur='hp_hc', qualite='incalculable', energie_base_kwh=None)
        self.assertFalse(periode.raisons_verifiees)

    def test_enedis_qui_ne_dit_plus_rien_ne_change_rien(self):
        periode = self._tirer(formule_tarifaire_fournisseur='hp_hc', energie_hp_kwh=180.0, energie_hc_kwh=100.0)
        self._tirer(source_hash='autre', energie_hp_kwh=180.0, energie_hc_kwh=100.0)
        self.assertEqual((periode.formule_enedis, periode.type_tarif_periode), ('hphc', 'hphc'))

    def test_une_periode_emise_garde_la_formule_affichee(self):
        periode = self._tirer(formule_tarifaire_fournisseur='base')
        periode.facture_legacy_ref = 'FAC/EMISE'
        self._tirer(formule_tarifaire_fournisseur='hp_hc', source_hash='autre')
        self.assertEqual(periode.formule_enedis, 'base')

    def test_hp_hc_incompletes_retiennent_la_periode(self):
        """Le compteur n'a compté qu'en Base une partie du mois : HP et HC sont partiels."""
        periode = self._tirer(
            formule_tarifaire_fournisseur='hp_hc',
            energie_hp_kwh=50.0,
            energie_hc_kwh=20.0,
            ventilation_hp_hc_complete=False,
        )
        self.assertIn('ventilation', periode.raisons)

    def test_un_aller_retour_dans_le_mois_n_alerte_pas(self):
        periode = self._tirer(
            formule_tarifaire_fournisseur='base',
            date_changement_formule_fournisseur='2024-03-15',
            nouvelle_formule_tarifaire_fournisseur='base',
        )
        self.assertNotIn('formule changée', periode.alertes or '')
