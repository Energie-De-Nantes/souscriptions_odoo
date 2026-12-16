from odoo import _, api, fields, models
from odoo.exceptions import UserError

# Raisons qui sortent une Période du cas nominal (#405, PRD #403), dans l'ordre
# d'affichage : code -> (libellé, quoi faire). Recalculées, jamais saisies.
RAISONS = {
    'echec': (
        'Échec de la facturation',
        'Corriger la cause, puis relancer « Facturer » depuis la campagne.',
    ),
    'manuel': (
        'Contrat facturé à la main',
        'Motif porté par le contrat.',
    ),
    'lignes': (
        'Lignes écrites à la main',
        'Écrire les lignes de la facture (produit, quantité, prix), joindre le calcul si besoin, puis signer.',
    ),
    'absente': (
        'Aucune donnée Enedis',
        "Attendre les relevés, ou vérifier la RSC et la date d'entrée du contrat. À défaut, saisir une estimation.",
    ),
    'incalculable': (
        'Consommation incalculable',
        "Un index manque au début ou à la fin du mois. Attendre le relevé, ou saisir une estimation de l'énergie.",
    ),
    'pdl': (
        'PDL différent chez Enedis',
        "La RSC du contrat désigne un autre point de livraison : corriger l'un ou l'autre avant de facturer.",
    ),
    'provision': (
        'Lissé sans provision',
        'Saisir la provision sur cette période, et sur le contrat pour les mois suivants.',
    ),
}
# Deux façons de dire « pas de consommation » : signer l'une vaut pour l'autre.
SANS_CONSO = {'absente', 'incalculable'}


