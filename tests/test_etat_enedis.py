"""L'état Enedis des contrats se recopie (#416, electricore #783, ADR-0059) :
Enedis est la vérité terrain, rien n'est comparé. Une valeur qu'Enedis ne donne
pas reste saisie à la main ; une valeur qu'il donne ne se saisit plus."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from odoo.tests.common import tagged
from odoo.tools import mute_logger

from .common import SouscriptionsTestCase, patcher_client_fabrique

RSC = 'RSC-ETAT-ENEDIS'


def _etat(**contrat):
    vals = dict(
        ref_situation_contractuelle=RSC,
        connue=True,
        pdl='PDL_TEST_STANDARD',
        puissance_souscrite_kva=None,
        date_changement_puissance=None,
        formule_tarifaire_fournisseur=None,
        date_changement_formule_fournisseur=None,
        date_entree=None,
        segment_clientele=None,
        type_compteur=None,
        num_compteur=None,
    )
    client = MagicMock()
    client.etat_enedis.return_value = SimpleNamespace(
        contrats=[SimpleNamespace(**{**vals, **contrat})], points_sans_contrat=[], mois=None
    )
    return client


@tagged('souscriptions', 'souscriptions_etat_enedis', 'post_install', '-at_install')
class TestEtatEnedis(SouscriptionsTestCase):
    def setUp(self):
        super().setUp()
        self.contrat = self.souscription_base
        self.contrat.with_context(rsc_automatisme=True).ref_situation_contractuelle = RSC

    def _recopier(self, client):
        with patcher_client_fabrique(client):
            self.env['souscription.souscription']._recopier_etat_enedis()

    def test_ce_qu_enedis_sait_se_recopie_avec_une_trace(self):
        self._recopier(
            _etat(
                puissance_souscrite_kva=9.0,
                formule_tarifaire_fournisseur='hp_hc',
                date_entree=date(2023, 6, 1),
                num_compteur='CPT-ENEDIS',
            )
        )
        c = self.contrat
        self.assertEqual(
            (c.puissance_souscrite, c.type_tarif, c.date_debut, c.ref_compteur),
            ('9', 'hphc', date(2023, 6, 1), 'CPT-ENEDIS'),
        )
        self.assertTrue(c.enedis_puissance and c.enedis_formule and c.enedis_date_entree and c.enedis_compteur)
        self.assertTrue(any('Enedis' in str(m.body) and '9' in str(m.body) for m in c.message_ids))

    def test_ce_qu_enedis_ne_donne_pas_reste_saisi_a_la_main(self):
        self._recopier(_etat(puissance_souscrite_kva=6.0))
        self.assertEqual(self.contrat.type_tarif, 'base')
        self.assertFalse(self.contrat.enedis_formule, 'la formule reste saisissable')

    def test_une_rsc_inconnue_ne_change_rien(self):
        self._recopier(_etat(connue=False, puissance_souscrite_kva=9.0))
        self.assertEqual(self.contrat.puissance_souscrite, '6')

    def test_rejouer_sans_changement_n_ecrit_rien(self):
        self._recopier(_etat(puissance_souscrite_kva=9.0))
        avant = len(self.contrat.message_ids)
        self._recopier(_etat(puissance_souscrite_kva=9.0))
        self.assertEqual(len(self.contrat.message_ids), avant)

    def test_au_dela_de_36_kva_la_puissance_reste_hors_grille(self):
        self._recopier(_etat(puissance_souscrite_kva=60.0))
        self.assertEqual(self.contrat.puissance_souscrite, '6')
        self.assertFalse(self.contrat.enedis_puissance)

    def test_les_periodes_deja_creees_ne_suivent_pas_une_formule_recopiee(self):
        """Enedis dit la formule d'aujourd'hui, pas celle du mois : la Période garde
        la sienne, et ne part pas dans la pile pour autant."""
        periode = self.create_test_periode(self.contrat, energie_base_kwh=280.0)
        self._recopier(_etat(formule_tarifaire_fournisseur='hp_hc'))
        self.assertEqual(self.contrat.type_tarif, 'hphc')
        self.assertEqual(periode.type_tarif_periode, 'base')
        self.assertNotIn('reglages', periode.raisons or '')

    def test_une_valeur_qu_enedis_ne_donne_plus_redevient_saisissable(self):
        self._recopier(_etat(formule_tarifaire_fournisseur='hp_hc'))
        self._recopier(_etat())
        self.assertFalse(self.contrat.enedis_formule)

    def test_un_contrat_hors_grille_garde_sa_puissance(self):
        self.contrat.write(
            {'puissance_hors_grille': '60 kVA', 'puissance_souscrite': False, 'motif_facturation_manuelle': 'C4'}
        )
        self._recopier(_etat(puissance_souscrite_kva=9.0))
        self.assertFalse(self.contrat.enedis_puissance)

    def test_une_erreur_sur_un_contrat_n_arrete_pas_les_autres(self):
        autre = self.souscription_hphc
        autre.with_context(rsc_automatisme=True).ref_situation_contractuelle = 'RSC-ETAT-AUTRE'
        client = _etat(num_compteur='CPT-1')
        client.etat_enedis.return_value.contrats.append(
            SimpleNamespace(
                **{**vars(client.etat_enedis.return_value.contrats[0]), 'ref_situation_contractuelle': 'RSC-ETAT-AUTRE'}
            )
        )
        original = type(self.contrat)._recopier_depuis

        def planter(contrat, ligne):
            if contrat == self.contrat:
                raise ValueError('bogue')
            return original(contrat, ligne)

        with (
            patch.object(type(self.contrat), '_recopier_depuis', planter),
            mute_logger('odoo.addons.souscriptions_odoo.models.core.souscription_etat_enedis'),
        ):
            self._recopier(client)
        self.assertEqual(autre.ref_compteur, 'CPT-1')
