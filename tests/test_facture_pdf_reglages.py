"""Facture PDF (#410) : payé et reste à payer, TVA par taux, textes réglables.

Le rendu passe par le vrai chemin (`account.account_invoices`), en HTML : ces
tests prouvent ce qui est écrit, pas la mise en page du PDF.
"""

import re
from datetime import date

from odoo.tests.common import tagged

from .common import SouscriptionsTestCase


def _montant(valeur):
    """Motif d'un montant rendu, indifférent au séparateur décimal de la langue."""
    return re.compile(re.escape(f'{valeur:.2f}').replace(r'\.', '[.,]'))


class _Rendu(SouscriptionsTestCase):
    def _reglages(self):
        return self.env.ref('souscriptions_odoo.souscription_mail_config_singleton')

    def _pdf_html(self, facture):
        html, _type = self.env['ir.actions.report']._render_qweb_html('account.account_invoices', facture.ids)
        return html.decode()

    def _document_html(self, xmlid, souscription):
        html, _type = self.env['ir.actions.report']._render_qweb_html(xmlid, souscription.ids)
        return html.decode()

    def _mail(self, facture, champ='body_html'):
        return facture._get_mail_template()._render_field(champ, facture.ids)[facture.id]

    def _cheque_valide(self, montant):
        cheque = self.env['souscription.cheque_energie'].create(
            {
                'numero': 'CHQ-PDF-1',
                'partner_id': self.partner_test.id,
                'montant': montant,
                'date_reception': date(2024, 1, 5),
                'date_expiration': date(2099, 3, 31),
            }
        )
        cheque.action_valider()
        return cheque

    def _facture(self, **souscription_vals):
        self.souscription_base.write(souscription_vals)
        return self.create_test_invoice(
            self.souscription_base, date_debut=date(2024, 5, 1), date_fin=date(2024, 5, 31)
        )[1]


@tagged('souscriptions', 'souscriptions_template', 'post_install', '-at_install')
class TestFacturePayeResteAPayer(_Rendu):
    def test_sans_paiement_ni_paye_ni_reste(self):
        html = self._pdf_html(self._facture(mode_paiement='prelevement'))

        self.assertNotIn('Reste à payer', html)
        self.assertNotIn('Payé le', html)
        self.assertIn('Prélèvement automatique déclenché le 10 du mois', html)

    def test_paiement_partiel_affiche_le_paye_et_le_reste(self):
        self._cheque_valide(12.34)
        facture = self._facture(mode_paiement='prelevement')
        self.assertGreater(facture.amount_residual, 0)
        self.assertAlmostEqual(facture.amount_total - facture.amount_residual, 12.34, places=2)

        html = self._pdf_html(facture)

        # Le chèque reste un paiement (ADR 0026) : jamais une ligne négative.
        self.assertFalse(facture.invoice_line_ids.filtered(lambda l: l.price_subtotal < 0))
        self.assertIn('Payé le', html)
        self.assertIn('Chèques énergie', html)
        self.assertRegex(html, _montant(12.34))
        self.assertIn('Reste à payer', html)
        self.assertRegex(html, _montant(facture.amount_residual))
        # Il reste quelque chose à prélever : l'instruction de paiement demeure.
        self.assertIn('Prélèvement automatique déclenché le 10 du mois', html)

    def test_facture_soldee_ne_demande_plus_de_paiement(self):
        self._cheque_valide(100000.0)
        facture = self._facture(mode_paiement='prelevement')
        self.assertAlmostEqual(facture.amount_residual, 0.0, places=2)

        html = self._pdf_html(facture)

        self.assertIn('Payé le', html)
        self.assertIn('Reste à payer', html)
        self.assertIn('Rien à régler', html)
        self.assertNotIn('Prélèvement automatique', html)

    def test_mail_dit_le_reste_et_ne_reclame_rien_si_solde(self):
        self._cheque_valide(12.34)
        partielle = self._facture(mode_paiement='prelevement')
        corps = self._mail(partielle)
        self.assertIn('Reste à payer', corps)
        self.assertIn('déclenché le 10 du mois en cours', corps)

    def test_mail_facture_soldee_sans_instruction_de_paiement(self):
        self._cheque_valide(100000.0)
        corps = self._mail(self._facture(mode_paiement='prelevement'))

        self.assertIn('Reste à payer', corps)
        self.assertNotIn('prélèvement automatique', corps)

    def test_mail_sans_paiement_inchange(self):
        corps = self._mail(self._facture(mode_paiement='prelevement'))

        self.assertNotIn('Reste à payer', corps)
        self.assertIn('déclenché le 10 du mois en cours', corps)


