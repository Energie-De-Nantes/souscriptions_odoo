"""L'envoi d'une facture d'énergie par la tâche de fond native (#407) : ce qui est
parti, ce qui ne l'est pas, et comment ça se relance. Le cron natif tourne pour de
vrai ; seul le serveur mail est absent."""

from datetime import date

from odoo.tests.common import tagged

from .common import SouscriptionsTestCase


@tagged('souscriptions', 'souscriptions_envoi', 'post_install', '-at_install')
class TestEnvoiFacture(SouscriptionsTestCase):
    def setUp(self):
        super().setUp()
        self.periode = self.create_test_periode(
            self.souscription_base, date_debut=date(2024, 3, 1), date_fin=date(2024, 4, 1)
        )

    def _envoyer(self):
        with self.enter_registry_test_mode():
            self.env.ref('account.ir_cron_account_move_send').method_direct_trigger()
        self.env.invalidate_all()

    def _mails(self, facture):
        return facture.message_ids.filtered(lambda m: m.message_type == 'comment' and m.attachment_ids)

    def test_envoyee_une_seule_fois(self):
        facture = self.periode._facturer()
        self.assertTrue(facture.sending_data)
        self.assertFalse(facture.is_move_sent)

        self._envoyer()

        self.assertTrue(facture.is_move_sent)
        self.assertFalse(facture.sending_data)
        self.assertEqual(self._mails(facture).partner_ids, self.partner_test)

        facture._demander_envoi()
        self.assertFalse(facture.sending_data, 'déjà partie')
        self._envoyer()
        self.assertEqual(len(self._mails(facture)), 1)

    def test_sans_adresse_reste_non_envoyee_puis_repart(self):
        self.partner_test.email = False
        facture = self.periode._facturer()

        self._envoyer()

        self.assertEqual(facture.state, 'posted')
        self.assertFalse(facture.is_move_sent, 'le natif la croit envoyée dès que le PDF existe')
        self.assertFalse(facture.sending_data, 'pas de nouvel essai en boucle')
        self.assertFalse(self._mails(facture))

        self.partner_test.email = 'trouvee@example.com'
        facture._demander_envoi()
        self._envoyer()

        self.assertTrue(facture.is_move_sent)
        self.assertEqual(len(self._mails(facture)), 1)

    def test_refus_du_serveur_mail(self):
        facture = self.periode._facturer()
        self._envoyer()
        mail = self.env['mail.mail'].search([('mail_message_id', 'in', self._mails(facture).ids)])
        self.assertTrue(mail)

        mail._postprocess_sent_message([], [], failure_reason='refusé', failure_type='mail_smtp')
        self.assertFalse(facture.is_move_sent)

        # Relancé depuis le fil de discussion, geste natif : elle redevient envoyée,
        # la campagne ne la renverra pas.
        mail._postprocess_sent_message(self.partner_test, [])
        self.assertTrue(facture.is_move_sent)

    def test_relancer_remplace_le_mail_refuse(self):
        """L'exemplaire refusé ne doit plus pouvoir repartir à côté du nouveau."""
        facture = self.periode._facturer()
        self._envoyer()
        mail = self.env['mail.mail'].search([('mail_message_id', 'in', self._mails(facture).ids)])
        mail.state = 'exception'
        mail._postprocess_sent_message([], [], failure_type='mail_smtp')

        facture._demander_envoi()
        self._envoyer()

        self.assertEqual(mail.state, 'cancel')
        self.assertTrue(facture.is_move_sent)
        self.assertEqual(len(self._mails(facture)), 2)

    def test_un_message_perdu_ne_remet_pas_la_facture_a_envoyer(self):
        facture = self.periode._facturer()
        self._envoyer()
        message = facture.message_post(body='Une question', partner_ids=self.partner_test.ids)
        mail = self.env['mail.mail'].search([('mail_message_id', '=', message.id)])
        self.assertTrue(mail)
        mail._postprocess_sent_message([], [], failure_type='mail_smtp')
        self.assertTrue(facture.is_move_sent)

    def test_regularisation_envoyee_par_le_meme_chemin(self):
        regularisation = self.env['souscription.regularisation'].create(
            {'souscription_id': self.souscription_base.id, 'date_debut': date(2024, 1, 1), 'date_fin': date(2024, 2, 1)}
        )
        self.env['souscription.regularisation.ligne'].create(
            {
                'regularisation_id': regularisation.id,
                'grille_id': self.grille_prix.id,
                'cadran': 'base',
                'ecart_kwh': -50.0,
                'prix_kwh': 0.15,
            }
        )
        action = regularisation.action_facturer()
        avoir = self.env['account.move'].browse(action['res_id'])
        self.assertEqual((avoir.move_type, avoir.state), ('out_refund', 'posted'))

        self._envoyer()

        self.assertTrue(avoir.is_move_sent)
        self.assertEqual(len(self._mails(avoir)), 1)
