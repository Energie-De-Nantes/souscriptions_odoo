from odoo import api, fields, models
from odoo.exceptions import UserError


class SouscriptionPeriodeLigne(models.Model):
    """Ligne écrite à la main sur une Période (#406) : remplace le calcul pour
    ce que la grille ne sait pas prixer (C4, cas particulier). La TVA et le compte
    suivent le produit, comme pour une ligne calculée."""

    _name = 'souscription.periode.ligne'
    _description = 'Ligne de facturation écrite à la main'
    _order = 'sequence, id'

    periode_id = fields.Many2one('souscription.periode', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    product_id = fields.Many2one(
        'product.product',
        string='Produit',
        required=True,
        domain=[('type', '=', 'service')],
        help='Porte la TVA et le compte comptable.',
    )
    name = fields.Char(string='Libellé', compute='_compute_name', store=True, readonly=False, required=True)
    quantite = fields.Float(string='Quantité', default=1.0, digits=(16, 3))
    uom_id = fields.Many2one('uom.uom', related='product_id.uom_id', string='Unité')
    prix_unitaire = fields.Float(string='Prix unitaire HT (€)', digits=(16, 6))
    montant = fields.Float(string='Montant HT (€)', compute='_compute_montant')

    @api.depends('product_id')
    def _compute_name(self):
        for ligne in self:
            ligne.name = ligne.name or ligne.product_id.name

    @api.depends('quantite', 'prix_unitaire')
    def _compute_montant(self):
        for ligne in self:
            ligne.montant = ligne.quantite * ligne.prix_unitaire

    def _toucher(self, periodes):
        """Figées à l'émission ; avant, toute retouche annule la signature :
        on ne signe pas un calcul qui change ensuite."""
        for periode in periodes:
            if periode._est_facturee_emise():
                raise UserError(
                    f'Période {periode.mois_annee} : facture émise, modification interdite. '
                    'Corrigez par un avoir ou par une régularisation.'
                )
        periodes.filtered('raisons_verifiees').raisons_verifiees = False

    @api.model_create_multi
    def create(self, vals_list):
        lignes = super().create(vals_list)
        lignes._toucher(lignes.periode_id)
        return lignes

    def write(self, vals):
        self._toucher(self.periode_id)
        resultat = super().write(vals)
        if 'periode_id' in vals:
            self._toucher(self.periode_id)
        return resultat

    def unlink(self):
        self._toucher(self.periode_id)
        return super().unlink()

    def _vals_facture(self):
        self.ensure_one()
        return {
            'product_id': self.product_id.id,
            'name': self.name,
            'quantity': self.quantite,
            'price_unit': self.prix_unitaire,
            'product_uom_id': self.uom_id.id,
            'souscription_ligne_generee': True,
        }
