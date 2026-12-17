"""Contrôles comptables du contrat (#416) : voir toute l'année ce qui empêchera
d'envoyer ou d'encaisser, sans bloquer la facturation."""

from datetime import date
from unittest.mock import patch

from odoo.tests.common import new_test_user, tagged

from .common import SouscriptionsTestCase


@tagged('souscriptions', 'souscriptions_a_regler', 'post_install', '-at_install')
class TestContratARegler(SouscriptionsTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.contrat = cls.souscription_base
        cls.contrat.write({'ref_situation_contractuelle': 'RSC-REGLER', 'mode_paiement': 'virement'})
        cls.Souscription = cls.env['souscription.souscription']

    def _iban(self, partner):
        return self.env['res.partner.bank'].create(
            {'partner_id': partner.id, 'account_number': 'FR7630006000011234567890189'}
        )

    def _periode(self):
        return self.env['souscription.periode'].create(
            {
                'souscription_id': self.contrat.id,
                'date_debut': date(2024, 1, 1),
                'date_fin': date(2024, 2, 1),
                'qualite': 'réelle',
                'energie_base_kwh': 100.0,
            }
        )

    def _mandats(self, partenaires):
        """Outillage Enterprise présent, avec un mandat actif pour `partenaires`."""
        service = type(self.env['souscription.sepa.mandat'])
        return patch.object(service, 'partenaires_mandates', return_value=partenaires)

    def _verifier(self, *codes):
        """Le calcul et la recherche disent la même chose, constat par constat."""
        self.env.invalidate_all()
        constats = {
            'mail': 'sans adresse mail',
            'mode': 'Mode de paiement manquant',
            'iban': 'sans IBAN',
            'mandat': 'sans mandat actif',
        }
        for code, libelle in constats.items():
            trouve = self.contrat in self.Souscription.search([('a_regler', '=', code)])
            self.assertEqual((code, trouve), (code, code in codes))
            self.assertEqual((code, libelle in (self.contrat.a_regler or '')), (code, code in codes))
        self.assertEqual(self.contrat in self.Souscription.search([('a_regler', '!=', False)]), bool(codes))
        self.assertEqual(self.contrat in self.Souscription.search([('a_regler', '=', False)]), not codes)

    def test_rien_a_regler(self):
        self._verifier()

    def test_mail_corrige_sur_le_contact(self):
        self.partner_test.email = False
        self._verifier('mail')
        self.partner_test.email = 'test@example.com'
        self._verifier()

    def test_contact_archive(self):
        self.partner_test.write({'email': False, 'active': False})
        self._verifier('mail')

    def test_mode_de_paiement_manquant(self):
        self.contrat.mode_paiement = False
        self._verifier('mode')

    def test_contrat_sans_contact(self):
        self.contrat.write({'partner_id': False, 'mode_paiement': 'prelevement'})
        self._verifier('mail', 'iban')
        with self._mandats(self.partner_test):
            self._verifier('mail', 'iban', 'mandat')

    def test_prelevement_sans_iban(self):
        self.contrat.mode_paiement = 'prelevement'
        self._verifier('iban')  # en Community, pas de mandat : personne ne peut en créer
        banque = self._iban(self.partner_test)
        self._verifier()
        banque.active = False
        self._verifier('iban')

    def test_prelevement_sans_mandat_actif(self):
        self.contrat.mode_paiement = 'prelevement'
        self._iban(self.partner_test)
        with self._mandats(self.partner_test):
            self._verifier()
        with self._mandats(self.env['res.partner']):  # révoqué
            self._verifier('mandat')
            self.contrat.mode_paiement = 'cheque'
            self._verifier()

    def test_compte_et_mandat_portes_par_la_societe(self):
        contact = self.env['res.partner'].create(
            {'name': 'Compta', 'email': 'compta@example.com', 'parent_id': self.partner_company.id}
        )
        self.contrat.write({'partner_id': contact.id, 'mode_paiement': 'prelevement'})
        self._iban(self.partner_company)
        with self._mandats(self.partner_company):
            self._verifier()

    def test_seulement_les_contrats_qu_on_facture_encore(self):
        self.contrat.write({'mode_paiement': False, 'ref_situation_contractuelle': False})
        self.assertEqual(self.contrat.etat, 'en_instance')
        self._verifier()
        self.contrat.write({'ref_situation_contractuelle': 'RSC-REGLER', 'date_fin': date(2024, 1, 20)})
        self.assertEqual(self.contrat.etat, 'en_attente_cloture')
        self._verifier('mode')
        self._periode()._facturer()
        self.assertEqual(self.contrat.etat, 'resiliee')
        self._verifier()

    def test_visible_sans_droit_comptable_et_sans_bloquer(self):
        self.contrat.mode_paiement = 'prelevement'
        self.partner_test.email = False
        periode = self._periode()
        facturiste = new_test_user(self.env, 'facturiste', groups='souscriptions_odoo.group_souscriptions_user')
        with self._mandats(self.env['res.partner']):
            contrats = self.Souscription.with_user(facturiste).search([('a_regler', '!=', False)])
            self.assertIn(self.contrat, contrats)
            self.assertIn('sans IBAN', self.contrat.with_user(facturiste).a_regler)
            self.assertIn('sans IBAN', periode.with_user(facturiste).contrat_a_regler)
        self.assertFalse(periode.a_la_main)
        self.assertTrue(periode._facturer())
