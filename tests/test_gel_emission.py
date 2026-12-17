"""Le gel à l'émission (ADR 0032 amendé par #407) : l'ordre des effets quand une
Période est facturée, et ce qu'une facture d'énergie émise n'autorise plus."""

from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .common import SouscriptionsTestCase


@tagged('souscriptions', 'souscriptions_gel_emission', 'post_install', '-at_install')
class TestGelEmission(SouscriptionsTestCase):
    def _periode_avec_releve(self):
        periode = self.create_test_periode(self.souscription_base, energie_base_kwh=280.0)
        releve = self.env['souscription.releve'].create(
            {'periode_id': periode.id, 'date': date(2024, 1, 1), 'index_base': 1000}
        )
        return periode, releve

    def test_tampon_lignes_post_puis_verrou(self):
        periode, releve = self._periode_avec_releve()
        # Tout est éditable avant ; une provision saisie sur un contrat au réel ne
        # compte pas, le tampon l'écrase.
        periode.provision_base_kwh = 42.0
        releve.index_base = 1234

        facture = periode._facturer()

        self.assertEqual(periode.provision_base_kwh, 280.0, '1. tamponnée')
        ligne = facture.invoice_line_ids.filtered(lambda l: l.name == 'Énergie Base')
        self.assertEqual(ligne.quantity, 280.0, '2. composée sur la provision tamponnée')
        self.assertEqual(facture.state, 'posted', '3. émise')
        with self.assertRaises(UserError):
            periode.provision_base_kwh = 999.0
        with self.assertRaises(UserError):
            releve.index_base = 999

    def test_une_facture_emise_ne_repasse_ni_en_brouillon_ni_en_annulee(self):
        periode, _releve = self._periode_avec_releve()
        facture = periode._facturer()
        for geste in (facture.button_draft, facture.button_cancel):
            with self.assertRaisesRegex(UserError, 'avoir'):
                geste()
        self.assertEqual(facture.state, 'posted')
        self.assertTrue(periode._est_facturee_emise())

    def test_lavoir_et_la_facture_corrigee_restent_natifs(self):
        """Le geste natif « avoir et nouvelle facture » : ni l'un ni l'autre ne
        prend la place de la facture de la Période, ni n'en rouvre le verrou, et
        tous deux gardent la remise en brouillon."""
        periode, _releve = self._periode_avec_releve()
        facture = periode._facturer()
        corrigee = facture.copy({'invoice_date': date(2025, 1, 1)})
        autres = corrigee | facture._reverse_moves([{'invoice_date': date(2025, 1, 1)}])
        autres.action_post()
        self.assertEqual(periode.facture_id, facture)

        autres.button_draft()

        self.assertEqual(set(autres.mapped('state')), {'draft'})
        self.assertTrue(periode._est_facturee_emise())
