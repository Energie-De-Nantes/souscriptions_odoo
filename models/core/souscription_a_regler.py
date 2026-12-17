from odoo import api, fields, models
from odoo.fields import Domain

# Ce qui empêchera d'envoyer la facture ou de l'encaisser (#416) : code -> (constat,
# quoi faire). Recalculé, jamais saisi ; alerte, sans bloquer la facturation.
CONTROLES = {
    'mail': ('Contact sans adresse mail', "L'ajouter sur le contact, sinon ses factures ne partiront pas."),
    'mode': ('Mode de paiement manquant', 'Le choisir sur le contrat.'),
    'iban': ('Prélèvement sans IBAN', 'Ajouter le compte bancaire sur le contact, ou changer le mode de paiement.'),
    'mandat': ('Prélèvement sans mandat actif', 'Faire signer un mandat et le créer, ou changer le mode de paiement.'),
}


class SouscriptionARegler(models.Model):
    _inherit = 'souscription.souscription'

    # Non stocké : un mail, un compte ou un mandat change hors de ce module.
    a_regler = fields.Text(
        string='À régler',
        compute='_compute_a_regler',
        search='_search_a_regler',
        compute_sudo=True,
        help="Ce qui empêchera d'envoyer ou d'encaisser les factures de ce contrat.",
    )

    @api.model
    def _domaines_a_regler(self):
        """Contrats concernés, par code de ``CONTROLES`` : source unique du calcul et de
        la recherche. Limité aux contrats qu'on facture encore. Le compte et le mandat
        peuvent être portés par la société du contact."""
        factures_encore = Domain('active', '=', True) & Domain('etat', 'in', ('en_service', 'en_attente_cloture'))
        prelevement = factures_encore & Domain('mode_paiement', '=', 'prelevement')
        # À part : en recherche, un chemin qui part d'un contact vide ne ramène rien.
        sans_contact = Domain('partner_id', '=', False)

        def absent_de(partenaires):
            return sans_contact | (
                Domain('partner_id', 'not in', partenaires.ids)
                & Domain('partner_id.commercial_partner_id', 'not in', partenaires.ids)
            )

        # ponytail: lit tous les comptes et mandats actifs (un par contrat, quelques
        # milliers) ; passer par des sous-requêtes si la liste devient lente.
        avec_compte = self.env['res.partner.bank'].sudo().search([]).partner_id
        mandates = self.env['souscription.sepa.mandat'].partenaires_mandates()
        return {
            'mail': factures_encore & (sans_contact | Domain('partner_id.email', '=', False)),
            'mode': factures_encore & Domain('mode_paiement', '=', False),
            'iban': prelevement & absent_de(avec_compte),
            'mandat': Domain.FALSE if mandates is None else prelevement & absent_de(mandates),
        }

    @api.depends('etat', 'mode_paiement', 'partner_id.email', 'partner_id.bank_ids')
    def _compute_a_regler(self):
        concernees = {code: self.filtered_domain(domaine) for code, domaine in self._domaines_a_regler().items()}
        for souscription in self:
            souscription.a_regler = '\n'.join(
                ' : '.join(CONTROLES[code]) for code in CONTROLES if souscription in concernees[code]
            )

    def _search_a_regler(self, operator, value):
        """``('a_regler', '=', 'mail')`` pour un constat, ``('a_regler', '!=', False)`` pour tous."""
        if operator != 'in':
            return NotImplemented
        domaines = self._domaines_a_regler()
        domaine = Domain.OR(domaines[code] for code in value if code in domaines)
        if not all(value):
            domaine |= ~Domain.OR(domaines.values())
        return Domain('id', 'in', self.sudo()._search(domaine))
