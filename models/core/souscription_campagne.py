"""Le mois de facturation (#409, PRD #403, amende les ADR 0025, 0035 et 0036).

Un écran qui se lit comme un parcours : données reçues, prêtes ou à la main,
émises, envoyées, réglées. Chaque compteur filtre la liste des Périodes en
dessous, dans le même écran : la barre reste toujours visible. Tout est dérivé
des Périodes et des factures ; le mois ne persiste que ce qui est à lui (lettre,
notes, filtre affiché, état du passage du matin et de la facturation).

Le travail vient de deux tâches de fond : le passage du matin tire les données
(#408), « Facturer le mois » émet par paquets au nom de la personne qui a
cliqué (ADR 0035).
"""

import logging
from collections import defaultdict

from babel.dates import format_date
from dateutil.relativedelta import relativedelta
from markupsafe import Markup, escape
from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_datetime, is_html_empty
from psycopg2 import OperationalError

from .souscription_periode_pile import SANS_CONSO

_logger = logging.getLogger(__name__)

# Où en est chaque Période du mois, dans l'ordre du parcours.
ETATS = {
    'attente': 'Données attendues',
    'prete': 'Prêtes',
    'a_la_main': 'À la main',
    'emise': 'Émises',
    'envoyee': 'Envoyées',
    'reglee': 'Réglées',
}
# `reversed` n'en est pas : une facture corrigée par avoir n'est pas payée.
PAYEES = ('paid', 'in_payment')


