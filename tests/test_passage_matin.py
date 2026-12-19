"""Le passage du matin (#408, PRD #403) : chaque jour, après l'ingestion
electricore, les données du mois révolu arrivent toutes seules — sorties C15,
méta-périodes, prestations F15 — et la pile se recalcule d'elle-même.

Seule la couture réseau est simulée (fabrique du client, ADR 0024 §6)."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from dateutil.relativedelta import relativedelta
from odoo.addons.souscriptions_odoo.models.core import souscription_pull_meta_periodes_service as service_module
from odoo.addons.souscriptions_odoo.models.core import souscription_refacturation as refacturation_module
from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .common import SouscriptionsTestCase, flux_electricore, patcher_client_fabrique, patcher_transport, periode_meta

RSC = 'RSC-MATIN-BASE'


def _client(metas=(), *, meta_leve=None, sorties_leve=None):
    client = MagicMock()
    client.sorties.return_value = []
    if sorties_leve:
        client.sorties.side_effect = sorties_leve
    if meta_leve:
        client.meta_periodes.side_effect = meta_leve
    else:
        client.meta_periodes.side_effect = lambda *a, **kw: flux_electricore(list(metas))
    return client


@tagged('souscriptions', 'souscriptions_passage_matin', 'post_install', '-at_install')
class TestPassageMatin(SouscriptionsTestCase):
    def setUp(self):
        super().setUp()
        self.souscription_base.with_context(rsc_automatisme=True).write({'ref_situation_contractuelle': RSC})
        self.mois = date.today().replace(day=1) - relativedelta(months=1)

    def _meta(self, **kwargs):
        fin = self.mois + relativedelta(months=1)
        vals = dict(
            ref_situation_contractuelle=RSC, mois_annee=f'{self.mois:%Y-%m}', debut=str(self.mois), fin=str(fin)
        )
        return periode_meta(**{**vals, **kwargs})

    def _passer(self, client):
        with (
            patcher_client_fabrique(client),
            patcher_transport(refacturation_module.SouscriptionRefacturation, '_tirer_prestations', return_value=[]),
            self.enter_registry_test_mode(),
        ):
            self.env.ref('souscriptions_odoo.ir_cron_passage_matin').method_direct_trigger()

    def _periode(self):
        return self.env['souscription.periode'].search(
            [('souscription_id', '=', self.souscription_base.id), ('mois', '=', self.mois)]
        )

    def test_le_matin_ouvre_le_mois_revolu_et_tire_ses_donnees(self):
        self._passer(_client([self._meta(energie_base_kwh=321.0)]))

        campagne = self.env['souscription.campagne.facturation'].search([('mois', '=', self.mois)])
        self.assertEqual(len(campagne), 1)
        self.assertEqual(self._periode().energie_base_kwh, 321.0)

    def test_rejouer_sans_donnee_nouvelle_garde_une_correction(self):
        self._passer(_client([self._meta()]))
        self._periode().energie_base_kwh = 250.0  # corrigée à la main

        self._passer(_client([self._meta()]))

        self.assertEqual(self.env['souscription.campagne.facturation'].search_count([('mois', '=', self.mois)]), 1)
        self.assertEqual(self._periode().energie_base_kwh, 250.0)

    def test_un_mois_emis_n_est_plus_tire(self):
        self._passer(_client([self._meta()]))
        self._periode().facture_legacy_ref = 'FAC/EMISE'

        client = _client([self._meta(source_hash='nouveau', energie_base_kwh=999.0)])
        self._passer(client)

        self.assertEqual(self._periode().energie_base_kwh, 280.0)

    def _campagne(self):
        return self.env['souscription.campagne.facturation'].search([('mois', '=', self.mois)])

    def test_une_panne_ne_touche_pas_a_la_pile_et_se_voit(self):
        self._passer(_client())
        reussi_le = self._campagne().passage_reussi_le
        self.assertTrue(reussi_le)
        self._periode().unlink()

        self._passer(_client(meta_leve=service_module.IngestionEnCours('ingestion en cours')))

        self.assertFalse(self._periode(), 'aucune Période « sans donnée » créée pendant la panne')
        self.assertIn('ingestion electricore est en cours', self._campagne().passage_erreur)
        self.assertEqual(self._campagne().passage_reussi_le, reussi_le)

    def test_sans_les_sorties_le_mois_n_est_pas_tire(self):
        client = _client(sorties_leve=service_module.IngestionEnCours('verrou'))
        client.meta_periodes.side_effect = AssertionError('le mois ne doit pas être tiré')

        self._passer(client)

        self.assertTrue(self._campagne().passage_erreur)

    def test_un_passage_reussi_efface_l_erreur(self):
        self._passer(_client(meta_leve=service_module.IngestionEnCours('verrou')))
        self._passer(_client([self._meta()]))

        self.assertFalse(self._campagne().passage_erreur)

    def test_rafraichir_maintenant_lance_le_passage(self):
        cron = self.env.ref('souscriptions_odoo.ir_cron_passage_matin')
        campagne = self.env['souscription.campagne.facturation'].create({'mois': self.mois})

        campagne.action_rafraichir()

        self.assertTrue(self.env['ir.cron.trigger'].search_count([('cron_id', '=', cron.id)]))

    def _passer_deux_contrats(self):
        self.souscription_hphc.with_context(rsc_automatisme=True).write(
            {'ref_situation_contractuelle': 'RSC-MATIN-HPHC'}
        )
        self._passer(
            _client(
                [
                    self._meta(qualite='incalculable', energie_base_kwh=None),
                    self._meta(ref_situation_contractuelle='RSC-MATIN-HPHC', energie_hp_kwh=100.0, energie_hc_kwh=50.0),
                ]
            )
        )
        return self._campagne()

    def test_trop_d_incalculables_le_mois_attend_ses_donnees(self):
        campagne = self._passer_deux_contrats()  # 1 communicant sur 2 incalculable

        self.assertTrue(campagne.donnees_attendues)
        self.assertEqual(campagne.nb_a_la_main, 0, 'la pile ne se remplit pas')
        with self.assertRaises(UserError):
            campagne.action_facturer()

    def test_sous_le_seuil_l_incalculable_va_dans_la_pile(self):
        self.env.company.seuil_incalculables = 60
        campagne = self._passer_deux_contrats()

        self.assertFalse(campagne.donnees_attendues)
        self.assertEqual(campagne.nb_a_la_main, 1)

    def test_la_vraie_donnee_remplace_l_estimation_et_garde_sa_trace(self):
        self._passer(_client([self._meta(qualite='incalculable', energie_base_kwh=None)]))
        self._periode().energie_base_kwh = 222.0  # estimation saisie

        self._passer(_client([self._meta(source_hash='reel', energie_base_kwh=310.0)]))

        self.assertEqual(self._periode().energie_base_kwh, 310.0)
        traces = self.souscription_base.message_ids.mapped('body')
        self.assertTrue(any('222' in str(corps) for corps in traces), "l'estimation remplacée reste lisible")

    def test_un_flux_vide_attend_ses_donnees(self):
        """electricore n'a encore rien ingéré : tout le parc naît sans donnée."""
        self.souscription_hphc.with_context(rsc_automatisme=True).write(
            {'ref_situation_contractuelle': 'RSC-MATIN-HPHC'}
        )
        self._passer(_client([]))

        campagne = self._campagne()
        self.assertTrue(campagne.donnees_attendues)
        self.assertEqual(campagne.nb_a_la_main, 0)

    def test_rafraichir_tire_le_mois_ouvert(self):
        ancien = self.mois - relativedelta(months=1)
        campagne = self.env['souscription.campagne.facturation'].create({'mois': ancien})
        campagne.action_rafraichir()
        fin = self.mois
        meta = periode_meta(
            ref_situation_contractuelle=RSC, mois_annee=f'{ancien:%Y-%m}', debut=str(ancien), fin=str(fin)
        )

        self._passer(_client([meta]))

        periode = self.env['souscription.periode'].search(
            [('souscription_id', '=', self.souscription_base.id), ('mois', '=', ancien)]
        )
        self.assertEqual(periode.energie_base_kwh, 280.0)
        self.assertFalse(campagne.passage_demande)

    def test_une_erreur_imprevue_se_voit_aussi(self):
        with patch.object(
            type(self.env['souscription.campagne.facturation']), '_sync_f15_donnees', side_effect=ValueError('bogue')
        ):
            self._passer(_client([self._meta()]))

        self.assertIn('bogue', self._campagne().passage_erreur)
        self.assertFalse(self._periode(), 'le passage est annulé en entier')

    def test_le_matin_recopie_l_etat_enedis_des_contrats(self):
        client = _client([self._meta()])
        client.etat_enedis.return_value = SimpleNamespace(
            contrats=[
                SimpleNamespace(
                    ref_situation_contractuelle=RSC,
                    connue=True,
                    puissance_souscrite_kva=9.0,
                    formule_tarifaire_fournisseur=None,
                    date_entree=None,
                    num_compteur=None,
                )
            ],
            points_sans_contrat=[],
            mois=None,
        )
        self._passer(client)
        self.assertEqual(self.souscription_base.puissance_souscrite, '9')
