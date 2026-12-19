"""Les signalements d'electricore sur une méta-période (#416, electricore ADR-0060).

Un signalement est un fait, sans gravité : Odoo décide. `borne_manquante` retient
la Période dans la pile (son énergie est incalculable) ; un code inconnu devient
une alerte. Le tableau est hors empreinte : il se remplace à chaque tirage."""

from datetime import date
from types import SimpleNamespace

from odoo.tests.common import tagged

from .common import SouscriptionsTestCase, client_flux_factice, patcher_client_fabrique, periode_meta

RSC = 'RSC-SIGNAL'


def _signalement(code, **mesures):
    sujet = SimpleNamespace(type='contrat_mois', ref_situation_contractuelle=RSC, mois=date(2024, 3, 1), pdl=None)
    return SimpleNamespace(code=code, sujet=sujet, mesures=mesures)


@tagged('souscriptions', 'souscriptions_signalements', 'post_install', '-at_install')
class TestSignalements(SouscriptionsTestCase):
    def setUp(self):
        super().setUp()
        self.souscription_base.with_context(rsc_automatisme=True).ref_situation_contractuelle = RSC

    def _tirer(self, **meta):
        vals = dict(
            ref_situation_contractuelle=RSC,
            mois_annee='2024-03',
            debut='2024-03-01',
            fin='2024-04-01',
            qualite='incalculable',
            energie_base_kwh=None,
        )
        client = client_flux_factice('meta_periodes', [periode_meta(**{**vals, **meta})])
        with patcher_client_fabrique(client):
            self.env['souscription.pull.meta.periodes.service'].pull(self.souscription_base, date(2024, 3, 1))
        return self.env['souscription.periode'].search(
            [('souscription_id', '=', self.souscription_base.id), ('mois', '=', date(2024, 3, 1))]
        )

    def test_une_borne_manquante_retient_la_periode_avec_sa_date(self):
        periode = self._tirer(
            signalements=[
                _signalement('borne_manquante', dates_bornes=['2024-04-01'], dernier_releve_contrat='2024-02-01')
            ]
        )
        self.assertIn('borne', periode.raisons)
        self.assertIn('01/04/2024', periode.consigne)
        self.assertIn('dernier relevé reçu le 01/02/2024', periode.consigne)

    def test_le_tableau_se_remplace_meme_a_empreinte_inchangee(self):
        periode = self._tirer(
            signalements=[
                _signalement('borne_manquante', dates_bornes=['2024-04-01'], dernier_releve_contrat='2024-02-01')
            ]
        )
        self._tirer(signalements=[])
        self.assertNotIn('borne', periode.raisons)

    def test_un_code_inconnu_devient_une_alerte(self):
        periode = self._tirer(qualite='réelle', energie_base_kwh=280.0, signalements=[_signalement('code_futur')])
        self.assertFalse(periode.a_la_main)
        self.assertIn('code_futur', periode.alertes)

    def test_un_lisse_ne_s_arrete_pas_pour_une_borne(self):
        """Il se facture sur sa provision : sa conso du mois n'y change rien."""
        self.souscription_base.write({'lisse': True, 'provision_mensuelle_kwh': 300.0})
        periode = self._tirer(
            signalements=[
                _signalement('borne_manquante', dates_bornes=['2024-04-01'], dernier_releve_contrat='2024-02-01')
            ]
        )
        self.assertNotIn('borne', periode.raisons)

    def test_une_periode_emise_garde_ses_signalements(self):
        periode = self._tirer(qualite='réelle', energie_base_kwh=280.0, signalements=[_signalement('code_futur')])
        periode.facture_legacy_ref = 'FAC/EMISE'
        self._tirer(qualite='réelle', energie_base_kwh=290.0, source_hash='autre', signalements=[])
        self.assertEqual(periode.signalements[0]['code'], 'code_futur')

    def test_des_mesures_mal_formees_ne_cassent_pas_la_consigne(self):
        periode = self._tirer(signalements=[_signalement('borne_manquante', dates_bornes=[None, 'pas-une-date'])])
        self.assertIn('pas-une-date', periode.consigne)