class SouscriptionCampagneFacturation(models.Model):
    _name = 'souscription.campagne.facturation'
    _description = 'Mois de facturation'
    _order = 'mois desc'
    # Le journal du mois reçoit le récapitulatif de chaque facturation.
    _inherit = ['mail.thread']

    name = fields.Char(string='Nom', compute='_compute_name', store=True)
    # Même type que souscription.periode.mois : rapprochement par égalité directe.
    mois = fields.Date(
        string='Mois',
        required=True,
        default=lambda self: self._default_mois(),
        help="Mois facturé — n'importe quelle date du mois convient, seuls l'année et le mois comptent.",
    )
    note_ids = fields.One2many('souscription.campagne.note', 'campagne_id', string='Notes')
    # Tout l'éditorial du mail de facture (#313, ADR 0034), reporté du mois précédent.
    lettre_mois = fields.Html(string='Lettre du mois')

    currency_id = fields.Many2one('res.currency', string='Devise', compute='_compute_currency_id')
    nb_perimetre = fields.Integer(string='Périmètre', compute='_compute_compteurs')
    nb_recues = fields.Integer(string='Données reçues', compute='_compute_compteurs')
    nb_pretes = fields.Integer(string='Prêtes', compute='_compute_compteurs')
    nb_a_la_main = fields.Integer(string='À la main', compute='_compute_compteurs')
    nb_emises = fields.Integer(string='Émises', compute='_compute_compteurs')
    nb_envoyees = fields.Integer(string='Envoyées', compute='_compute_compteurs')
    nb_reglees = fields.Integer(string='Réglées', compute='_compute_compteurs')
    nb_factures_emises = fields.Integer(string='Factures émises', compute='_compute_compteurs')
    total_emis_ttc = fields.Monetary(
        string='Total émis TTC', compute='_compute_compteurs', currency_field='currency_id'
    )
    et_maintenant = fields.Text(string='Et maintenant ?', compute='_compute_compteurs')
    nb_points_sans_contrat = fields.Integer(
        string='Points sans contrat', compute='_compute_compteurs', help='À classer, ou contrat manquant.'
    )

    # ponytail: filtre partagé par tous ceux qui ouvrent ce mois ; par personne
    # (contexte) si deux facturistes travaillent le même mois en même temps.
    filtre = fields.Selection(
        [('tout', 'Tout le mois'), *ETATS.items()], string='Liste affichée', default='a_la_main', required=True
    )
    periode_ids = fields.Many2many('souscription.periode', string='Périodes', compute='_compute_periode_ids')

    donnees_attendues = fields.Boolean(
        string='Données pas encore arrivées',
        compute='_compute_donnees_attendues',
        help='Trop de compteurs communicants sans consommation calculable : le mois attend ses données.',
    )
    passage_reussi_le = fields.Datetime(string='Données à jour le', readonly=True, copy=False)
    passage_erreur = fields.Text(string='Dernier passage en échec', readonly=True, copy=False)
    passage_demande = fields.Boolean(string='Passage demandé', readonly=True, copy=False)

    # Relevés M023 (#409) : déposés à la main sur SGE ; le mois dit quand, et où on en est.
    releves_commandes_le = fields.Date(string='Relevés commandés le', readonly=True, copy=False)
    releves_commandes_par_id = fields.Many2one('res.users', string='Commandés par', readonly=True, copy=False)
    releves_consigne = fields.Char(string='Relevés à commander', compute='_compute_releves_consigne')

    # Intention de la tâche de fond (ADR 0035) : posée au clic, retombée à la fin.
    facturation_en_cours = fields.Boolean(string='Facturation en cours', readonly=True, copy=False)
    facturation_par_id = fields.Many2one('res.users', string='Facturation demandée par', readonly=True, copy=False)

    _unique_mois = models.Constraint('UNIQUE(mois)', 'Ce mois existe déjà.')

    @api.model
    def _default_mois(self):
        """1er du mois précédent (on ferme le mois qui vient de s'écouler)."""
        return fields.Date.context_today(self).replace(day=1) - relativedelta(months=1)

    @api.depends('mois')
    def _compute_name(self):
        for campagne in self:
            campagne.name = (
                format_date(campagne.mois, format='MMMM yyyy', locale='fr_FR').capitalize() if campagne.mois else ''
            )

    @api.model_create_multi
    def create(self, vals_list):
        # Mois révolu seulement : un mois en cours tirerait un périmètre et des relevés incomplets.
        premier_mois_courant = fields.Date.context_today(self).replace(day=1)
        for vals in vals_list:
            if vals.get('mois'):
                vals['mois'] = fields.Date.to_date(vals['mois']).replace(day=1)
            mois = vals.get('mois') or self._default_mois()
            if mois >= premier_mois_courant:
                raise UserError(
                    _(
                        "Impossible d'ouvrir %(mois)s : le mois doit être terminé, sinon ses données "
                        'seraient incomplètes.',
                        mois=format_date(mois, format='MMMM yyyy', locale='fr_FR'),
                    )
                )
        campagnes = super().create(vals_list)
        campagnes._reporter_notes_precedentes()
        campagnes._reporter_lettre_precedente()
        return campagnes

    def write(self, vals):
        if vals.get('mois'):
            vals = dict(vals, mois=fields.Date.to_date(vals['mois']).replace(day=1))
        return super().write(vals)

    def _reporter_notes_precedentes(self):
        """Reprend les notes « à reporter, non traitées » de la campagne du
        mois précédent, comme rappel (doux, non bloquant).

        Chaîne naturellement (N -> N+1 -> N+2…) : la note copiée conserve
        `à_reporter=True` et repart `traité=False`, donc redevient elle-même
        éligible à la reprise lors de la création de la campagne suivante —
        jusqu'à ce qu'elle soit marquée traitée. Chaîne rompue (pas de
        campagne pour le mois précédent) : rien à reporter, aucune erreur."""
        Note = self.env['souscription.campagne.note']
        for campagne in self:
            mois_precedent = campagne.mois - relativedelta(months=1)
            precedente = self.search([('mois', '=', mois_precedent)], limit=1)
            if not precedente:
                continue
            a_reporter = precedente.note_ids.filtered(lambda n: n.a_reporter and not n.traite)
            for note in a_reporter:
                Note.create(
                    {
                        'campagne_id': campagne.id,
                        'texte': note.texte,
                        'a_reporter': True,
                        'traite': False,
                        'origine_note_id': note.id,
                    }
                )

    def _reporter_lettre_precedente(self):
        """Pré-remplit la lettre du mois M avec celle de M-1 à la création
        (#313, ADR 0034 « Le second détour ») — même idiome que
        `_reporter_notes_precedentes` : c'est ce report qui rend l'evergreen
        (permanences, tarif solidaire, bénévoles) viable sans retype ni
        déploiement, seules les dates changent d'un mois sur l'autre.

        Chaîne naturellement (N -> N+1 -> N+2…) : la lettre copiée redevient
        elle-même la source du report suivant. Chaîne rompue (pas de
        campagne pour le mois précédent) : rien à reporter, aucune erreur —
        même contrat que les notes.

        Ne PRÉ-remplit que : une lettre passée à la création est la volonté du·
        de la Facturiste et prime sur le report. Contrairement aux notes (des
        enfants qu'on ajoute), la lettre est un champ scalaire — la réassigner
        sans garde écraserait la valeur explicite. `is_html_empty` et non
        `not` : l'éditeur HTML envoie `<p><br></p>` pour un champ vidé."""
        for campagne in self:
            if not is_html_empty(campagne.lettre_mois):
                continue
            mois_precedent = campagne.mois - relativedelta(months=1)
            precedente = self.search([('mois', '=', mois_precedent)], limit=1)
            if precedente:
                campagne.lettre_mois = precedente.lettre_mois

    def _souscriptions_facturables(self):
        """Souscriptions concernées par la campagne : le Périmètre de
        campagne du mois (CONTEXT.md « Périmètre de campagne ») — recouvrement
        de l'intervalle de service avec `self.mois`, jamais l'instantané vivant
        `etat == 'en_service'` (#175)."""
        self.ensure_one()
        return self.env['souscription.souscription'].souscriptions_concernees(self.mois)

    def _factures_a_envoyer(self):
        """Émises mais pas parties : pas d'adresse, refus du serveur mail, ou envoi
        encore en cours. Mois en retard compris, puisque « Facturer » les émet ici.
        `is_move_sent` natif, tenu à jour par `account.move.send`."""
        self.ensure_one()
        return (
            self.env['account.move']
            .search(
                [
                    ('periode_id.mois', '<=', self.mois),
                    ('move_type', 'in', ('out_invoice', 'out_refund')),
                    ('state', '=', 'posted'),
                    ('is_move_sent', '=', False),
                    ('origine_legacy', '=', False),
                ]
            )
            .filtered(lambda f: f.periode_id.facture_id == f)
        )

    def _compute_currency_id(self):
        for campagne in self:
            campagne.currency_id = self.env.company.currency_id

    # === Le parcours ===

    def _factures_du_mois(self):
        """Factures des Périodes du mois — toutes émises (#407)."""
        self.ensure_one()
        periodes = self.env['souscription.periode'].search([('mois', '=', self.mois), ('facture_id', '!=', False)])
        return periodes.facture_id

    def _etat(self, periode):
        facture = periode.facture_id
        if periode.a_la_main and (facture or periode.facture_legacy_ref):
            return 'a_la_main'  # une Période de clôture revient dans la pile même émise (#409)
        if periode.facture_legacy_ref:
            return 'reglee'  # facturée dans l'ancien système : plus rien à faire ici
        if facture:
            if facture.payment_state in PAYEES:
                return 'reglee'
            return 'envoyee' if facture.is_move_sent else 'emise'
        if periode.a_la_main:
            # Données en retard pour tout le parc (#408) : pas un cas à traiter à la main.
            if self.donnees_attendues and set(periode.raisons.split(',')) <= SANS_CONSO:
                return 'attente'
            return 'a_la_main'
        return 'prete'

    def _periodes_par_etat(self):
        """Une recherche pour tout le mois ; factures lues par lots (prefetch)."""
        self.ensure_one()
        perimetre = self._souscriptions_facturables()
        periodes = self.env['souscription.periode'].search(
            [('mois', '=', self.mois), ('souscription_id', 'in', perimetre.ids)]
        )
        ids = defaultdict(list)
        for periode in periodes:
            ids[self._etat(periode)].append(periode.id)
        Periode = self.env['souscription.periode']
        return perimetre, periodes, {etat: Periode.browse(ids[etat]) for etat in ETATS}

    @api.depends('mois', 'lettre_mois', 'facturation_en_cours')
    def _compute_compteurs(self):
        for campagne in self:
            perimetre, periodes, etats = campagne._periodes_par_etat()
            campagne.nb_perimetre = len(perimetre)
            recues = periodes.filtered(lambda p: p.qualite != 'absente' or p.facture_id or p.facture_legacy_ref)
            campagne.nb_recues = len(recues)
            campagne.nb_pretes = len(etats['prete'])
            campagne.nb_a_la_main = len(etats['a_la_main'])
            campagne.nb_emises = len(etats['emise'])
            campagne.nb_envoyees = len(etats['envoyee'])
            campagne.nb_reglees = len(etats['reglee'])
            factures = periodes.facture_id.filtered(lambda f: f.state == 'posted')
            campagne.nb_factures_emises = len(factures)
            campagne.total_emis_ttc = sum(factures.mapped('amount_total_signed'))  # un avoir (#419) se déduit
            campagne.nb_points_sans_contrat = self.env['souscription.point.sans.contrat'].search_count(
                [('classement', 'in', ('a_classer', 'contrat_manquant'))]
            )
            campagne.et_maintenant = campagne._et_maintenant()

    def _et_maintenant(self):
        """Ce qu'il faut faire maintenant, pour quelqu'un qui n'a jamais facturé."""
        if self.facturation_en_cours:
            return _('La facturation tourne en tâche de fond. Les compteurs avancent à chaque rechargement.')
        if self.donnees_attendues or self.nb_recues < self.nb_perimetre:
            return _(
                "Les données d'Enedis arrivent chaque matin. Attendre le prochain passage, "
                'ou « Rafraîchir maintenant ».'
            )
        if self.nb_a_la_main:
            return _(
                'Traiter les périodes « À la main » : chacune dit quoi faire. Corriger, ou signer avec une '
                'explication. Les autres peuvent partir sans attendre.'
            )
        if self.nb_pretes:
            if is_html_empty(self.lettre_mois):
                return _('Écrire la lettre du mois (onglet ci-dessous), puis « Facturer le mois ».')
            return _('Tout est prêt : « Facturer le mois ».')
        if self.nb_emises:
            return _(
                "Les factures partent par mail. Celles qui restent « Émises » n'ont pas pu partir : ouvrir la liste."
            )
        return _("Le mois est facturé. Les règlements arrivent au fil de l'eau.")

    @api.depends('mois', 'filtre')
    def _compute_periode_ids(self):
        for campagne in self:
            _perimetre, periodes, etats = campagne._periodes_par_etat()
            campagne.periode_ids = periodes if campagne.filtre == 'tout' else etats[campagne.filtre]

    def _filtrer(self, filtre):
        self.ensure_one()
        self.filtre = filtre

    def action_filtrer_tout(self):
        self._filtrer('tout')

    def action_filtrer_recues(self):
        self._filtrer('tout')

    def action_filtrer_pretes(self):
        self._filtrer('prete')

    def action_filtrer_a_la_main(self):
        self._filtrer('a_la_main')

    def action_filtrer_emises(self):
        self._filtrer('emise')

    def action_filtrer_envoyees(self):
        self._filtrer('envoyee')

    def action_filtrer_reglees(self):
        self._filtrer('reglee')

    def action_voir_points_sans_contrat(self):
        return self.env['ir.actions.act_window']._for_xml_id('souscriptions_odoo.action_points_sans_contrat')

    def action_voir_factures(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Factures de %s', self.name),
            'res_model': 'account.move',
            'view_mode': 'list,form',
            'domain': [('id', 'in', self._factures_du_mois().ids)],
        }

    # --- Passage du matin (#408, PRD #403) : chaque jour, les données du mois
    # révolu arrivent seules. Les raisons de la pile sont des champs calculés
    # stockés : elles suivent d'elles-mêmes ce que les tirages écrivent. ---

    @api.model
    def _cron_passage_matin(self):
        """Chaque matin, le dernier mois révolu, ouvert s'il manque ; et tout mois
        pour lequel quelqu'un a demandé « Rafraîchir maintenant »."""
        mois = self._default_mois()
        campagnes = self.search([('mois', '=', mois)], limit=1) or self.create({'mois': mois})
        campagnes |= self.search([('passage_demande', '=', True)])
        for campagne in campagnes:
            campagne._passer_matin()
        # Les raisons sont stockées, mais certaines lisent ce qui ne déclenche rien
        # (seuils, chèques, autres contrats) : on les remet à jour chaque matin.
        Periode = self.env['souscription.periode']
        ouvertes = Periode.search([('facture_id', '=', False), ('facture_legacy_ref', '=', False)])
        resilies = self.env['souscription.souscription'].search([('etat', '=', 'resiliee')])
        (ouvertes | Periode._periodes_cloture(resilies))._recalculer_raisons()

    def _compute_donnees_attendues(self):
        """Part des Périodes du mois qui attendent encore leurs données : compteurs
        communicants incalculables, et Périodes sans aucune donnée (on ne sait pas
        encore si leur compteur communique). Les Périodes déjà émises comptent au
        dénominateur : sinon, après une première facturation, il ne resterait que
        les cas difficiles et le ratio bloquerait toute relance. Au-delà du seuil
        de la société, le mois attend."""
        Periode = self.env['souscription.periode']
        for campagne in self:
            du_mois = [
                ('mois', '=', campagne.mois),
                ('souscription_id', 'in', campagne._souscriptions_facturables().ids),
                '|',
                ('statut_communication', '=', 'communicante'),
                ('qualite', '=', 'absente'),
            ]
            total = Periode.search_count(du_mois)
            manquantes = Periode.search_count(
                du_mois
                + [('facture_id', '=', False), ('facture_legacy_ref', '=', False)]
                + [('qualite', 'in', ('incalculable', 'absente'))]
            )
            campagne.donnees_attendues = bool(total) and manquantes * 100 > total * self.env.company.seuil_incalculables

    def action_rafraichir(self):
        """Le passage du matin pour ce mois-ci, tout de suite, en tâche de fond."""
        self.passage_demande = True
        self.env.ref('souscriptions_odoo.ir_cron_passage_matin')._trigger()

    def _pull_sorties_c15_donnees(self):
        return self.env['souscription.souscription']._pull_sorties_c15_donnees()

    def _sync_f15_donnees(self):
        return self.env['souscription.refacturation']._synchroniser_depuis_electricore_donnees()

    def _passer_matin(self):
        """Sorties C15 d'abord (le périmètre du mois en dépend), puis les données
        du mois, puis les prestations F15."""
        self.ensure_one()
        try:
            # Une panne d'electricore annule tout le passage : sans les sorties, le
            # périmètre serait faux ; un flux coupé en route remplirait la pile à moitié.
            with self.env.cr.savepoint():
                # L'état Enedis des contrats d'abord : les Périodes non émises suivent leur contrat.
                self.env['souscription.souscription']._recopier_etat_enedis()
                self._pull_sorties_c15_donnees()
                # Jusqu'à l'émission seulement : ensuite le mesuré ne bouge plus que
                # par une régularisation, qui le rafraîchit elle-même.
                emises = self.env['souscription.periode'].search(
                    [('mois', '=', self.mois), '|', ('facture_id', '!=', False), ('facture_legacy_ref', '!=', False)]
                )
                cibles = self._souscriptions_facturables() - emises.souscription_id
                self.env['souscription.pull.meta.periodes.service'].pull(cibles, self.mois)
                self._sync_f15_donnees()
        except OperationalError:
            raise  # base perdue ou conflit d'accès : le cron reprendra
        except Exception as exc:
            if not isinstance(exc, UserError):
                _logger.exception('Passage du matin de %s : échec.', self.name)
            self.write(
                {
                    'passage_erreur': f'{format_datetime(self.env, fields.Datetime.now())} : {exc}',
                    'passage_demande': False,
                }
            )
            return
        self.write({'passage_reussi_le': fields.Datetime.now(), 'passage_erreur': False, 'passage_demande': False})

    # === Relevés à commander (M023) ===

    @api.depends('mois', 'releves_commandes_le')
    def _compute_releves_consigne(self):
        aujourd_hui = fields.Date.context_today(self)
        for campagne in self:
            if not campagne.mois:
                campagne.releves_consigne = False
                continue
            des_le = campagne._commande_possible_le()
            if campagne.releves_commandes_le:
                campagne.releves_consigne = _(
                    'Relevés commandés le %(jour)s.', jour=format_date(campagne.releves_commandes_le, locale='fr_FR')
                )
            elif aujourd_hui < des_le:
                campagne.releves_consigne = _(
                    'Relevés : trop tôt, à commander sur SGE à partir du %(jour)s.',
                    jour=format_date(des_le, locale='fr_FR'),
                )
            else:
                campagne.releves_consigne = _(
                    'Relevés à commander : déposer la demande M023 du périmètre sur SGE, puis « Relevés commandés ».'
                )

    def _commande_possible_le(self):
        self.ensure_one()
        return self.mois + relativedelta(months=1, day=self.env.company.jour_commande_m023)

    def action_releves_commandes(self):
        for campagne in self:
            if fields.Date.context_today(campagne) < campagne._commande_possible_le():
                raise UserError(
                    _(
                        'Trop tôt : les relevés de %(mois)s se commandent à partir du %(jour)s.',
                        mois=campagne.name,
                        jour=format_date(campagne._commande_possible_le(), locale='fr_FR'),
                    )
                )
        self.write(
            {'releves_commandes_le': fields.Date.context_today(self), 'releves_commandes_par_id': self.env.user.id}
        )

    def action_releves_annuler(self):
        self.write({'releves_commandes_le': False, 'releves_commandes_par_id': False})

    # === Facturer le mois (#407, #409) ===

    # Contrats traités par appel du cron, qui rappelle tant qu'il reste du travail
    # (~10 appels par exécution au moins, ADR 0035). Réglage de performance.
    _TAILLE_PAQUET = 50

    def _souscriptions_a_facturer(self):
        """Contrats qui ont au moins une Période à facturer, jusqu'au mois compris :
        les retards se rattrapent ici (`souscription._facturer`)."""
        self.ensure_one()
        Periode = self.env['souscription.periode']
        periodes = Periode.search(self.env['souscription.souscription']._domaine_periodes_a_facturer(self.mois))
        return periodes.souscription_id.filtered(lambda s: s.active and s.ref_situation_contractuelle)

    def action_facturer_mois(self):
        """« Facturer le mois » : d'abord le récapitulatif."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Facturer %s', self.name),
            'res_model': 'souscription.facturer.mois',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_campagne_id': self.id},
        }

    def action_facturer(self):
        """Lance la facturation du mois et rend la main aussitôt.

        Vaut aussi relance : les échecs précédents ont droit à un nouvel essai, les
        factures émises mais pas parties repartent en file d'envoi. Ce qui est déjà
        émis ou envoyé n'est jamais refait."""
        self.ensure_one()
        if self.donnees_attendues:
            raise UserError(
                _(
                    "Les données d'Enedis ne sont pas encore arrivées pour une bonne part des compteurs communicants. "
                    'Attendre le prochain passage, ou « Rafraîchir maintenant ».'
                )
            )
        # Sans droit de facturer, chaque contrat échouerait : le dire tout de suite.
        self.env['account.move'].check_access('create')
        self.env['souscription.periode'].search(
            [('echec_facturation', '!=', False), ('mois', '<=', self.mois)]
        ).echec_facturation = False
        self._factures_a_envoyer()._demander_envoi()
        self.write({'facturation_en_cours': True, 'facturation_par_id': self.env.user.id})
        self.env.ref('souscriptions_odoo.ir_cron_facturer_mois')._trigger()

    @api.model
    def _cron_facturer(self):
        """Un paquet par mois en cours, au nom de la personne qui a cliqué ;
        `ir.cron` rappelle tant qu'il en reste."""
        for campagne in self.search([('facturation_en_cours', '=', True)]):
            campagne.with_user(campagne.facturation_par_id or self.env.user)._passer_facturation()
        self.env['ir.cron']._commit_progress(remaining=self.search_count([('facturation_en_cours', '=', True)]))

    def _passer_facturation(self):
        """Facture un paquet de contrats, chacun commité à part : une interruption
        ne perd que le contrat en cours, et il n'en reste rien. Chaque contrat tenté
        quitte la liste — facturé, ou dans la pile « À la main » avec son erreur —,
        donc le travail se termine toujours. Les contrats sortis se soldent ensuite."""
        contrats = self._souscriptions_a_facturer()
        self.env['ir.cron']._commit_progress(remaining=len(contrats))
        for contrat in contrats[: self._TAILLE_PAQUET]:
            contrat._facturer(self.mois)
            self.env['ir.cron']._commit_progress(1)
        if len(contrats) > self._TAILLE_PAQUET:
            return
        clotures, erreurs = self._passer_clotures()
        echecs = self.env['souscription.periode'].search_count(
            [('echec_facturation', '!=', False), ('mois', '<=', self.mois)]
        )
        self._terminer_facturation(
            [
                _('Émises : %s', len(self._factures_du_mois())),
                _('Échecs (pile « À la main ») : %s', echecs),
                _('Clôtures soldées : %s', clotures),
            ],
            erreurs=erreurs,
            alerte=bool(echecs or erreurs),
        )

    def _passer_clotures(self):
        """Solde chaque contrat « en attente de clôture », tous mois confondus : une
        clôture pas encore prête ressort au passage suivant. Un essai par contrat,
        commité un par un ; une erreur n'annule que le sien."""
        souscriptions = self.env['souscription.souscription'].search([('etat', '=', 'en_attente_cloture')])
        self.env['ir.cron']._commit_progress(remaining=len(souscriptions))
        emises, erreurs = 0, []
        for souscription in souscriptions:
            try:
                with self.env.cr.savepoint():
                    if souscription._regulariser_cloture():
                        emises += 1
            except OperationalError:
                raise
            except Exception as exc:
                _logger.warning('Clôture de %s : échec.', souscription.name, exc_info=True)
                erreurs.append((f'{souscription.name} : {exc}', souscription._name, souscription.id))
                # La clôture ratée rejoint la pile, sur sa Période de clôture.
                souscription._periode_cloture().echec_facturation = _('Clôture : %s', exc)
            self.env['ir.cron']._commit_progress(1)
        return emises, erreurs

    def _terminer_facturation(self, comptes, erreurs=None, alerte=False):
        """L'intention retombe ; le récapitulatif va au journal du mois et en
        notification chez la personne qui a cliqué."""
        self.ensure_one()
        self.facturation_en_cours = False
        titre = _('Facturer le mois')
        self._poster_recap_journal(titre, comptes, erreurs=erreurs)
        self.env['bus.bus']._sendone(
            self.env.user.partner_id,
            'simple_notification',
            {
                'title': titre,
                'message': ' · '.join(comptes),
                'type': 'warning' if alerte else 'success',
                'sticky': alerte,
            },
        )

    def _poster_recap_journal(self, titre, comptes, erreurs=None):
        """Note interne au journal du mois, signée par l'utilisateur courant (la
        personne qui a cliqué, jamais l'utilisateur technique du cron). Un lien par
        erreur vers l'enregistrement fautif."""
        self.ensure_one()
        puces = Markup('').join(Markup('<li>%s</li>') % escape(str(compte)) for compte in comptes)
        corps = Markup('<p><strong>%s</strong></p><ul>%s</ul>') % (escape(str(titre)), puces)
        if erreurs:
            puces_erreurs = Markup('').join(
                Markup('<li>%s</li>')
                % (
                    self.env[res_model].browse(res_id)._get_html_link(title=str(label))
                    if res_model and res_id
                    else escape(str(label))
                )
                for label, res_model, res_id in erreurs
            )
            corps += Markup('<p><strong>%s</strong></p><ul>%s</ul>') % (escape(str(_('Erreurs'))), puces_erreurs)
        self.message_post(body=corps)


