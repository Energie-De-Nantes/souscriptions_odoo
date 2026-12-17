from odoo import api, models


class AccountMoveSend(models.AbstractModel):
    """`is_move_sent` dit la vérité pour une facture d'énergie (#407).

    Le natif coche ce champ dès que le PDF existe, même sans adresse mail, et ne
    le recoche pas quand un envoi relancé réutilise le PDF. Or c'est lui qui dit
    quelles factures restent à envoyer : il suit ici le résultat de l'envoi."""

    _inherit = 'account.move.send'

    @api.model
    def _noter_envoi(self, moves_data, envoyee):
        factures = self.env['account.move'].browse([move.id for move in moves_data])
        factures.filtered('is_facture_energie').is_move_sent = envoyee

    @api.model
    def _hook_if_success(self, moves_data, from_cron=False):
        # Avant l'envoi : un refus du serveur mail doit avoir le dernier mot.
        self._noter_envoi(moves_data, True)
        return super()._hook_if_success(moves_data, from_cron=from_cron)

    @api.model
    def _hook_if_errors(self, moves_data, allow_raising=True):
        res = super()._hook_if_errors(moves_data, allow_raising=allow_raising)
        self._noter_envoi(moves_data, False)
        return res


class MailMail(models.Model):
    _inherit = 'mail.mail'

    def _postprocess_sent_message(self, success_pids, success_emails, failure_reason=False, failure_type=None):
        """Le serveur mail répond après coup : une facture d'énergie refusée
        redevient « non envoyée ». Les pièces jointes distinguent l'envoi de la
        facture d'un simple message au fil de discussion."""
        for mail in self.sudo().filtered(lambda m: m.model == 'account.move' and m.attachment_ids):
            facture = self.env['account.move'].sudo().browse(mail.res_id).exists()
            if facture.is_facture_energie and facture.partner_id in mail.recipient_ids:
                partie = not failure_type or facture.partner_id in success_pids
                # N'écrire que si ça change : un conflit d'accès ici, après l'envoi,
                # ferait repartir le mail.
                if facture.is_move_sent != partie:
                    facture.is_move_sent = partie
        return super()._postprocess_sent_message(
            success_pids, success_emails, failure_reason=failure_reason, failure_type=failure_type
        )
