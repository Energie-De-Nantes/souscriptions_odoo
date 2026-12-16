"""Traiter une Période à la main (#406) : corriger les quantités, ou écrire ses lignes."""

from datetime import date

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import tagged

from .common import SouscriptionsTestCase, client_flux_factice, patcher_client_fabrique, periode_meta

RSC = 'RSC-00000000000004'


@tagged('souscriptions', 'souscriptions_pile', 'post_install', '-at_install')
class TestPeriodeLignes(SouscriptionsTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.energie = cls.env.ref('souscriptions_odoo.souscriptions_product_energie_base')
        cls.prestation = cls.env.ref('souscriptions_odoo.souscriptions_product_prestation_enedis')
        cls.tva = cls.env['account.tax'].create({'name': 'TVA 20 lignes', 'amount': 20.0, 'type_tax_use': 'sale'})
        cls.energie.taxes_id = [(6, 0, cls.tva.ids)]
        cls.c4 = cls.env['souscription.souscription'].create(
            {
                'partner_id': cls.partner_company.id,
                'pdl': '14000000000444',
                'type_tarif': 'base',
                'puissance_hors_grille': '42 / 48 / 60 / 60 kVA',
                'motif_facturation_manuelle': 'C4',
                'date_debut': date(2023, 1, 1),
                'ref_situation_contractuelle': RSC,
            }
        )

    def _periode(self, souscription, **vals):
        return self.env['souscription.periode'].create(
            {
                'souscription_id': souscription.id,
                'date_debut': date(2024, 1, 1),
                'date_fin': date(2024, 2, 1),
                'qualite': 'réelle',
                **vals,
            }
        )

    def _ecrire(self, periode):
        periode.ligne_ids = [
            (0, 0, {'product_id': self.energie.id, 'name': 'Énergie HPH', 'quantite': 1000.0, 'prix_unitaire': 0.2}),
            (0, 0, {'product_id': self.prestation.id, 'name': 'Dépassement', 'prix_unitaire': 37.23}),
        ]

    def _signer(self, periode):
        periode.verification_note = 'Calcul du tableur joint'
        periode.action_verifier()

    def test_c4_de_bout_en_bout_dans_le_meme_lot(self):
        periode = self._periode(self.c4)
        autre = self._periode(self.souscription_base, energie_base_kwh=280.0)
        self.assertTrue(periode.lignes_a_la_main, 'hors grille : lignes à la main d’office')
        with self.assertRaises(UserError):  # rien d'écrit : rien à signer
            self._signer(periode)
        self._ecrire(periode)
        self.assertAlmostEqual(periode.montant_prevu, 237.23, places=2)
        self._signer(periode)
        (self.c4 | self.souscription_base).creer_factures()
        self.assertTrue(autre.facture_id)
        facture = periode.facture_id
        facture.action_post()
        lignes = facture.invoice_line_ids.filtered(lambda l: l.display_type == 'product')
        self.assertEqual(lignes.mapped('name'), ['Énergie HPH', 'Dépassement'])
        self.assertEqual(lignes[0].tax_ids, self.tva, 'la TVA suit le produit')
        self.assertAlmostEqual(facture.amount_untaxed, 237.23, places=2)
        html, _type = self.env['ir.actions.report']._render_qweb_html('account.account_invoices', facture.ids)
        self.assertIn('42 / 48 / 60 / 60 kVA', html.decode())

    def test_fige_a_l_emission(self):
        periode = self._periode(self.c4)
        self._ecrire(periode)
        self._signer(periode)
        periode._creer_facture().action_post()
        with self.assertRaises(UserError):
            periode.ligne_ids[0].prix_unitaire = 0.3
        with self.assertRaises(UserError):
            periode.ligne_ids.unlink()
        with self.assertRaises(UserError):
            self._ecrire(periode)
        with self.assertRaises(UserError):
            periode.lignes_a_la_main = False

    def test_retoucher_apres_signature_redemande_une_signature(self):
        periode = self._periode(self.c4)
        self._ecrire(periode)
        self._signer(periode)
        self.assertFalse(periode.a_la_main)
        periode.ligne_ids[0].prix_unitaire = 0.3
        self.assertTrue(periode.a_la_main)

    def test_un_rafraichissement_garde_les_lignes_et_la_signature(self):
        periode = self._periode(self.c4, source_hash='H1')
        self._ecrire(periode)
        self._signer(periode)
        meta = periode_meta(
            ref_situation_contractuelle=RSC, pdl=self.c4.pdl, source_hash='H2', qualite='réelle', energie_base_kwh=990.0
        )
        with patcher_client_fabrique(client_flux_factice('meta_periodes', [meta])):
            self.env['souscription.pull.meta.periodes.service'].pull(self.c4, date(2024, 1, 1))
        self.assertEqual(periode.energie_base_kwh, 990.0)
        self.assertEqual(len(periode.ligne_ids), 2)
        self.assertFalse(periode.a_la_main)

    def test_jours_et_puissance_corriges_changent_l_abonnement(self):
        periode = self._periode(self.souscription_base, energie_base_kwh=280.0)
        avant = periode.montant_prevu
        self.assertGreater(avant, 0)
        periode.write({'jours': 20, 'puissance_moyenne_kva': 6.0})
        self.assertLess(periode.montant_prevu, avant)
        abonnement = periode._creer_facture().invoice_line_ids.filtered(lambda l: 'Abonnement' in (l.name or ''))
        self.assertEqual(abonnement.filtered('product_id').quantity, 20)

    def test_montant_prevu_egal_a_la_facture(self):
        periode = self._periode(self.souscription_base, energie_base_kwh=280.0)
        prevu = periode.montant_prevu
        self.assertAlmostEqual(prevu, periode._creer_facture().amount_untaxed, places=1)

    def test_puissance_une_seule_et_hors_grille_seulement_a_la_main(self):
        with self.assertRaises(ValidationError):
            self.c4.puissance_souscrite = '36'
        with self.assertRaises(ValidationError):
            self.c4.motif_facturation_manuelle = False
        with self.assertRaises(ValidationError):
            self.souscription_base.puissance_souscrite = False
        with self.assertRaises(UserError):
            self.c4._prix_documents()

    def test_regularisation_laisse_les_lignes_a_la_main(self):
        periode = self._periode(self.c4, energie_base_kwh=1000.0)
        self._ecrire(periode)
        self._signer(periode)
        periode._creer_facture().action_post()
        periode.energie_base_kwh = 1200.0
        regularisation = self.env['souscription.regularisation'].create({'souscription_id': self.c4.id})
        with patcher_client_fabrique(client_flux_factice('meta_periodes', [])):
            regularisation._recalculer()
        self.assertFalse(regularisation.ligne_ids)
        self.assertIn('lignes écrites à la main', regularisation.signalements)