@tagged('souscriptions', 'souscriptions_template', 'post_install', '-at_install')
class TestFactureTvaParTaux(_Rendu):
    def _taxe(self, nom, taux):
        groupe = self.env['account.tax.group'].create({'name': nom})
        return self.env['account.tax'].create(
            {
                'name': nom,
                'amount': taux,
                'amount_type': 'percent',
                'type_tax_use': 'sale',
                'tax_group_id': groupe.id,
            }
        )

    def test_deux_taux_deux_lignes_de_tva(self):
        reduite = self._taxe('TVA test réduite', 5.5)
        normale = self._taxe('TVA test normale', 20.0)
        periode = self.create_test_periode(self.souscription_base)
        produit = self.env.ref('souscriptions_odoo.souscriptions_product_energie_base')
        facture = self.env['account.move'].create(
            {
                'move_type': 'out_invoice',
                'partner_id': self.partner_test.id,
                'periode_id': periode.id,
                'invoice_date': date(2024, 5, 31),
                'invoice_line_ids': [
                    (0, 0, {'product_id': produit.id, 'quantity': 1, 'price_unit': 100.0, 'tax_ids': reduite.ids}),
                    (0, 0, {'product_id': produit.id, 'quantity': 1, 'price_unit': 300.0, 'tax_ids': normale.ids}),
                ],
            }
        )
        facture.action_post()
        self.assertTrue(facture.is_facture_energie)

        html = self._pdf_html(facture)

        self.assertIn('TVA test réduite', html)
        self.assertRegex(html, _montant(5.50))
        self.assertIn('TVA test normale', html)
        self.assertRegex(html, _montant(60.00))
        self.assertRegex(html, _montant(465.50))

    def test_sans_taxe_le_total_reste_affiche(self):
        facture = self._facture()
        self.assertFalse(facture.amount_tax)

        html = self._pdf_html(facture)

        self.assertRegex(html, _montant(facture.amount_total))


@tagged('souscriptions', 'souscriptions_template', 'souscriptions_documents', 'post_install', '-at_install')
class TestTextesReglables(_Rendu):
    """Rien de propre à un fournisseur dans le code : le nom vient de la
    société, les textes des réglages. Vides, ils ne laissent aucun résidu."""

    CP = 'souscriptions_odoo.souscription_conditions_particulieres_document'
    ATTESTATION = 'souscriptions_odoo.souscription_attestation_document'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.name = 'Fournisseur Test SCIC'

    def test_reglages_vides_aucun_residu(self):
        self._reglages().write({'nom_moneko': False, 'mentions_facture': False, 'declaration_contrat': False})
        facture = self._facture(mode_paiement='monnaie_locale')

        html = self._pdf_html(facture)

        # Sans nom Moneko réglé, celui de la société.
        self.assertIn('tapez Fournisseur Test SCIC dans la barre', html)
        # Les mentions communes à tout fournisseur restent, sans bloc vide.
        self.assertIn("Pas d'escompte pour paiement anticipé", html)
        self.assertIn('energie-mediateur.fr', html)
        self.assertNotIn('fe_mentions', html)
        self.assertIn('tape Fournisseur Test SCIC dans la barre', self._mail(facture))
        self.assertNotIn('<li></li>', self._document_html(self.CP, self.souscription_base))

    def test_reglages_remplis_apparaissent(self):
        self._reglages().write(
            {
                'nom_moneko': 'FTEST',
                'mentions_facture': '<p>Grille tarifaire : <a href="https://exemple.org/tarifs">exemple.org</a></p>',
                'declaration_contrat': 'Adhésion à la coopérative de test.',
            }
        )
        facture = self._facture(mode_paiement='monnaie_locale')

        html = self._pdf_html(facture)

        self.assertIn('tapez FTEST dans la barre', html)
        self.assertIn('https://exemple.org/tarifs', html)
        self.assertIn('fe_mentions', html)
        self.assertIn('tape FTEST dans la barre', self._mail(facture))
        self.assertIn(
            '<li>Adhésion à la coopérative de test.</li>', self._document_html(self.CP, self.souscription_base)
        )

    def test_nom_de_la_societe_sur_les_documents(self):
        cp = self._document_html(self.CP, self.souscription_base)
        self.assertIn('Je choisis Fournisseur Test SCIC comme fournisseur', cp)
        self.assertNotIn('kVA kVA', cp)

        attestation = self._document_html(self.ATTESTATION, self.souscription_base)
        self.assertIn('Fournisseur Test SCIC — fournisseur', attestation)
        self.assertIn('établie par Fournisseur Test SCIC', attestation)
        self.assertNotIn('kVA kVA', attestation)

    def test_nom_de_la_societe_dans_les_mails(self):
        facture = self._facture()
        self.assertIn('Fournisseur Test SCIC', self._mail(facture, 'subject'))
        self.assertIn("L'équipe Fournisseur Test SCIC", self._mail(facture))

        bienvenue = self.env.ref('souscriptions_odoo.mail_template_bienvenue_particulier')
        ids = self.souscription_base.ids
        self.assertIn('Fournisseur Test SCIC', bienvenue._render_field('subject', ids)[ids[0]])
        self.assertIn("L'équipe Fournisseur Test SCIC", bienvenue._render_field('body_html', ids)[ids[0]])