class SouscriptionFacturerMois(models.TransientModel):
    """Le récapitulatif avant de facturer le mois (#409)."""

    _name = 'souscription.facturer.mois'
    _description = 'Facturer le mois : récapitulatif'

    campagne_id = fields.Many2one('souscription.campagne.facturation', required=True, ondelete='cascade')
    currency_id = fields.Many2one(related='campagne_id.currency_id')
    nb_pretes = fields.Integer(string='Factures à émettre', compute='_compute_recap')
    montant_prevu = fields.Monetary(string='Montant prévu HT', compute='_compute_recap')
    montant_precedent = fields.Monetary(string='Mois précédent HT', compute='_compute_recap')
    ecart_precedent = fields.Monetary(string='Écart avec le mois précédent', compute='_compute_recap')
    nb_a_la_main = fields.Integer(string='Restent à la main', compute='_compute_recap')
    lettre_ecrite = fields.Boolean(string='Lettre du mois écrite', compute='_compute_recap')

    @api.depends('campagne_id')
    def _compute_recap(self):
        for recap in self:
            campagne = recap.campagne_id
            _perimetre, _periodes, etats = campagne._periodes_par_etat()
            # Ce qui partira vraiment : le mois et les retards, des contrats facturables.
            contrats = campagne._souscriptions_a_facturer()
            domaine = self.env['souscription.souscription']._domaine_periodes_a_facturer(campagne.mois)
            partiront = self.env['souscription.periode'].search(domaine + [('souscription_id', 'in', contrats.ids)])
            recap.nb_pretes = len(partiront)
            recap.montant_prevu = sum(partiront.mapped('montant_prevu'))
            recap.nb_a_la_main = len(etats['a_la_main'])
            recap.lettre_ecrite = not is_html_empty(campagne.lettre_mois)
            precedent = self.env['souscription.periode'].search(
                [('mois', '=', campagne.mois - relativedelta(months=1)), ('facture_id', '!=', False)]
            )
            emises = precedent.facture_id.filtered(lambda f: f.state == 'posted')
            recap.montant_precedent = sum(emises.mapped('amount_untaxed_signed'))
            recap.ecart_precedent = recap.montant_prevu - recap.montant_precedent

    def action_confirmer(self):
        self.campagne_id.action_facturer()
        return {'type': 'ir.actions.act_window_close'}


