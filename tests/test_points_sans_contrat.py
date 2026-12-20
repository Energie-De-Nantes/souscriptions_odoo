"""Points sans contrat (#416) : chaque point en service sans contrat chez nous se
range une fois, et le classement s'en souvient. Des indices proposent, un humain
confirme par groupes entiers. Le classement vaut pour une RSC."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

from odoo.addons.souscriptions_odoo.models.core.electricore_client_fabrique import IngestionEnCours
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import tagged

from .common import SouscriptionsTestCase, patcher_client_fabrique


def _point(rsc, pdl='PDL_LIBRE', ref_demandeur=None, code_postal='44000'):
    return SimpleNamespace(
        ref_situation_contractuelle=rsc,
        pdl=pdl,
        date_entree=date(2026, 10, 5),
        evenement_entree='MES',
        ref_demandeur=ref_demandeur,
        code_postal=code_postal,
    )


@tagged('souscriptions', 'souscriptions_points_sans_contrat', 'post_install', '-at_install')
class TestPointsSansContrat(SouscriptionsTestCase):
    def setUp(self):
        super().setUp()
        self.souscription_base.with_context(rsc_automatisme=True).ref_situation_contractuelle = 'RSC-A-NOUS'
        self.env.company.write({'perimetre_partage': True, 'prefixes_ref_demandeur': 'XYZ-', 'departements': '44, 85'})
        self.Point = self.env['souscription.point.sans.contrat'].with_context(active_test=False)

    def _synchroniser(self, *points):
        client = MagicMock()
        client.etat_enedis.return_value = SimpleNamespace(contrats=[], points_sans_contrat=list(points), mois=None)
        with patcher_client_fabrique(client):
            self.env['souscription.souscription']._recopier_etat_enedis()
        return self.Point.search([])

    def test_un_nouveau_point_est_a_classer_et_n_est_range_qu_une_fois(self):
        self._synchroniser(_point('RSC-1'))
        points = self._synchroniser(_point('RSC-1'))
        self.assertEqual(len(points), 1)
        self.assertEqual(points.classement, 'a_classer')

    def test_un_point_qui_n_est_plus_sans_contrat_disparait(self):
        self._synchroniser(_point('RSC-1'))
        self._synchroniser()
        self.assertFalse(self.Point.search([]).active)

    def test_un_ancien_contrat_sur_le_pdl_propose_a_nous(self):
        self.souscription_hphc.pdl = 'PDL_ANCIEN'
        point = self._synchroniser(_point('RSC-1', pdl='PDL_ANCIEN'))
        self.assertEqual(point.proposition, 'contrat_manquant')

    def test_une_reference_demandeur_de_l_entite_propose_a_nous(self):
        point = self._synchroniser(_point('RSC-1', ref_demandeur='XYZ-2026-118'))
        self.assertEqual(point.proposition, 'contrat_manquant')

    def test_la_casse_de_la_reference_ne_compte_pas(self):
        point = self._synchroniser(_point('RSC-1', ref_demandeur=' xyz-2026-118'))
        self.assertEqual(point.proposition, 'contrat_manquant')

    def test_un_code_postal_hors_departements_propose_une_autre_entite(self):
        point = self._synchroniser(_point('RSC-1', code_postal='75011'))
        self.assertEqual(point.proposition, 'autre_entite')

    def test_des_indices_contradictoires_laissent_a_classer(self):
        point = self._synchroniser(_point('RSC-1', ref_demandeur='XYZ-1', code_postal='75011'))
        self.assertFalse(point.proposition)

    def test_on_confirme_par_groupes_entiers(self):
        points = self._synchroniser(_point('RSC-1', code_postal='75011'), _point('RSC-2', code_postal='13001'))
        points.action_accepter_proposition()
        self.assertEqual(set(points.mapped('classement')), {'autre_entite'})

    def test_a_nous_sans_contrat_demande_une_explication(self):
        point = self._synchroniser(_point('RSC-1'))
        with self.assertRaises(UserError):
            point.action_classer_sans_contrat()
        point.explication = 'Compteur de chantier, facturé ailleurs'
        point.action_classer_sans_contrat()
        self.assertEqual(point.classement, 'sans_contrat')

    def test_un_nouvel_occupant_repose_la_question(self):
        point = self._synchroniser(_point('RSC-1', code_postal='75011'))
        point.action_accepter_proposition()
        points = self._synchroniser(_point('RSC-2', code_postal='75011'))
        nouveau = points.filtered(lambda p: p.ref_situation_contractuelle == 'RSC-2')
        self.assertEqual(nouveau.classement, 'a_classer')

    def test_sur_un_perimetre_a_une_entite_tout_point_est_un_contrat_manquant(self):
        self.env.company.perimetre_partage = False
        point = self._synchroniser(_point('RSC-1', code_postal='75011'))
        self.assertEqual(point.proposition, 'contrat_manquant')

    def test_le_mois_compte_ce_qui_reste_a_ranger(self):
        point = self._synchroniser(_point('RSC-1', ref_demandeur='XYZ-1'), _point('RSC-2', code_postal='75011'))
        point.filtered(lambda p: p.ref_situation_contractuelle == 'RSC-2').action_accepter_proposition()
        campagne = self.env['souscription.campagne.facturation'].create({'mois': date(2024, 3, 1)})
        self.assertEqual(campagne.nb_points_sans_contrat, 1)

    def test_accepter_ne_touche_pas_un_classement_fait_a_la_main(self):
        points = self._synchroniser(_point('RSC-1', code_postal='75011'), _point('RSC-2', code_postal='13001'))
        a_la_main = points.filtered(lambda p: p.ref_situation_contractuelle == 'RSC-1')
        a_la_main.action_classer_contrat_manquant()
        points.action_accepter_proposition()
        self.assertEqual(a_la_main.classement, 'contrat_manquant')

    def test_sans_aucun_contrat_les_points_arrivent_quand_meme(self):
        self.souscription_base.with_context(rsc_automatisme=True).ref_situation_contractuelle = False
        self.assertEqual(len(self._synchroniser(_point('RSC-1'))), 1)

    def test_un_point_qui_revient_retrouve_son_classement(self):
        point = self._synchroniser(_point('RSC-1', code_postal='75011'))
        point.action_accepter_proposition()
        self._synchroniser()
        point = self._synchroniser(_point('RSC-1', code_postal='75011'))
        self.assertEqual((point.active, point.classement), (True, 'autre_entite'))

    def test_une_panne_ne_change_pas_la_liste(self):
        self._synchroniser(_point('RSC-1'))
        client = MagicMock()
        client.etat_enedis.side_effect = IngestionEnCours('verrou')
        with patcher_client_fabrique(client), self.assertRaises(UserError):
            self.env['souscription.souscription']._recopier_etat_enedis()
        self.assertTrue(self.Point.search([]).active)

    def test_sans_contrat_exige_une_explication_meme_hors_ecran(self):
        point = self._synchroniser(_point('RSC-1'))
        with self.assertRaises(ValidationError):
            point.classement = 'sans_contrat'

    def test_les_departements_d_outre_mer_et_de_corse_se_comparent(self):
        self.env.company.departements = '2A, 974'
        points = self._synchroniser(_point('RSC-1', code_postal='20000'), _point('RSC-2', code_postal='97400'))
        self.assertEqual(set(points.mapped('proposition')), {False})
