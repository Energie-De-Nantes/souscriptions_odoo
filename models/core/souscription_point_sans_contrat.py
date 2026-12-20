"""Points sans contrat (#416) : les points en service qu'electricore voit dans le
périmètre et qu'aucun de nos contrats ne cite (`etat_enedis().points_sans_contrat`).

Chacun se range une fois et le classement s'en souvient. Des indices proposent,
un humain confirme par groupes entiers ; des indices contradictoires laissent le
point « à classer ». Le classement vaut pour une RSC : un nouvel occupant arrive
avec une nouvelle RSC et repose la question. Rien de propre à une entité n'est
écrit ici : préfixes de référence demandeur et départements sont des réglages.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError

CLASSEMENTS = [
    ('a_classer', 'À classer'),
    ('contrat_manquant', 'À nous, contrat manquant'),
    ('sans_contrat', 'À nous, sans contrat'),
    ('autre_entite', 'À une autre entité'),
]


class SouscriptionPointSansContrat(models.Model):
    _name = 'souscription.point.sans.contrat'
    _description = 'Point en service sans contrat'
    _order = 'classement, date_entree desc'

    ref_situation_contractuelle = fields.Char(string='RSC', required=True, readonly=True)
    pdl = fields.Char(string='PDL', readonly=True)
    date_entree = fields.Date(string="Date d'entrée", readonly=True)
    evenement_entree = fields.Char(string="Événement d'entrée", readonly=True)
    ref_demandeur = fields.Char(string='Référence demandeur', readonly=True)
    code_postal = fields.Char(string='Code postal', readonly=True)
    classement = fields.Selection(CLASSEMENTS, default='a_classer', required=True, readonly=True)
    proposition = fields.Selection(CLASSEMENTS[1:], readonly=True)
    indices = fields.Char(string='Indices', readonly=True)
    explication = fields.Text(string='Explication')
    # Plus sans contrat (contrat créé, point sorti) : il disparaît des listes, son classement reste.
    active = fields.Boolean(default=True)

    _rsc_unique = models.Constraint('UNIQUE(ref_situation_contractuelle)', 'Ce point est déjà rangé.')

    @api.model
    def _synchroniser(self, points):
        """La liste d'electricore fait foi pour ce qui est en service sans contrat ;
        notre classement fait foi pour ce qu'on en fait."""
        tous = self.with_context(active_test=False).search([])
        par_rsc = {p.ref_situation_contractuelle: p for p in tous}
        vus = self.browse()
        for point in points:
            vals = {
                'pdl': point.pdl,
                'date_entree': point.date_entree,
                'evenement_entree': point.evenement_entree,
                'ref_demandeur': point.ref_demandeur,
                'code_postal': point.code_postal,
                'active': True,
            }
            existant = par_rsc.get(point.ref_situation_contractuelle)
            if existant:
                changes = {champ: valeur for champ, valeur in vals.items() if existant[champ] != valeur}
                if changes:
                    existant.write(changes)
            else:
                existant = self.create({'ref_situation_contractuelle': point.ref_situation_contractuelle, **vals})
            vus |= existant
        (tous.filtered('active') - vus).write({'active': False})
        vus.filtered(lambda p: p.classement == 'a_classer')._proposer()

    def _proposer(self):
        societe = self.env.company
        # Saisies libres chez Enedis : « EDN-1 », « edn 1 »… la casse ne compte pas.
        prefixes = [p.strip().upper() for p in (societe.prefixes_ref_demandeur or '').split(',') if p.strip()]
        departements = {d.strip() for d in (societe.departements or '').split(',') if d.strip()}
        Souscription = self.env['souscription.souscription'].with_context(active_test=False)
        for point in self:
            if not societe.perimetre_partage:
                point.write({'proposition': 'contrat_manquant', 'indices': _('seule entité du périmètre')})
                continue
            votes = {}
            if point.pdl and Souscription.search_count([('pdl', '=', point.pdl)]):
                votes[_('un contrat a déjà existé sur ce PDL')] = 'contrat_manquant'
            if point.ref_demandeur and any(point.ref_demandeur.strip().upper().startswith(p) for p in prefixes):
                votes[_("référence demandeur de l'entité")] = 'contrat_manquant'
            if departements and point.code_postal and point.code_postal[:2] not in departements:
                votes[_("hors des départements de l'entité")] = 'autre_entite'
            # Des indices qui se contredisent : un humain tranche.
            propositions = set(votes.values())
            point.write(
                {
                    'proposition': propositions.pop() if len(propositions) == 1 else False,
                    'indices': ', '.join(votes) or False,
                }
            )

    def _classer(self, classement):
        self.write({'classement': classement})

    def action_accepter_proposition(self):
        for proposition in {p.proposition for p in self if p.proposition}:
            self.filtered(lambda p, prop=proposition: p.proposition == prop)._classer(proposition)

    def action_classer_contrat_manquant(self):
        self._classer('contrat_manquant')

    def action_classer_sans_contrat(self):
        if self.filtered(lambda p: not (p.explication or '').strip()):
            raise UserError(_('« À nous, sans contrat » : expliquez pourquoi, point par point.'))
        self._classer('sans_contrat')

    def action_classer_autre_entite(self):
        self._classer('autre_entite')

    def action_reclasser(self):
        self.write({'classement': 'a_classer'})
        self._proposer()
