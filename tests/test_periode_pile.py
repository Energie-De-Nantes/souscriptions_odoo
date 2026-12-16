"""Pile « À la main » (#405, PRD #403) : ce qui sort du cas nominal attend
quelqu'un, avec sa raison, sans retenir les autres contrats."""

from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .common import SouscriptionsTestCase, client_flux_factice, patcher_client_fabrique, periode_meta

RSC = 'RSC-00000000000001'


@tagged('souscriptions', 'souscriptions_pile', 'post_install', '-at_install')
class TestPeriodePile(SouscriptionsTestCase):
    def _periode(self, souscription=None, **vals):
        return self.env['souscription.periode'].create(
            {
                'souscription_id': (souscription or self.souscription_base).id,
                'date_debut': date(2024, 1, 1),
                'date_fin': date(2024, 2, 1),
                **vals,
            }
        )

    def _pull(self, metas, souscriptions=None):
        with patcher_client_fabrique(client_flux_factice('meta_periodes', metas)):
            return self.env['souscription.pull.meta.periodes.service'].pull(
                souscriptions or self.souscription_base, date(2024, 1, 1)
            )

    def _signer(self, periode, note='Estimé sur le mois précédent'):
        periode.verification_note = note
        periode.action_verifier()

    # --- Raisons ---

    def test_cas_nominal_hors_de_la_pile(self):
        periode = self._periode(energie_base_kwh=280.0, qualite='réelle')
        self.assertFalse(periode.a_la_main)
        self.assertFalse(periode.raison)
        self.assertFalse(periode.a_la_main_depuis)
        self.assertEqual(periode.display_name, f'{self.souscription_base.name} — Janvier 2024')

    def test_incalculable_non_lisse_ne_part_pas_a_zero(self):
        periode = self._periode(qualite='incalculable')
        self.assertEqual(periode.raison, 'incalculable')
        self.assertTrue(periode.a_la_main_depuis)
        self.assertIn('index', periode.consigne)
        with self.assertRaises(UserError):
            periode._creer_facture()

    def test_incalculable_lisse_passe_sur_sa_provision(self):
        periode = self._periode(
            self.souscription_hphc, qualite='incalculable', provision_hp_kwh=150.0, provision_hc_kwh=100.0
        )
        self.assertFalse(periode.a_la_main)
        self.assertTrue(periode._creer_facture())

    def test_lisse_sans_provision(self):
        periode = self._periode(self.souscription_hphc, qualite='réelle', provision_hp_kwh=0.0, provision_hc_kwh=0.0)
        self.assertEqual(periode.raison, 'provision')
        periode.provision_hp_kwh = 150.0
        self.assertFalse(periode.a_la_main)

    def test_pdl_different(self):
        periode = self._periode(qualite='réelle', energie_base_kwh=280.0, pdl_enedis='14999999999999')
        self.assertEqual(periode.raison, 'pdl')
        self.souscription_base.pdl = '14999999999999'
        self.assertFalse(periode.a_la_main)

    def test_contrat_facture_a_la_main_chaque_mois(self):
        self.souscription_base.motif_facturation_manuelle = 'C4'
        janvier = self._periode(qualite='réelle', energie_base_kwh=280.0)
        fevrier = self._periode(
            qualite='réelle', energie_base_kwh=250.0, date_debut=date(2024, 2, 1), date_fin=date(2024, 3, 1)
        )
        self.assertEqual((janvier | fevrier).mapped('raison'), ['manuel', 'manuel'])
        self.assertIn('C4', janvier.consigne)
        self._signer(janvier)
        self.assertFalse(janvier.a_la_main)
        self.assertTrue(fevrier.a_la_main, 'la signature ne vaut que pour son mois')

    def test_alertes_sans_bloquer(self):
        self.souscription_base.mode_paiement = False
        periode = self._periode(qualite='estimée', energie_base_kwh=280.0, puissance_moyenne_kva=9.0)
        self.assertFalse(periode.a_la_main)
        for attendu in ('estimée', '9 kVA', 'mode de paiement'):
            self.assertIn(attendu, periode.alertes)

    # --- Signature ---

    def test_signer_exige_une_explication_et_laisse_une_trace(self):
        periode = self._periode(qualite='incalculable')
        with self.assertRaises(UserError):
            periode.action_verifier()
        periode.energie_base_kwh = 250.0
        self._signer(periode, 'Estimé sur décembre')
        self.assertFalse(periode.a_la_main)
        self.assertEqual(periode.verifie_par_id, self.env.user)
        self.assertEqual(periode.raison, 'incalculable', 'la raison reste lisible après signature')
        self.assertIn('Estimé sur décembre', self.souscription_base.message_ids[0].body)
        facture = periode._creer_facture()
        energie = facture.invoice_line_ids.filtered(lambda l: l.name == 'Énergie Base')
        self.assertEqual(energie.quantity, 250.0)

    def test_nouvelle_raison_apres_signature_remet_dans_la_pile(self):
        periode = self._periode(qualite='incalculable')
        self._signer(periode)
        periode.pdl_enedis = '14999999999999'
        self.assertTrue(periode.a_la_main)

    def test_depuis_ne_bouge_pas_tant_que_la_periode_attend(self):
        periode = self._periode(qualite='incalculable')
        depuis = periode.a_la_main_depuis = periode.a_la_main_depuis.replace(year=2023)
        self.env.flush_all()
        periode.pdl_enedis = '14999999999999'
        self.assertEqual(periode.a_la_main_depuis, depuis)

    # --- Facturation : ne bloque personne, aucun chemin ne contourne ---

    def test_creer_factures_laisse_la_pile_et_facture_le_reste(self):
        bloquee = self._periode(qualite='incalculable')
        prete = self._periode(self.souscription_hphc, qualite='réelle', provision_hp_kwh=150.0, provision_hc_kwh=100.0)
        (self.souscription_base | self.souscription_hphc).creer_factures()
        self.assertFalse(bloquee.facture_id)
        self.assertTrue(prete.facture_id)

    def test_brouillon_dont_la_periode_entre_dans_la_pile_ne_s_emet_pas(self):
        periode = self._periode(qualite='réelle', energie_base_kwh=280.0)
        facture = periode._creer_facture()
        periode.pdl_enedis = '14999999999999'
        with self.assertRaises(UserError):
            facture.action_post()
        self.assertEqual(facture.state, 'draft')

    def test_periode_emise_hors_de_la_pile(self):
        periode = self._periode(qualite='réelle', energie_base_kwh=280.0)
        periode._creer_facture().action_post()
        periode.qualite = 'incalculable'
        self.assertFalse(periode.a_la_main)

    def test_campagne_avance_sans_le_contrat_de_la_pile(self):
        souscriptions = self.souscription_base | self.souscription_hphc
        souscriptions.write({'date_debut': date(2023, 12, 1)})
        self.souscription_base.ref_situation_contractuelle = RSC
        self.souscription_hphc.ref_situation_contractuelle = 'RSC-00000000000002'
        self._periode(qualite='incalculable')
        prete = self._periode(self.souscription_hphc, qualite='réelle', provision_hp_kwh=150.0, provision_hc_kwh=100.0)
        campagne = self.env['souscription.campagne.facturation'].create({'mois': date(2024, 1, 1)})
        self.assertEqual(campagne._reste_a_faire('creer_factures') & souscriptions, self.souscription_hphc)
        self.souscription_hphc.creer_factures()
        self.assertFalse(
            campagne._reste_a_faire('creer_factures') & souscriptions, '« Émettre » n’attend plus personne'
        )
        prete.facture_id.action_post()
        self.assertFalse(campagne._reste_a_faire('emettre_factures') & souscriptions)
        self.assertIn(self.souscription_base, campagne._souscriptions_par_bucket()['a_la_main'])

    # --- Pull : une Période par contrat ---

    def test_pull_cree_une_periode_meme_sans_donnee(self):
        self.souscription_base.write({'ref_situation_contractuelle': RSC, 'date_debut': date(2024, 1, 10)})
        creees, *_reste = self._pull([])
        periode = self.souscription_base.periode_ids
        self.assertEqual(len(creees), 1)
        self.assertEqual(periode.raison, 'absente')
        self.assertEqual((periode.date_debut, periode.date_fin), (date(2024, 1, 10), date(2024, 2, 1)))

    def test_les_donnees_qui_arrivent_vident_la_pile(self):
        """Bornes comprises : celles d'Enedis remplacent la date d'entrée souhaitée."""
        self.souscription_base.write({'ref_situation_contractuelle': RSC, 'date_debut': date(2024, 1, 10)})
        self._pull([])
        self._pull(
            [periode_meta(ref_situation_contractuelle=RSC, debut='2024-01-15', fin='2024-02-01', qualite='réelle')]
        )
        periode = self.souscription_base.periode_ids
        self.assertEqual(len(periode), 1)
        self.assertFalse(periode.a_la_main)
        self.assertEqual((periode.date_debut, periode.jours), (date(2024, 1, 15), 17))

    def test_incalculable_apres_absente_garde_l_estimation_signee(self):
        self.souscription_base.write({'ref_situation_contractuelle': RSC, 'date_debut': date(2023, 1, 1)})
        self._pull([])
        periode = self.souscription_base.periode_ids
        periode.energie_base_kwh = 250.0
        self._signer(periode)
        self._pull([periode_meta(ref_situation_contractuelle=RSC, qualite='incalculable', energie_base_kwh=None)])
        self.assertEqual(periode.qualite, 'incalculable')
        self.assertEqual(periode.energie_base_kwh, 250.0)
        self.assertFalse(periode.a_la_main)
