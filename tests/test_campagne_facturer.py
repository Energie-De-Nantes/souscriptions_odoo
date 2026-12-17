"""« Facturer » (#407) : une opération par contrat — créer, émettre, envoyer — en
tâche de fond, au nom de la personne qui a cliqué.

Deux coutures : le clic (`action_facturer`), qui pose l'intention, et le cron réel
(`ir_cron_travail_campagne`), joué dans `enter_registry_test_mode()`. Un clic ne
vaut qu'UNE exécution du job : s'il en fallait une seconde, il faudrait attendre le
lendemain."""

from datetime import date
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests.common import tagged
from odoo.tools import mute_logger
from psycopg2 import OperationalError

from .common import SouscriptionsTestCase, build_grille_lignes

LOG_ECHEC = 'odoo.addons.souscriptions_odoo.models.core.souscription'


@tagged('souscriptions', 'souscriptions_campagne', 'post_install', '-at_install')
class TestCampagneFacturer(SouscriptionsTestCase):
    MOIS = date(2024, 3, 1)

    def setUp(self):
        super().setUp()
        for souscription, rsc in ((self.souscription_base, 'RSC-FACT-BASE'), (self.souscription_hphc, 'RSC-FACT-HPHC')):
            souscription.with_context(rsc_automatisme=True).ref_situation_contractuelle = rsc
        self.campagne = self.env['souscription.campagne.facturation'].create({'mois': self.MOIS})
        self.etape = self.campagne._etape('facturer')

    def _periode(self, souscription, mois=3, **kwargs):
        return self.create_test_periode(
            souscription, date_debut=date(2024, mois, 1), date_fin=date(2024, mois + 1, 1), **kwargs
        )

    def _presta(self, **kwargs):
        vals = {'souscription_id': self.souscription_base.id, 'nature': 'geste', 'libelle': 'Geste', 'prix': -5.0}
        return self.env['souscription.refacturation'].create({**vals, **kwargs})

    def _ouvrir_les_portes(self):
        for code in ('verif_periodes', 'verif_refacturations', 'mot_du_mois'):
            self.campagne._etape(code).valide = True
        # Les deux racines en amont : rien à tirer dans ces tests.
        self.campagne.etape_ids.invalidate_recordset()

    def _travailler(self):
        with self.enter_registry_test_mode():
            self.env.ref('souscriptions_odoo.ir_cron_travail_campagne').method_direct_trigger()
        self.env.invalidate_all()

    def _facturer(self):
        self._ouvrir_les_portes()
        self.campagne.action_facturer()
        self._travailler()
        self.assertFalse(self.etape.en_cours, 'un clic se termine dans la même exécution du job')

    def _moulin(self):
        """Contrat sans grille de prix à son régime : impossible à facturer."""
        souscription = self.env['souscription.souscription'].create(
            {
                'partner_id': self.partner_test.id,
                'pdl': 'PDL_TEST_MOULIN',
                'puissance_souscrite': '6',
                'type_tarif': 'base',
                'regime_prix': 'moulin',
                'date_debut': self.MOIS,
            }
        )
        souscription.with_context(rsc_automatisme=True).ref_situation_contractuelle = 'RSC-FACT-MOULIN'
        return souscription

    def _creer_grille_moulin(self):
        grille = self.env['grille.prix'].create(
            {'name': 'Grille Moulin', 'date_debut': date(2024, 1, 1), 'regime_prix': 'moulin', 'active': True}
        )
        build_grille_lignes(self.env, grille, prix_base=0.10, prix_hp=0.12, prix_hc=0.08)

    # --- Le clic ---

    def test_les_trois_portes_gardent_le_bouton(self):
        self._periode(self.souscription_base)
        self._ouvrir_les_portes()
        self.campagne._etape('mot_du_mois').valide = False
        with self.assertRaisesRegex(UserError, 'Mot du mois'):
            self.campagne.action_facturer()
        self.assertFalse(self.etape.en_cours)

    def test_le_clic_rend_la_main_sans_rien_facturer(self):
        periode = self._periode(self.souscription_base)
        self._ouvrir_les_portes()
        self.etape.action_executer()
        self.assertTrue(self.etape.en_cours)
        self.assertEqual(self.etape.demande_par_id, self.env.user)
        self.assertFalse(periode.facture_id)

    def test_sans_droit_de_facturer_le_clic_refuse(self):
        accueil = self.env['res.users'].create(
            {
                'name': 'Accueil',
                'login': 'accueil-407',
                'group_ids': [(4, self.env.ref('souscriptions_odoo.group_souscriptions_user').id)],
            }
        )
        self._ouvrir_les_portes()
        with self.assertRaises(AccessError):
            self.campagne.with_user(accueil).action_facturer()
        self.assertFalse(self.etape.en_cours)

    # --- Le travail de fond ---

    def test_un_clic_emet_met_en_envoi_et_signe_de_la_personne_qui_a_clique(self):
        facturiste = self.env['res.users'].create(
            {
                'name': 'Facturiste',
                'login': 'facturiste-407',
                'email': 'facturiste-407@souscriptions.test',
                'group_ids': [
                    (4, self.env.ref('souscriptions_odoo.group_souscriptions_user').id),
                    (4, self.env.ref('account.group_account_invoice').id),
                ],
            }
        )
        periode = self._periode(self.souscription_base)
        presta = self._presta()
        self._ouvrir_les_portes()
        with patch.object(type(self.env['bus.bus']), '_sendone') as bus:
            self.campagne.with_user(facturiste).action_facturer()
            self._travailler()

        facture = periode.facture_id
        self.assertEqual(facture.state, 'posted')
        self.assertEqual(facture.create_uid, facturiste)
        self.assertEqual(presta.facture_id, facture)
        self.assertEqual(facture.sending_data['author_user_id'], facturiste.id, "confiée à l'envoi natif")
        self.assertTrue(any('Émises : 1' in corps for corps in self.campagne.message_ids.mapped('body')))
        notifications = [appel.args for appel in bus.call_args_list if appel.args[1] == 'simple_notification']
        self.assertEqual([args[0] for args in notifications], [facturiste.partner_id])

    def test_un_second_clic_ne_refait_rien(self):
        periode = self._periode(self.souscription_base)
        self._facturer()
        facture = periode.facture_id
        facture.write({'sending_data': False, 'is_move_sent': True})  # le cron natif est passé

        self._facturer()

        self.assertEqual(periode.move_ids, facture)
        self.assertFalse(facture.sending_data, 'pas de second envoi')

    def test_relancer_renvoie_seulement_ce_qui_n_est_pas_parti(self):
        partie = self._periode(self.souscription_base)
        refusee = self._periode(self.souscription_hphc)
        self._facturer()
        partie.facture_id.write({'sending_data': False, 'is_move_sent': True})
        refusee.facture_id.sending_data = False

        self._facturer()

        self.assertFalse(partie.facture_id.sending_data)
        self.assertTrue(refusee.facture_id.sending_data)

    def test_plusieurs_paquets_dans_la_meme_execution(self):
        periodes = self._periode(self.souscription_base) | self._periode(self.souscription_hphc)
        with patch.object(type(self.campagne), '_TAILLE_PAQUET', 1):
            self._facturer()
        self.assertEqual(len(periodes.facture_id), 2)

    # --- Une erreur ne concerne que son contrat ---

    @mute_logger(LOG_ECHEC)
    def test_echec_isole_dans_la_pile_avec_son_message(self):
        saine = self._periode(self.souscription_base)
        moulin = self._moulin()
        ko = self._periode(moulin)
        presta = self._presta(souscription_id=moulin.id)

        self._facturer()

        self.assertTrue(saine.facture_id)
        self.assertFalse(ko.move_ids, 'ni facture ni brouillon')
        self.assertFalse(presta.facture_id, 'de retour dans la file')
        self.assertEqual(ko.raison, 'echec')
        self.assertIn('Aucune grille de prix', ko.consigne)
        self.assertNotIn(moulin, self.campagne._souscriptions_a_facturer(), 'plus retenté tout seul')
        self.assertTrue(
            any('Échecs (pile « À la main ») : 1' in corps for corps in self.campagne.message_ids.mapped('body'))
        )

    @mute_logger(LOG_ECHEC)
    def test_un_echec_disparait_a_la_relance_une_fois_corrige(self):
        saine = self._periode(self.souscription_base)
        ko = self._periode(self._moulin())
        self._facturer()
        self._creer_grille_moulin()

        self._facturer()

        self.assertTrue(ko.facture_id)
        self.assertFalse(ko.a_la_main)
        self.assertEqual(len(saine.move_ids), 1)

    @mute_logger(LOG_ECHEC)
    def test_signer_un_echec_ne_signe_pas_le_suivant(self):
        """Sinon la Période, plus dans la pile, serait retentée sans fin."""
        ko = self._periode(self._moulin())
        self._facturer()
        ko.verification_note = 'Grille demandée'
        ko.action_verifier()
        self.assertFalse(ko.a_la_main)

        self._facturer()

        self.assertTrue(ko.a_la_main)
        self.assertEqual(ko.raison, 'echec')

    @mute_logger(LOG_ECHEC)
    def test_geste_plus_gros_que_la_facture(self):
        """Odoo refuse un total négatif : la Période attend dans la pile, et le
        geste mis en attente laisse repartir la facture sans lui."""
        periode = self._periode(self.souscription_base)
        geste = self._presta(prix=-5000.0)
        self._facturer()
        self.assertEqual(periode.raison, 'echec')

        geste.en_attente = True
        self._facturer()

        self.assertTrue(periode.facture_id)
        self.assertFalse(geste.facture_id)

    @mute_logger(LOG_ECHEC)
    def test_contrat_sans_contact_rejoint_la_pile(self):
        self.souscription_base.partner_id = False
        periode = self._periode(self.souscription_base)
        self._facturer()
        self.assertFalse(periode.move_ids)
        self.assertEqual(periode.raison, 'echec')

    @mute_logger(LOG_ECHEC)
    def test_une_erreur_imprevue_ne_coute_aussi_que_son_contrat(self):
        ko, saine = self._periode(self.souscription_base), self._periode(self.souscription_hphc)
        composer = type(ko)._composer_lignes

        def planter(periode, grille):
            if periode == ko:
                raise ValueError('bogue')
            return composer(periode, grille)

        with patch.object(type(ko), '_composer_lignes', planter):
            self._facturer()
        self.assertIn('bogue', ko.echec_facturation)
        self.assertTrue(saine.facture_id)

    def test_interruption_en_pleine_operation_ne_laisse_rien(self):
        """La facture est créée et comptabilisée quand tout s'arrête : il n'en
        reste rien, et la reprise facture une seule fois."""
        periode = self._periode(self.souscription_base)
        presta = self._presta()
        with (
            patch.object(type(self.env['account.move']), '_demander_envoi', side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.souscription_base._facturer(self.MOIS)
        self.env.invalidate_all()
        self.assertFalse(self.env['account.move'].search([('periode_id', '=', periode.id)]))
        self.assertEqual(periode.provision_base_kwh, 0.0)
        self.assertFalse(presta.facture_id)
        self.assertFalse(periode.a_la_main)

        self.souscription_base._facturer(self.MOIS)
        self.assertEqual(len(periode.move_ids), 1)

    def test_un_conflit_d_acces_n_est_pas_la_faute_du_contrat(self):
        periode = self._periode(self.souscription_base)
        with (
            patch.object(type(periode), '_facturer', side_effect=OperationalError),
            self.assertRaises(OperationalError),
        ):
            self.souscription_base._facturer(self.MOIS)
        self.assertFalse(periode.echec_facturation)

    # --- Plusieurs mois pour un même contrat ---

    def test_les_retards_sont_rattrapes_dans_l_ordre_pas_le_mois_d_avance(self):
        mars, fevrier, avril = (self._periode(self.souscription_base, mois) for mois in (3, 2, 4))
        presta = self._presta()

        self._facturer()

        self.assertLess(fevrier.facture_id.id, mars.facture_id.id)
        self.assertFalse(avril.facture_id, 'avril attend sa campagne')
        self.assertEqual(presta.facture_id, fevrier.facture_id, 'ramassée une seule fois')

    def test_un_retard_non_parti_reste_visible_et_repart(self):
        """« Facturer » mars émet aussi février : si son mail ne part pas, c'est
        la campagne de mars qui doit le montrer et le relancer."""
        fevrier, mars = self._periode(self.souscription_base, 2), self._periode(self.souscription_base, 3)
        self._facturer()
        (fevrier | mars).facture_id.write({'sending_data': False, 'is_move_sent': False})

        self.assertEqual(self.campagne._factures_a_envoyer(), (fevrier | mars).facture_id)
        self.campagne.action_facturer()
        self.assertTrue(fevrier.facture_id.sending_data)

    @mute_logger(LOG_ECHEC)
    def test_un_mois_en_erreur_n_emet_rien_pour_le_contrat(self):
        fevrier, mars = self._periode(self.souscription_base, 2), self._periode(self.souscription_base, 3)
        # Une grille sans aucun prix à partir de mars.
        self.env['grille.prix'].create({'name': 'Grille vide', 'date_debut': date(2024, 3, 1)})
        presta = self._presta()

        self._facturer()

        self.assertFalse((fevrier | mars).move_ids)
        self.assertFalse(presta.facture_id)
        self.assertEqual((fevrier | mars).mapped('raison'), ['echec', 'echec'])
        self.assertIn('Mars 2024', fevrier.echec_facturation, 'le message nomme le mois fautif')