class SouscriptionPeriodePile(models.Model):
    """Pile « À la main » : on automatise le cas nominal, le reste se traite
    ici, avec sa raison. Une Période dans la pile ne peut pas être facturée ; elle
    en sort quand la cause disparaît, ou quand quelqu'un la signe."""

    _inherit = 'souscription.periode'

    partner_id = fields.Many2one(related='souscription_id.partner_id', string='Souscripteur·rice')
    qualite = fields.Selection(selection_add=[('absente', 'Aucune donnée')])
    pdl_enedis = fields.Char(string='PDL chez Enedis', readonly=True)

    lignes_a_la_main = fields.Boolean(
        string='Écrire les lignes à la main',
        help='Les lignes ci-dessous remplacent le calcul par la grille de prix.',
    )
    ligne_ids = fields.One2many('souscription.periode.ligne', 'periode_id', string='Lignes à la main')
    piece_ids = fields.Many2many('ir.attachment', string='Pièces jointes', help='Le tableur du calcul, par exemple.')
    montant_prevu = fields.Float(
        string='Montant prévu HT (€)',
        compute='_compute_montant_prevu',
        help='Ce que la période facturerait maintenant, hors prestations Enedis.',
    )

    # Le message de l'erreur qui a empêché la facture (#407). Effacé à chaque
    # relance humaine : un essai par clic, jamais de boucle.
    echec_facturation = fields.Char(string='Échec de la facturation', readonly=True, copy=False)

    raisons = fields.Char(string='Raisons (codes)', compute='_compute_raisons', store=True)
    raison = fields.Selection(
        [(code, libelle) for code, (libelle, _consigne) in RAISONS.items()],
        string='Raison',
        compute='_compute_raisons',
        store=True,
    )
    a_la_main = fields.Boolean(string='À la main', compute='_compute_raisons', store=True, index=True)
    a_la_main_depuis = fields.Datetime(string='Depuis', compute='_compute_raisons', store=True)
    consigne = fields.Text(string='Que faire', compute='_compute_consigne')
    alertes = fields.Char(string='Alertes', compute='_compute_alertes', store=True, help='À regarder, sans bloquer.')

    verification_note = fields.Text(string='Explication', help='Ce qui a été vérifié ou corrigé, et pourquoi.')
    verifie_par_id = fields.Many2one('res.users', string='Vérifié par', readonly=True, copy=False)
    verifie_le = fields.Datetime(string='Vérifié le', readonly=True, copy=False)
    raisons_verifiees = fields.Char(readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        energies = [champ for champ in self._fields if champ.startswith('energie_')]
        for vals in vals_list:
            if 'lignes_a_la_main' not in vals:
                souscription = self.env['souscription.souscription'].browse(vals['souscription_id'])
                vals['lignes_a_la_main'] = bool(souscription.puissance_hors_grille)
            # Ni verdict ni énergie : personne n'a rien mesuré ni estimé.
            if not vals.get('qualite') and not any(vals.get(champ) for champ in energies):
                vals['qualite'] = 'absente'
        return super().create(vals_list)

    @api.depends('souscription_id.name', 'mois_annee')
    def _compute_display_name(self):
        for periode in self:
            periode.display_name = f'{periode.souscription_id.name} — {periode.mois_annee or ""}'

    def _raisons(self):
        """Codes des raisons actives, dans l'ordre de ``RAISONS``."""
        self.ensure_one()
        if self._est_facturee_emise():
            return []
        souscription = self.souscription_id
        au_reel = self._a_tamponner()
        actives = {
            'echec': self.echec_facturation,
            'manuel': souscription.motif_facturation_manuelle,
            'lignes': self.lignes_a_la_main,
            'absente': self.qualite == 'absente',
            # Un lissé se facture sur sa provision : sa conso du mois n'y change rien.
            'incalculable': self.qualite == 'incalculable' and au_reel,
            'pdl': self.pdl_enedis and self.pdl_enedis != souscription.pdl,
            'provision': not au_reel
            and not (self.provision_base_kwh or self.provision_hp_kwh or self.provision_hc_kwh),
        }
        return [code for code in RAISONS if actives[code]]

    @api.depends(
        'echec_facturation',
        'lignes_a_la_main',
        'qualite',
        'pdl_enedis',
        'lisse_periode',
        'date_debut',
        'date_fin',
        'provision_base_kwh',
        'provision_hp_kwh',
        'provision_hc_kwh',
        'facture_legacy_ref',
        'facture_id',
        'raisons_verifiees',
        'souscription_id.pdl',
        'souscription_id.date_fin',
        'souscription_id.motif_facturation_manuelle',
    )
    def _compute_raisons(self):
        for periode in self:
            raisons = periode._raisons()
            # Une raison apparue après la signature remet la Période dans la pile.
            restantes = set(raisons) - set((periode.raisons_verifiees or '').split(','))
            periode.raisons = ','.join(raisons)
            periode.raison = raisons[0] if raisons else False
            periode.a_la_main = bool(restantes)
            periode.a_la_main_depuis = (periode.a_la_main_depuis or fields.Datetime.now()) if restantes else False

    @api.depends('raisons', 'echec_facturation', 'souscription_id.motif_facturation_manuelle')
    def _compute_consigne(self):
        for periode in self:
            consignes = {code: ' : '.join(raison) for code, raison in RAISONS.items()}
            consignes['manuel'] = f'Contrat facturé à la main : {periode.souscription_id.motif_facturation_manuelle}'
            consignes['echec'] = f'{periode.echec_facturation}\n{RAISONS["echec"][1]}'
            lignes = [consignes[code] for code in (periode.raisons or '').split(',') if code]
            periode.consigne = '\n'.join(lignes)

    @api.depends(
        'qualite',
        'has_changement',
        'puissance_moyenne_kva',
        'puissance_souscrite_periode',
        'souscription_id.mode_paiement',
    )
    def _compute_alertes(self):
        for periode in self:
            alertes = []
            if periode.qualite == 'estimée':
                alertes.append('conso estimée')
            # Un changement en cours de mois explique l'écart : la moyenne tombe entre deux puissances.
            if (
                periode.puissance_moyenne_kva
                and periode.puissance_souscrite_periode
                and not periode.has_changement
                and abs(periode.puissance_moyenne_kva - periode.puissance_souscrite_periode) > 0.01
            ):
                alertes.append(f'puissance {periode.puissance_moyenne_kva:g} kVA chez Enedis')
            if not periode.souscription_id.mode_paiement:
                alertes.append('mode de paiement manquant')
            periode.alertes = ', '.join(alertes)

    def action_verifier(self):
        """Signature « Vérifié à la main » : qui, quand, pourquoi — tracée sur la
        Souscription, pour rester lisible mois après mois."""
        for periode in self.filtered('a_la_main'):
            note = (periode.verification_note or '').strip()
            if not note:
                raise UserError(_('Expliquez en un mot ce qui a été vérifié ou corrigé avant de signer.'))
            if periode.lignes_a_la_main and not periode.ligne_ids:
                raise UserError(_('Écrivez les lignes de la facture avant de signer.'))
            raisons = set(periode.raisons.split(','))
            if raisons & SANS_CONSO:
                raisons |= SANS_CONSO
            # Un échec s'efface, il ne se signe pas d'avance : le suivant doit revenir ici.
            raisons.discard('echec')
            libelles = ', '.join(RAISONS[code][0] for code in periode.raisons.split(','))
            periode.write(
                {
                    'echec_facturation': False,
                    'raisons_verifiees': ','.join(sorted(raisons)),
                    'verifie_par_id': self.env.user.id,
                    'verifie_le': fields.Datetime.now(),
                }
            )
            periode.souscription_id.message_post(
                body=_(
                    'Période %(mois)s vérifiée à la main (%(raisons)s) : %(note)s',
                    mois=periode.mois_annee,
                    raisons=libelles,
                    note=note,
                )
            )

    def _verifier_facturable(self):
        """Garde unique : aucun chemin ne facture une Période de la pile, ni deux
        fois la même."""
        for periode in self:
            if periode._est_facturee_emise():
                raise UserError(
                    _(
                        '%(contrat)s, %(mois)s : déjà facturée.',
                        contrat=periode.souscription_id.name,
                        mois=periode.mois_annee,
                    )
                )
        for periode in self.filtered('a_la_main'):
            raise UserError(
                _(
                    '%(contrat)s, %(mois)s : à traiter à la main avant de facturer.\n%(consigne)s',
                    contrat=periode.souscription_id.name,
                    mois=periode.mois_annee,
                    consigne=periode.consigne,
                )
            )

    def _composer_lignes(self, grille):
        if not self.lignes_a_la_main:
            return super()._composer_lignes(grille)
        return [(0, 0, ligne._vals_facture()) for ligne in self.ligne_ids]

    @api.depends(
        'lignes_a_la_main',
        'ligne_ids.montant',
        'jours',
        'puissance_moyenne_kva',
        'energie_base_kwh',
        'energie_hp_kwh',
        'energie_hc_kwh',
        'provision_base_kwh',
        'provision_hp_kwh',
        'provision_hc_kwh',
        'facture_id',
    )
    def _compute_montant_prevu(self):
        for periode in self:
            try:
                grille = self.env['grille.prix'].get_grille_active(
                    periode.date_debut, regime=periode.regime_prix_periode
                )
                lignes = periode._composer_lignes(grille)
            except UserError:
                lignes = []  # pas de prix ou pas de puissance : rien à prévoir encore
            periode.montant_prevu = sum(
                vals['quantity'] * vals['price_unit'] for _cmd, _id, vals in lignes if vals.get('product_id')
            )
