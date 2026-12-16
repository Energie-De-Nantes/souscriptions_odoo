from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    # Champ d'atterrissage migration (#106, ADR 0023) : nom d'usage choisi par
    # le contact, distinct du nom légal (`name`) — repris de `x_blaze` (prod).
    blaze = fields.Char(
        string='Blaze',
        help="Nom d'usage choisi par le contact, distinct de son nom légal.",
    )

    @api.depends('additional_identifiers')
    def _compute_is_company(self):
        """Odoo 20 déduit « société » du seul numéro de TVA. Une association ou
        une copropriété a un SIRET sans TVA : elle doit rester pro (prix HT,
        majoration PRO)."""
        super()._compute_is_company()
        for partner in self:
            if partner.commercial_partner_id == partner and partner._get_additional_identifier('FR_SIRET'):
                partner.is_company = True
