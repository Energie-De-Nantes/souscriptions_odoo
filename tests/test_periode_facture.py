"""
Tests du lien Période ↔ Facture (issue #23 / ADR 0004).

`account.move.periode_id` est l'unique source de vérité du lien : la période
expose sa facture via `facture_id`, champ calculé/stocké dérivé de ce lien.
"""

from datetime import date

from odoo.tests.common import tagged

from .common import SouscriptionsTestCase, build_grille_lignes


@tagged('souscriptions', 'souscriptions_periode_facture', 'post_install', '-at_install')
class TestPeriodeFactureLien(SouscriptionsTestCase):
    def test_facture_id_derive_du_periode_id(self):
        """facture_id reflète le account.move qui pointe la période via periode_id."""
        periode = self.create_test_periode(self.souscription_base)
        self.assertFalse(periode.facture_id, 'Aucune facture liée au départ')

        facture = self.env['account.move'].create(
            {
                'move_type': 'out_invoice',
                'partner_id': self.partner_test.id,
                'invoice_date': date(2024, 2, 5),
                'periode_id': periode.id,
            }
        )

        self.assertEqual(periode.facture_id, facture)

    def test_facture_ids_souscription_agrege_les_periodes(self):
        """souscription.facture_ids agrège automatiquement les factures des périodes."""
        periode = self.create_test_periode(self.souscription_base)
        facture = periode._facturer()
        self.assertIn(facture, self.souscription_base.facture_ids)

    def test_facturer_ne_double_pas(self):
        """Facturer est idempotent : une seule facture par période (anti-doublon)."""
        self.create_test_periode(self.souscription_base, date_debut=date(2024, 1, 1), date_fin=date(2024, 1, 31))

        self.facturer(self.souscription_base)
        self.assertEqual(len(self.souscription_base.facture_ids), 1)

        # Second appel : aucune facture supplémentaire ne doit être créée.
        self.facturer(self.souscription_base)
        self.assertEqual(len(self.souscription_base.facture_ids), 1)


@tagged('souscriptions', 'souscriptions_periode_facture', 'souscriptions_cheque_energie', 'post_install', '-at_install')
class TestPeriodeFactureChequeEnergie(SouscriptionsTestCase):
    """#172, test d'INTÉGRATION du câblage réel : facturer impute le chèque.
    La règle elle-même (FIFO, plafond, report du reliquat) est testée contre
    `imputer()` dans `test_cheque_energie.py` (#255)."""

    def _new_cheque(self, **kwargs):
        vals = {
            'numero': 'CHQ-172-A',
            'partner_id': self.partner_test.id,
            'montant': 10.0,
            'date_reception': date(2024, 1, 5),
            'date_expiration': date(2025, 3, 31),
        }
        vals.update(kwargs)
        return self.env['souscription.cheque_energie'].create(vals)

    def test_facturer_impute_le_cheque(self):
        cheque = self._new_cheque(montant=10.0)
        cheque.action_valider()

        facture = self.create_test_periode(self.souscription_base)._facturer()

        self.assertEqual(facture.state, 'posted')
        self.assertAlmostEqual(facture.amount_residual, facture.amount_total - 10.0, places=2)
        self.assertAlmostEqual(cheque.solde, 0.0, places=2)


@tagged('souscriptions', 'souscriptions_periode_facture', 'souscriptions_grille_prix', 'post_install', '-at_install')
class TestPeriodeFactureSelectionGrilleSurDateDebut(SouscriptionsTestCase):
    """Sélection de la grille sur `periode.date_debut`, en lockstep sur les
    trois chemins Période (#309, ADR 0029/0032). La Période est demi-ouverte
    (`date_fin` = 1er du mois suivant) : sélectionner sur `date_fin` prixait
    un mois à la grille du mois suivant dès qu'un changement de grille
    tombait entre les deux — ce défaut n'avait jamais mordu faute d'un mois
    enjambant un changement de grille dans les fixtures existantes."""

    def test_facture_de_juin_utilise_la_grille_de_juin_pas_celle_de_juillet(self):
        """Non-régression du défaut #309 : une Période de juin, avec une
        grille B commençant le 1er juillet (même régime), se facture à la
        grille de JUIN — pas à celle que sa `date_fin` (2024-07-01) désigne."""
        grille_juillet = self.env['grille.prix'].create({'name': 'Grille Juillet 2024', 'date_debut': date(2024, 7, 1)})
        build_grille_lignes(self.env, grille_juillet, prix_base=0.99, prix_hp=0.99, prix_hc=0.99)

        periode = self.create_test_periode(
            self.souscription_base, date_debut=date(2024, 6, 1), date_fin=date(2024, 7, 1), provision_base_kwh=100.0
        )
        facture = periode._facturer()

        ligne = facture.invoice_line_ids.filtered(lambda l: l.name == 'Énergie Base')
        self.assertAlmostEqual(
            ligne.price_unit, 0.15, places=6, msg='grille de juin (common.py), jamais celle de juillet (0.99)'
        )
