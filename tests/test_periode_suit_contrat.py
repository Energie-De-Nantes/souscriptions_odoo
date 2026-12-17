"""Corriger le contrat suffit (#416) : la Période suit son contrat jusqu'à la
facture, sans écraser une saisie ni changer un mois en retard en silence."""

from dateutil.relativedelta import relativedelta
from odoo import fields
from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .common import SouscriptionsTestCase


@tagged('souscriptions', 'souscriptions_pile', 'post_install', '-at_install')
class TestPeriodeSuitContrat(SouscriptionsTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # « En cours » : le dernier mois révolu, celui qu'on facture normalement.
        cls.en_cours = fields.Date.context_today(cls.env.user).replace(day=1) - relativedelta(months=1)
        cls.lisse = cls.souscription_hphc

    def _periode(self, souscription, retard=0, **vals):
        debut = self.en_cours - relativedelta(months=retard)
        return self.env['souscription.periode'].create(
            {
                'souscription_id': souscription.id,
                'date_debut': debut,
                'date_fin': debut + relativedelta(months=1),
                'qualite': 'réelle',
                **vals,
            }
        )

    def _signer(self, periode):
        periode.verification_note = 'Vérifié'
        periode.action_verifier()

    # --- Le mois en cours suit ---

    def test_tous_les_reglages_suivent(self):
        periode = self._periode(self.souscription_base, energie_base_kwh=280.0)
        self.souscription_base.write(
            {
                'type_tarif': 'hphc',
                'puissance_souscrite': '9',
                'lisse': True,
                'provision_hp_kwh': 110.0,
                'provision_hc_kwh': 60.0,
                'tarif_solidaire': True,
                'regime_prix': 'moulin',
                'coeff_pro': 5.1,
                'pdl': '14000000000999',
                'config_cadrans': 'hp_hc',
                'ref_situation_contractuelle': 'RSC-CORRIGEE',
            }
        )
        reglages = self.souscription_base._reglages_periode()
        self.assertEqual({champ: periode[champ] for champ in reglages}, reglages)
        self.assertEqual((periode.provision_hp_kwh, periode.provision_hc_kwh), (110.0, 60.0))
        self.assertFalse(periode.a_la_main, 'rien à signer sur le mois en cours')
        self.assertIn('type tarif', periode.alertes)
        # Défaire la correction la défait aussi sur la Période.
        self.souscription_base.type_tarif = 'base'
        self.assertEqual(periode.type_tarif_periode, 'base')

    def test_le_changement_de_calendrier_garde_les_energies(self):
        periode = self._periode(self.souscription_base, energie_base_kwh=280.0)
        self.souscription_base.config_cadrans = '4_cadrans'
        self.env.flush_all()
        self.assertEqual(periode.config_cadrans, '4_cadrans')
        self.assertEqual(periode.energie_base_kwh, 280.0)

    def test_provision_du_contrat_sort_de_la_pile(self):
        """Y compris un mois en retard : sans provision, il n'avait rien à garder."""
        self.lisse.write({'provision_hp_kwh': 0.0, 'provision_hc_kwh': 0.0})
        periodes = self._periode(self.lisse) | self._periode(self.lisse, retard=3)
        self.assertEqual(periodes.mapped('raison'), ['provision', 'provision'])
        self.lisse.write({'provision_hp_kwh': 150.0, 'provision_hc_kwh': 100.0})
        self.assertEqual(periodes.mapped('provision_hp_kwh'), [150.0, 150.0])
        self.assertFalse(any(periodes.mapped('a_la_main')))

    # --- Recopié ou saisi ---

    def test_une_saisie_n_est_pas_ecrasee(self):
        periode = self._periode(
            self.lisse, provision_hp_kwh=155.0, jours=20, puissance_moyenne_kva=7.5, energie_hp_kwh=90.0
        )
        self.lisse.write({'provision_hp_kwh': 250.0, 'provision_hc_kwh': 130.0, 'puissance_souscrite': '12'})
        self.assertEqual(periode.provision_hp_kwh, 155.0, 'saisie')
        self.assertEqual(periode.provision_hc_kwh, 130.0, 'recopiée')
        self.assertEqual((periode.jours, periode.puissance_moyenne_kva, periode.energie_hp_kwh), (20, 7.5, 90.0))

    def test_provision_et_saisie_dans_le_meme_enregistrement(self):
        """L'écran du contrat enregistre les deux d'un coup."""
        periode = self._periode(self.lisse)
        self.lisse.write({'provision_hp_kwh': 250.0, 'periode_ids': [(1, periode.id, {'provision_hp_kwh': 155.0})]})
        self.assertEqual(periode.provision_hp_kwh, 155.0)

    def test_une_provision_base_ne_couvre_pas_un_tarif_hphc(self):
        self.souscription_base.lisse = True
        periode = self._periode(self.souscription_base, provision_base_kwh=250.0)
        self.assertFalse(periode.a_la_main)
        self.souscription_base.write({'type_tarif': 'hphc', 'provision_mensuelle_kwh': 0.0})
        self.assertEqual(periode.raison, 'provision', 'sinon la facture partirait à 0 kWh')
        self.souscription_base.provision_mensuelle_kwh = 300.0
        self.assertEqual((periode.provision_hp_kwh, periode.provision_hc_kwh), (210.0, 90.0))
        self.assertFalse(periode.a_la_main)

    def test_hors_grille(self):
        periode = self._periode(self.souscription_base, energie_base_kwh=280.0)
        self.souscription_base.write(
            {
                'puissance_souscrite': False,
                'puissance_hors_grille': '42 / 48 kVA',
                'motif_facturation_manuelle': 'C4',
            }
        )
        self.assertTrue(periode.lignes_a_la_main)
        produit = self.env.ref('souscriptions_odoo.souscriptions_product_energie_base')
        periode.ligne_ids = [(0, 0, {'product_id': produit.id, 'name': 'Forfait', 'prix_unitaire': 12.0})]
        self._signer(periode)
        # Retour dans la grille : les lignes écrites restent, et la signature avec.
        self.souscription_base.write({'puissance_souscrite': '9', 'puissance_hors_grille': False})
        self.assertTrue(periode.lignes_a_la_main)
        self.assertEqual(len(periode.ligne_ids), 1)
        self.assertFalse(periode.a_la_main)

    # --- Signature ---

    def test_un_reglage_qui_compte_redemande_une_signature(self):
        self.souscription_base.motif_facturation_manuelle = 'Accord particulier'
        periode = self._periode(self.souscription_base, energie_base_kwh=280.0, puissance_moyenne_kva=6.0)
        self._signer(periode)
        # Sans effet ici : réécrire la même valeur, la provision d'un contrat au réel, la
        # puissance de la fiche quand Enedis donne la sienne, le calendrier, le paiement.
        self.souscription_base.write({'type_tarif': 'base', 'mode_paiement': 'cheque'})
        self.souscription_base.provision_mensuelle_kwh = 999.0
        self.souscription_base.puissance_souscrite = '9'
        self.souscription_base.config_cadrans = 'hp_hc'
        self.assertFalse(periode.a_la_main)
        self.assertEqual(periode.puissance_souscrite_periode, 9.0)
        self.souscription_base.tarif_solidaire = True
        self.assertTrue(periode.a_la_main)

    def test_provision_saisie_et_signee_reste_signee(self):
        self.lisse.motif_facturation_manuelle = 'Accord particulier'
        periode = self._periode(self.lisse, provision_hp_kwh=155.0)
        self._signer(periode)
        self.lisse.provision_hp_kwh = 250.0
        self.assertFalse(periode.a_la_main)
        self.lisse.provision_hc_kwh = 130.0
        self.assertTrue(periode.a_la_main)

    # --- Facturée : plus rien ne bouge ---

    def test_une_periode_facturee_ne_bouge_jamais(self):
        facturee = self._periode(self.souscription_base, energie_base_kwh=280.0)
        facturee._facturer()
        legacy = self._periode(self.souscription_base, retard=2, facture_legacy_ref='PROD-1')
        avant = (facturee | legacy).read()
        self.souscription_base.write({'type_tarif': 'hphc', 'tarif_solidaire': True, 'pdl': '14000000000999'})
        self.assertEqual((facturee | legacy).read(), avant)

    # --- Mois en retard : personne ne devine à partir de quand ---

    def test_mois_en_retard_garde_ses_reglages_et_attend(self):
        fevrier = self._periode(self.souscription_base, retard=1, energie_base_kwh=280.0)
        mars = self._periode(self.souscription_base, energie_base_kwh=250.0)
        self.souscription_base.tarif_solidaire = True
        self.assertTrue(mars.tarif_solidaire_periode)
        self.assertFalse(fevrier.tarif_solidaire_periode)
        self.assertEqual(fevrier.raison, 'reglages')
        self.assertIn('tarif solidaire', fevrier.consigne)
        with self.assertRaises(UserError):
            fevrier._facturer()
        # Changement de contrat : on signe, le mois garde ses réglages.
        self._signer(fevrier)
        self.assertFalse(fevrier.a_la_main)
        # Un second changement repose la question.
        self.souscription_base.coeff_pro = 5.0
        self.assertTrue(fevrier.a_la_main)
        self._signer(fevrier)
        fevrier._facturer()
        self.assertFalse(fevrier.tarif_solidaire_periode)

    def test_mois_en_retard_erreur_corrigee_d_un_clic(self):
        self.lisse.motif_facturation_manuelle = 'Accord particulier'
        periode = self._periode(self.lisse, retard=1, provision_hp_kwh=155.0)
        self.lisse.coeff_pro = 5.1
        self._signer(periode)
        periode.action_reprendre_contrat()
        self.assertEqual(periode.coeff_pro_periode, 5.1)
        self.assertEqual(periode.provision_hp_kwh, 155.0, 'toujours valable, donc gardée')
        self.assertEqual(periode.raisons, 'manuel')
        self.assertTrue(periode.a_la_main, 'ce qui a été signé a changé')
        self.lisse.write({'type_tarif': 'base', 'provision_mensuelle_kwh': 300.0})
        periode.action_reprendre_contrat()
        self.assertEqual((periode.provision_base_kwh, periode.provision_hp_kwh), (300.0, 0.0))

    def test_mois_en_retard_sans_effet_ne_demande_rien(self):
        au_reel = self._periode(self.souscription_base, retard=1, energie_base_kwh=280.0, puissance_moyenne_kva=6.0)
        lisse = self._periode(self.lisse, retard=1)
        self.souscription_base.write({'puissance_souscrite': '9', 'pdl': '14000000000999'})
        self.lisse.provision_hp_kwh = 250.0
        self.assertFalse(any((au_reel | lisse).mapped('a_la_main')))
        self.assertEqual(au_reel.pdl, '14000000000999', 'un PDL ne change pas en cours de contrat : il était faux')
        self.assertEqual(lisse.provision_hp_kwh, 200.0, 'une provision revue ne vaut pas pour un mois passé')

    def test_mois_en_retard_aux_lignes_ecrites_a_la_main(self):
        periode = self._periode(self.souscription_base, retard=1, lignes_a_la_main=True)
        produit = self.env.ref('souscriptions_odoo.souscriptions_product_energie_base')
        periode.ligne_ids = [(0, 0, {'product_id': produit.id, 'name': 'Forfait', 'prix_unitaire': 12.0})]
        self._signer(periode)
        self.souscription_base.write({'type_tarif': 'hphc', 'tarif_solidaire': True})
        self.assertFalse(periode.a_la_main, 'ses lignes font la facture')

    def test_periode_de_cloture_au_reel_quel_que_soit_le_lissage(self):
        periode = self._periode(self.lisse, retard=1, energie_hp_kwh=90.0, energie_hc_kwh=40.0)
        self.lisse.date_fin = periode.date_debut + relativedelta(days=10)
        self.lisse.write({'lisse': False, 'provision_hp_kwh': 10.0})
        self.assertFalse(periode.a_la_main)
        self.lisse.type_tarif = 'base'
        self.assertEqual(periode.raison, 'reglages')