class SouscriptionCampagneNote(models.Model):
    """Note de campagne (#159, ADR 0025) : modèle dédié, pas le chatter — le
    chatter ne sait ni flaguer « à reporter » ni se chaîner d'un mois à
    l'autre. Une note « à reporter » non traitée renaît comme **rappel
    repris** (rappel doux, non bloquant) dans la campagne suivante tant
    qu'elle reste non traitée (chaînage N→N+1→N+2…, cf.
    `SouscriptionCampagneFacturation._reporter_notes_precedentes`).
    """

    _name = 'souscription.campagne.note'
    _description = 'Note de campagne de facturation'
    _order = 'id'

    campagne_id = fields.Many2one(
        'souscription.campagne.facturation', required=True, ondelete='cascade', string='Campagne'
    )
    texte = fields.Text(required=True, string='Note')
    a_reporter = fields.Boolean(string='À reporter')
    traite = fields.Boolean(string='Traité')

    # Prérequis repris (#159) : pointeur vers la note du mois précédent dont
    # celle-ci est la reprise — truthy = rappel doux à mettre en avant côté
    # vue. Rappel seulement : rien ne lit note_ids/reprise pour bloquer.
    origine_note_id = fields.Many2one(
        'souscription.campagne.note', string='Reprise de', readonly=True, ondelete='set null'
    )
    reprise = fields.Boolean(string='Prérequis repris', compute='_compute_reprise', store=True)

    @api.depends('origine_note_id')
    def _compute_reprise(self):
        for note in self:
            note.reprise = bool(note.origine_note_id)
