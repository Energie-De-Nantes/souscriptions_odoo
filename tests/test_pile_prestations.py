"""Prestations Enedis à vérifier (#409) : au-dessus d'un seuil réglable, une
prestation refacturée retient la Période dans la pile ; en dessous, elle part
seule. Les indemnités (de l'argent rendu, barème réglementé) et les gestes
commerciaux (saisis à la main) ne s'arrêtent jamais."""

from datetime import date

from odoo.tests.common import tagged

from .common import SouscriptionsTestCase


@tagged('souscriptions', 'souscriptions_pile', 'post_install', '-at_install')
class TestPilePrestations(SouscriptionsTestCase):
    def setUp(self):
        super().setUp()
        self.periode = self.create_test_periode(
            self.souscription_base, date_debut=date(2024, 3, 1), date_fin=date(2024, 4, 1), energie_base_kwh=280.0
        )

    def _presta(self, prix, nature='prestation', reference='F15-SEUIL', quantite=1.0):
        return self.env['souscription.refacturation'].create(
            {
                'souscription_id': self.souscription_base.id,
                'reference': reference,
                'libelle': 'Déplacement technicien',
                'prix': prix,
                'quantite': quantite,
                'nature': nature,
            }
        )

    def test_une_prestation_au_dessus_du_seuil_retient_la_periode(self):
        self._presta(45.0)
        self.assertTrue(self.periode.a_la_main)
        self.assertIn('prestation', self.periode.raisons)
        self.assertIn('Déplacement technicien', self.periode.consigne)

    def test_une_petite_prestation_part_seule(self):
        self._presta(1.45)
        self.assertFalse(self.periode.a_la_main)

    def test_le_seuil_porte_sur_le_montant_de_la_ligne(self):
        self._presta(1.45, quantite=3.0)
        self.assertTrue(self.periode.a_la_main)

    def test_indemnites_et_gestes_ne_s_arretent_jamais(self):
        self._presta(-12.0, nature='indemnite', reference='F15-IND')
        self._presta(-50.0, nature='geste', reference='F15-GESTE')
        self.assertFalse(self.periode.a_la_main)

    def test_une_prestation_en_attente_ne_retient_pas(self):
        presta = self._presta(45.0)
        presta.en_attente = True
        self.assertFalse(self.periode.a_la_main)

    def test_signer_verifie_la_prestation_pas_les_suivantes(self):
        presta = self._presta(45.0)
        self.periode.verification_note = 'Déplacement confirmé par Enedis'
        self.periode.action_verifier()
        self.assertTrue(presta.verifiee)
        self.assertFalse(self.periode.a_la_main)

        self._presta(60.0, reference='F15-SUIVANTE')
        self.assertTrue(self.periode.a_la_main, 'une nouvelle prestation revient dans la pile')

    def test_le_seuil_se_regle(self):
        self.env.company.seuil_prestations = 50.0
        self._presta(45.0)
        self.assertFalse(self.periode.a_la_main)

    def test_les_prestations_ne_comptent_qu_une_fois_dans_le_montant_prevu(self):
        """Elles partent avec la première facture du contrat, pas avec chaque mois en retard."""
        avril = self.create_test_periode(
            self.souscription_base, date_debut=date(2024, 4, 1), date_fin=date(2024, 5, 1), energie_base_kwh=280.0
        )
        mars_avant, avril_avant = self.periode.montant_prevu, avril.montant_prevu
        self._presta(2.0)
        (self.periode | avril).invalidate_recordset(['montant_prevu'])
        self.assertAlmostEqual(self.periode.montant_prevu, mars_avant + 2.0)
        self.assertAlmostEqual(avril.montant_prevu, avril_avant)
