"""Campagne de facturation (#153/#156, ADR 0025) : tableau de bord mensuel du·de
la *Facturiste* — matrice à prérequis (DAG-rollup) au-dessus d'états qui vivent
ailleurs (périodes, factures, refacturations). 0 champ de vérification ajouté sur
`souscription.periode`/`souscription.refacturation` (ADR 0025 §2) : le seul état
vraiment persisté ici est la validation des portes manuelles (et les notes
reportées, #159) — tout le reste est dérivé à la volée depuis les données
existantes (#157).

Le catalogue `ETAPES_CAMPAGNE` est l'**interface complète du DAG** (#342, ADR
0036 décision 9 — le « grand A ») : chaque entrée déclare tout ce qu'est son
étape en clés plates, méthodes nommées par chaîne (résolues par `getattr`), clé
absente = défaut — le moteur ci-dessous est générique, zéro branche
`if self.code == ...`. Les six tables satellites que cette tranche absorbe :
cible de statut (`cible_statut`), action du bouton (`action`), cible du
drill-down (`drill_down`), travail de fond (`passage`), et le fait que
« Préparer les prélèvements » lise un reste-à-faire qui n'est pas la
cumulative-amont (`reste_a_faire`). Le test structurel (`tests/
test_campagne_catalogue.py`) verrouille ce contrat : prérequis existants, ordre
topologique, méthodes présentes, clés inconnues refusées.
"""

import logging
import time

from babel.dates import format_date
from dateutil.relativedelta import relativedelta
from markupsafe import Markup, escape
from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_datetime, is_html_empty
from psycopg2 import OperationalError

from .souscription_periode_pile import SANS_CONSO

_logger = logging.getLogger(__name__)

# Catalogue des étapes (#156, ADR 0025 §1 ; #342, ADR 0036 décision 9) : le DAG
# est déclaré en code, pas de modèle de configuration ni de moteur de workflow.
# L'ordre d'insertion EST un ordre topologique valide (chaque étape apparaît
# après tous ses prérequis) — sert à la fois de source de vérité du DAG et
# d'ordre d'affichage/seed.
#
# type d'étape :
#  - 'porte'  : validation manuelle (case à cocher, validé_par/validé_le persistés) ;
#  - 'derive' : signal dérivé des données (#157) — un reste-à-faire existe,
#               l'étape est faite quand il vaut 0 ;
#  - 'action' : étape déclenchée par bouton (#158) sans backlog mensuel
#               dérivable — le pull F15 tire TOUT (pas de fenêtre temporelle,
#               ADR 0009 §2), donc pas de reste-à-faire mensuel. Elle est
#               « faite » dès qu'elle a été demandée sans erreur pour la
#               campagne (champ `demande` persisté, posé par action_executer) :
#               c'est ce qui lui permet de gater sa vérif au même titre que le
#               pull des périodes. Revirement assumé du PRD #153 (« validation
#               manuelle ») décidé au rebase de cette branche : la demande
#               suffit, plus de coche (#163 est remplacé).
#
# phase (#342, ADR 0036 décision 14) : tirer / verifier / facturer / solder —
# lue telle quelle par le champ compute stocké `souscription.campagne.etape.
# phase` (même idiome que `type_etape`). Aucune vue modifiée dans cette
# tranche (#344 s'en chargera).
#
# gate (#342, ADR 0036 décision 11) : dureté de la porte que l'action de
# l'étape fait respecter — 'dure' (l'action lève `UserError` via
# `_verifier_gate` tant que `etat_prerequis != 'prete'`) ou absente (« douce » :
# l'action s'exécute même si un prérequis n'est pas satisfait — auto-
# cicatrisation, jamais un verrou pour l'humain). Statu quo comportemental,
# déclaré ici avec le pourquoi par entrée plutôt que du folklore lisible
# seulement en cherchant les appels à `_verifier_gate` dans le corps du
# moteur.
#
# cible_statut : pour une étape 'derive', le statut de `_STATUTS_ORDONNES`
# qu'une souscription doit avoir atteint pour compter « faite » — lu par
# `_reste_a_faire` (#157). reste_a_faire : nom d'une méthode de la Campagne
# qui rend directement le recordset reste-à-faire, pour les étapes dont le
# signal n'est pas la cumulative-amont des statuts (« Préparer les
# prélèvements », #186).
#
# action : nom de la méthode de la Campagne que le bouton générique
# (`action_executer`) délègue. Absent sur les portes (validées via la case
# `valide`, jamais un bouton).
#
# drill_down : nom d'une méthode de la ligne d'étape qui construit l'action
# « Voir » ; absente = dispatch par défaut (reste-à-faire souscriptions pour
# une étape 'derive', périmètre facturable sinon).
#
# passage : présente seulement sur les étapes en tâche de fond (#407, ADR 0035
# amendé) : nom de la méthode de la Campagne que le cron rappelle tant que
# l'étape est `en_cours`, au nom de la personne qui a cliqué.
#
# amorcage (#342, ADR 0036 décisions 3-4 et 9) : nom de la méthode-données du
# pull, portée par la Campagne — présence de la clé = étape machine-runnable.
# Consommée par la tranche suivante (#343, l'automate d'amorçage à la
# création) ; cette tranche ne fait que la déclarer.
#
# Les deux « vrais pulls » (méta-périodes + F15) gatent chacun leur porte de
# vérif. Les relevés d'index NE sont PAS une étape : ils arrivent avec le pull
# des périodes (enfants souscription.releve, cf. _amorcer_depuis_meta).
#
# « Pull sorties C15 » et « Régulariser les clôtures » (#248, ADR 0031
# décision 4) : câblent l'ordre de campagne de la clôture — pull des sorties
# -> date_fin -> périmètre -> pull des méta-périodes -> mensuelles -> réguls
# de clôture. `pull_sorties_c15` devient la troisième racine du DAG (aucun
# prérequis, comme sync F15 : tire tout, auto-cicatrisant, ADR 0031 décision
# 1) ; `pull_meta_periodes` en dépend désormais — le prérequis documente
# l'ordre voulu (`date_fin` doit être à jour avant que le périmètre du mois
# soit tiré) mais n'est PAS un verrou dur (gate douce, même idiome que les
# autres pulls-racines : l'auto-cicatrisation du pull des sorties absorbe un
# passage dans le désordre).
ETAPES_CAMPAGNE = {
    'pull_sorties_c15': {
        'label': 'Pull sorties C15',
        'type': 'action',
        'prerequis': (),
        'phase': 'tirer',
        # gate absente = douce : aucun prérequis de toute façon (racine).
        'action': 'action_pull_sorties_c15',
        'amorcage': '_pull_sorties_c15_donnees',
    },
    'pull_meta_periodes': {
        'label': 'Pull méta-périodes',
        'type': 'derive',
        'prerequis': ('pull_sorties_c15',),
        'phase': 'tirer',
        # gate absente = douce (auto-cicatrisation, ADR 0031 décision 1) : un
        # passage dans le désordre se rattrape au pull suivant, jamais bloqué
        # pour l'humain.
        'cible_statut': 'a_facturer',
        'action': 'action_pull_meta_periodes',
        'amorcage': '_pull_meta_periodes_donnees',
    },
    'sync_f15': {
        'label': 'Sync F15',
        'type': 'action',
        'prerequis': (),
        'phase': 'tirer',
        # gate absente = douce : aucun prérequis (racine indépendante).
        'action': 'action_sync_f15',
        'amorcage': '_sync_f15_donnees',
    },
    'verif_periodes': {
        'label': 'Vérif périodes',
        'type': 'porte',
        'prerequis': ('pull_meta_periodes',),
        'phase': 'verifier',
        'drill_down': '_drill_down_periodes_du_mois',
    },
    'verif_refacturations': {
        'label': 'Vérif refacturations',
        'type': 'porte',
        'prerequis': ('sync_f15',),
        'phase': 'verifier',
        'drill_down': '_drill_down_ecran_refacturations',
    },
    # Porte manuelle, TROISIÈME racine du DAG — aucun prérequis, comme
    # `pull_sorties_c15`/`sync_f15` (#314, ADR 0034 amendée « Le marketing
    # gate la facturation, délibérément »). Le type est dicté par le
    # catalogue d'étapes : `derive` là où un signal existe dans les données,
    # `porte` là où il manque — une lettre VIDE est ambiguë (« pas encore
    # écrite » vs « rien à dire ce mois-ci » sont indiscernables, aucun
    # signal dérivable). En `derive`, un mois sans lettre ne serait jamais
    # « fait » et bloquerait l'envoi À VIE — la porte valide une DÉCISION,
    # pas une écriture : la valider avec une lettre vide (`campagne.
    # lettre_mois` falsy) est parfaitement légitime, aucune garde ne le
    # lie. Racine sans prérequis parce que l'éditorial ne dépend d'aucune
    # donnée de facturation.
    'mot_du_mois': {
        'label': 'Mot du mois',
        'type': 'porte',
        'prerequis': (),
        'phase': 'facturer',
    },
    # UNE étape (#407) : créer, émettre et envoyer, contrat par contrat, en tâche
    # de fond. Gate dure : émettre gèle définitivement et le mail part avec le mot du
    # mois, donc les trois portes d'abord. « Fait » = tout le périmètre est émis. Une
    # facture émise mais pas partie (adresse absente, refus du serveur) ne retient
    # pas le mois : elle se compte dans la tuile « À envoyer », relancer l'étape la
    # renvoie.
    'facturer': {
        'label': 'Facturer',
        'type': 'derive',
        'prerequis': ('verif_periodes', 'verif_refacturations', 'mot_du_mois'),
        'phase': 'facturer',
        'gate': 'dure',
        'cible_statut': 'emise',
        'action': 'action_facturer',
        'passage': '_passer_facturation',
        'drill_down': '_drill_down_factures_du_mois',
    },
    'regulariser_clotures': {
        'label': 'Régulariser les clôtures',
        'type': 'action',
        'prerequis': ('facturer',),
        'phase': 'solder',
        # gate absente = douce (#342, ADR 0036 décision 11) : le garde-fou
        # par unité (une clôture pas encore facturée est ignorée ce passage,
        # cf. souscription._regulariser_cloture) est plus fin que l'arête — la
        # durcir bloquerait les clôtures saines sur un échec d'émission
        # tiers.
        'action': 'action_regulariser_clotures',
        'passage': '_passer_clotures',
    },
    'preparer_prelevements': {
        'label': 'Préparer les prélèvements',
        'type': 'action',
        'prerequis': ('facturer',),
        'phase': 'solder',
        # gate dure (#342, ADR 0036 décision 11) : protège d'un batch SEPA
        # incomplet lancé avant que les factures du mois ne soient toutes
        # émises.
        'gate': 'dure',
        'reste_a_faire': '_factures_prelevement_dues_du_mois',
        'action': 'action_preparer_prelevements',
    },
}

# Clés reconnues du catalogue (#342, ADR 0036 décision 12) : toute clé absente
# de cet ensemble est un typo silencieux qui bloquerait une étape à vie sans
# jamais lever — le test structurel (tests/test_campagne_catalogue.py) refuse
# toute entrée qui en porte une autre.
CLES_CATALOGUE_CONNUES = frozenset(
    {
        'label',
        'type',
        'prerequis',
        'phase',
        'gate',
        'cible_statut',
        'reste_a_faire',
        'action',
        'drill_down',
        'passage',
        'amorcage',
    }
)

# Étapes machine-runnable (#343, ADR 0036 décisions 3-4) : les trois pulls,
# dans l'ordre du catalogue (topologique) — l'ordre d'itération EST l'ordre
# de la passe séquentielle de l'automate (pull sorties C15 avant pull
# méta-périodes, cf. le prérequis douce qui les relie).
CODES_AMORCAGE = tuple(code for code, info in ETAPES_CAMPAGNE.items() if 'amorcage' in info)


class SouscriptionCampagneFacturation(models.Model):
    """Campagne de facturation (`souscription.campagne.facturation`, ADR 0025).

    Un enregistrement par mois : orchestre les étapes de la facturation du mois
    sous forme de matrice à prérequis (CONTEXT.md « Campagne de facturation »).
    Créée par un bouton manuel (pas de cron) ; l'historique est simplement la
    liste des campagnes, triée mois décroissant (`_order`).
    """

    _name = 'souscription.campagne.facturation'
    _description = 'Campagne de facturation'
    _order = 'mois desc'
    # Journal de campagne (#366) : `mail.thread` SEUL, jamais
    # `mail.activity.mixin` (pas d'activités planifiées sur la Campagne).
    # Les notes de campagne (#159, `souscription.campagne.note`) restent le
    # modèle dédié pour « à reporter »/chaînage — le chatter ne sait faire
    # ni l'un ni l'autre, il ne fait que recevoir le récapitulatif de
    # chaque fin de passe (cf. `_poster_recap_journal`).
    _inherit = ['mail.thread']

    name = fields.Char(string='Nom', compute='_compute_name', store=True)

    # Même type que souscription.periode.mois (Date, snapshotté au 1er du mois,
    # ADR 0020 §2) pour que le rapprochement (campagne, période) se fasse par
    # égalité directe, sans conversion (#157).
    mois = fields.Date(
        string='Mois',
        required=True,
        default=lambda self: self._default_mois(),
        help="Mois facturé — n'importe quelle date du mois convient, seuls l'année et le mois comptent.",
    )

    etape_ids = fields.One2many('souscription.campagne.etape', 'campagne_id', string='Étapes')

    # Vue en phases (#374, corrige #344) : quatre one2many, un par phase, le
    # domain est posé ICI en Python — le seul endroit où un domain filtre
    # réellement les lignes affichées d'un one2many (un `domain` XML sur le
    # `<field>` ne fait que contraindre la sélection, jamais l'affichage).
    # Partitionnent `etape_ids` (union complète, zéro recouvrement).
    etape_tirer_ids = fields.One2many(
        'souscription.campagne.etape', 'campagne_id', domain=[('phase', '=', 'tirer')], string='Étapes — Tirer'
    )
    etape_verifier_ids = fields.One2many(
        'souscription.campagne.etape', 'campagne_id', domain=[('phase', '=', 'verifier')], string='Étapes — Vérifier'
    )
    etape_facturer_ids = fields.One2many(
        'souscription.campagne.etape', 'campagne_id', domain=[('phase', '=', 'facturer')], string='Étapes — Facturer'
    )
    etape_solder_ids = fields.One2many(
        'souscription.campagne.etape', 'campagne_id', domain=[('phase', '=', 'solder')], string='Étapes — Solder'
    )

    note_ids = fields.One2many('souscription.campagne.note', 'campagne_id', string='Notes')

    # Lettre du mois (#313, ADR 0034) : TOUT l'éditorial du mail de facture —
    # dates du mois, evergreen (tarif solidaire, permanences, bénévoles),
    # rappels — jamais un encart. Reportée depuis la campagne précédente à la
    # création (_reporter_lettre_precedente, même idiome que les notes) : la
    # facture TIRE cette lettre via son propre mois (account.move,
    # _compute_lettre_du_mois) — la campagne ne pousse rien.
    lettre_mois = fields.Html(string='Lettre du mois')

    # Décompte des factures émises du mois (#157) : dérivé, non stocké — cf.
    # _factures_du_mois().
    nb_factures_emises = fields.Integer(string='Factures émises', compute='_compute_stats_bandeau')

    # --- Bandeau de stats natif (#301) : buckets EXACTS du statut de
    # facturation par souscription — Périmètre = somme des buckets, une
    # souscription dans EXACTEMENT un bucket (cf. _souscriptions_par_bucket),
    # à l'inverse du reste-à-faire CUMULATIF amont de la matrice des étapes
    # (#157, _reste_a_faire), qui garde sa sémantique propre et n'est pas
    # touché ici. Tout dérivé, store=False (esprit ADR 0025). ---
    currency_id = fields.Many2one('res.currency', string='Devise', compute='_compute_currency_id')
    nb_perimetre = fields.Integer(string='Périmètre', compute='_compute_stats_bandeau')
    nb_a_tirer = fields.Integer(string='À tirer', compute='_compute_stats_bandeau')
    nb_a_facturer = fields.Integer(string='À facturer', compute='_compute_stats_bandeau')
    nb_a_la_main = fields.Integer(string='À la main', compute='_compute_stats_bandeau')
    nb_emises_bucket = fields.Integer(string='Émises', compute='_compute_stats_bandeau')
    nb_a_envoyer = fields.Integer(string='À envoyer', compute='_compute_stats_bandeau')
    total_emis_ttc = fields.Monetary(
        string='Total émis TTC', compute='_compute_stats_bandeau', currency_field='currency_id'
    )

    donnees_attendues = fields.Boolean(
        string='Données pas encore arrivées',
        compute='_compute_donnees_attendues',
        help='Trop de compteurs communicants sans consommation calculable : le mois attend ses données.',
    )
    passage_reussi_le = fields.Datetime(string='Données à jour le', readonly=True, copy=False)
    passage_erreur = fields.Text(string='Dernier passage en échec', readonly=True, copy=False)

    # Colonne « Étapes faites (X/Y) » de la liste des campagnes (#301) :
    # lecture de l'historique sans ouvrir chaque mois — Char plutôt que deux
    # Integer, plus simple à afficher tel quel dans la liste.
    etapes_faites = fields.Char(string='Étapes faites', compute='_compute_etapes_faites')

    _unique_mois = models.Constraint(
        'UNIQUE(mois)',
        'Une campagne de facturation existe déjà pour ce mois.',
    )

    @api.model
    def _default_mois(self):
        """1er du mois précédent (on ferme le mois qui vient de s'écouler)."""
        premier_mois_courant = fields.Date.context_today(self).replace(day=1)
        return premier_mois_courant - relativedelta(months=1)

    @api.depends('mois')
    def _compute_name(self):
        for campagne in self:
            campagne.name = (
                format_date(campagne.mois, format='MMMM yyyy', locale='fr_FR').capitalize() if campagne.mois else ''
            )

    @api.model_create_multi
    def create(self, vals_list):
        # Garde « mois révolu » (#343, ADR 0036 décisions 2-3) : l'invariant
        # qui rend l'amorçage automatique sûr — un mois pas encore terminé
        # tirerait un périmètre et des relevés incomplets. Vérifiée AVANT
        # tout `super().create()` (aucune ligne n'existe encore, aucun
        # réseau) : la création reste instantanée, la garde ne fait que lire
        # l'horloge.
        premier_mois_courant = fields.Date.context_today(self).replace(day=1)
        for vals in vals_list:
            if vals.get('mois'):
                vals['mois'] = fields.Date.to_date(vals['mois']).replace(day=1)
                mois = vals['mois']
            else:
                mois = self._default_mois()
            if mois >= premier_mois_courant:
                raise UserError(
                    _(
                        'Impossible de créer une campagne pour %(mois)s : le mois doit être strictement '
                        "révolu — sinon la campagne, qui s'amorce seule à sa création, tirerait un "
                        'périmètre et des relevés incomplets (ADR 0036).',
                        mois=format_date(mois, format='MMMM yyyy', locale='fr_FR'),
                    )
                )
        campagnes = super().create(vals_list)
        campagnes._seed_etapes()
        campagnes._reporter_notes_precedentes()
        campagnes._reporter_lettre_precedente()
        campagnes._declencher_amorcage()
        return campagnes

    def _declencher_amorcage(self):
        """Déclenche le cron d'amorçage dédié (#343, ADR 0036 décision 3) —
        `_trigger()` ne fait que planifier une exécution proche (ligne
        `ir.cron.trigger`), aucun appel réseau : la création reste
        instantanée. Le cron (`_cron_amorcer`) se charge lui-même de
        retrouver quoi amorcer — aucun identifiant de campagne à lui
        transmettre."""
        if self:
            self.env.ref('souscriptions_odoo.ir_cron_amorcage_campagne')._trigger()

    def write(self, vals):
        if vals.get('mois'):
            vals = dict(vals, mois=fields.Date.to_date(vals['mois']).replace(day=1))
        return super().write(vals)

    def _seed_etapes(self):
        """Amorce les étapes du catalogue à la création (#156) : une ligne
        d'état par étape du DAG, dans l'ordre du catalogue (ordre topologique)."""
        Etape = self.env['souscription.campagne.etape']
        for campagne in self:
            Etape.create(
                [
                    {'campagne_id': campagne.id, 'code': code, 'sequence': (i + 1) * 10}
                    for i, code in enumerate(ETAPES_CAMPAGNE)
                ]
            )

    # --- Notes reportées (#159) : rappel doux, jamais bloquant — aucune étape
    # ne lit note_ids, donc une note ne peut jamais gater le DAG. ---

    def _reporter_notes_precedentes(self):
        """Reprend les notes « à reporter, non traitées » de la campagne du
        mois précédent, comme prérequis repris (rappel doux, non bloquant).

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

    # --- Signaux dérivés (#157) : 0 champ ajouté sur souscription.souscription.
    # Statut de facturation par (souscription, mois de la campagne) et
    # compteurs reste-à-faire, tous recalculés à la volée depuis
    # souscription.periode / account.move (ADR 0025 §2). ---

    def _souscriptions_facturables(self):
        """Souscriptions concernées par la campagne : le Périmètre de
        campagne du mois (CONTEXT.md « Périmètre de campagne ») — recouvrement
        de l'intervalle de service avec `self.mois`, jamais l'instantané vivant
        `etat == 'en_service'` (#175)."""
        self.ensure_one()
        return self.env['souscription.souscription'].souscriptions_concernees(self.mois)

    def _statut_facturation(self, souscription):
        """Statut de facturation dérivé de `(souscription, mois de la
        campagne)` — à tirer / à facturer / émise (#157). Aucun
        champ stocké : rejoué à chaque appel depuis
        `souscription.periode.mois`/`facture_id`.
        """
        self.ensure_one()
        periode = self.env['souscription.periode'].search(
            [
                ('souscription_id', '=', souscription.id),
                ('mois', '=', self.mois),
            ],
            limit=1,
        )
        if not periode:
            return 'a_tirer'
        # Période d'ouverture (#107, ADR 0023 décision 3) : facture legacy déjà
        # créée ET émise dans l'ancien système (Odoo 17), sans account.move ici
        # (`facture_id` restera vide, ADR 0004). Statut terminal — sinon elle
        # reste comptée « à facturer » à vie (#284).
        if periode.facture_legacy_ref:
            return 'emise'
        # Hors du cycle (#405) : ni reste-à-faire, ni obstacle pour les autres.
        if periode.a_la_main:
            # Données en retard pour tout le parc (#408) : pas un cas à traiter à la main.
            if self.donnees_attendues and set(periode.raisons.split(',')) <= SANS_CONSO:
                return 'a_tirer'
            return 'a_la_main'
        return 'emise' if periode.facture_id else 'a_facturer'

    # Statuts de facturation, dans l'ordre du cycle (#157). Le reste-à-faire
    # d'une étape dérivée = toutes les souscriptions pas encore parvenues au
    # statut *cible* de l'étape (cumulatif amont), pas seulement celles dans le
    # bucket juste avant : sinon une étape aval lit « fait » (reste 0) tant que
    # rien n'a atteint sa file.
    _STATUTS_ORDONNES = ('a_tirer', 'a_facturer', 'emise')

    def _reste_a_faire(self, code):
        """Souscriptions restantes pour l'étape dérivée `code` (#157) — toutes
        celles pas encore parvenues au statut cible de l'étape (`cible_statut`
        du catalogue, #342 — remplace l'ancienne table satellite
        `_CIBLE_PAR_ETAPE_DERIVEE`). Feed aussi bien le compteur affiché
        (`nb_reste_a_faire`) que le drill-down.

        ponytail: une requête par souscription facturable (échelle facturiste —
        dizaines/centaines, pas un flux temps réel) ; upgrade en une seule
        requête SQL groupée si ça devient lent un jour."""
        self.ensure_one()
        cible = ETAPES_CAMPAGNE.get(code, {}).get('cible_statut')
        if not cible:
            return self.env['souscription.souscription']
        pas_encore = set(self._STATUTS_ORDONNES[: self._STATUTS_ORDONNES.index(cible)])
        cibles = self._souscriptions_facturables()
        return cibles.filtered(lambda s: self._statut_facturation(s) in pas_encore)

    def _factures_du_mois(self):
        """Factures des périodes du mois de la campagne — toutes émises (#407)."""
        self.ensure_one()
        periodes = self.env['souscription.periode'].search([('mois', '=', self.mois), ('facture_id', '!=', False)])
        return periodes.facture_id

    @api.depends('mois')
    def _compute_currency_id(self):
        for campagne in self:
            campagne.currency_id = self.env.company.currency_id

    @api.depends('etape_ids.fait')
    def _compute_etapes_faites(self):
        for campagne in self:
            total = len(campagne.etape_ids)
            faites = len(campagne.etape_ids.filtered('fait'))
            campagne.etapes_faites = f'{faites}/{total}'

    def _souscriptions_par_bucket(self):
        """Partitionne le Périmètre de campagne en buckets EXACTS du statut de
        facturation (#301) — une souscription dans exactement un bucket,
        contrairement au reste-à-faire cumulatif (#157, `_reste_a_faire`).

        ponytail: une requête par souscription facturable, même échelle que
        `_reste_a_faire` — upgrade en une seule requête groupée si ça devient
        lent un jour."""
        self.ensure_one()
        buckets = {statut: self.env['souscription.souscription'] for statut in (*self._STATUTS_ORDONNES, 'a_la_main')}
        for souscription in self._souscriptions_facturables():
            buckets[self._statut_facturation(souscription)] |= souscription
        return buckets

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

    @api.depends('mois')
    def _compute_stats_bandeau(self):
        for campagne in self:
            buckets = campagne._souscriptions_par_bucket()
            campagne.nb_a_tirer = len(buckets['a_tirer'])
            campagne.nb_a_facturer = len(buckets['a_facturer'])
            campagne.nb_a_la_main = len(buckets['a_la_main'])
            campagne.nb_emises_bucket = len(buckets['emise'])
            campagne.nb_perimetre = sum(len(bucket) for bucket in buckets.values())
            campagne.nb_a_envoyer = len(campagne._factures_a_envoyer())
            factures = campagne._factures_du_mois()
            campagne.nb_factures_emises = len(factures)
            campagne.total_emis_ttc = sum(factures.mapped('amount_total_signed'))  # un avoir (#419) se déduit

    # --- Drill-down des tuiles du bandeau (#301) : chaque tuile ouvre la
    # liste filtrée exacte qu'elle affiche — un helper générique par nature de
    # cible (souscriptions / factures), aucune logique de bucket dupliquée
    # (délègue à _souscriptions_par_bucket / _factures_du_mois). ---

    def _action_liste_souscriptions(self, souscriptions, label):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': label,
            'res_model': 'souscription.souscription',
            'view_mode': 'list,form',
            'domain': [('id', 'in', souscriptions.ids)],
        }

    def action_drill_down_perimetre(self):
        self.ensure_one()
        return self._action_liste_souscriptions(self._souscriptions_facturables(), _('Périmètre de campagne'))

    def action_drill_down_a_tirer(self):
        self.ensure_one()
        return self._action_liste_souscriptions(self._souscriptions_par_bucket()['a_tirer'], _('À tirer'))

    def action_drill_down_a_facturer(self):
        self.ensure_one()
        return self._action_liste_souscriptions(self._souscriptions_par_bucket()['a_facturer'], _('À facturer'))

    def action_drill_down_a_la_main(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('souscriptions_odoo.action_souscription_periode_pile')
        action['domain'] = [('a_la_main', '=', True), ('mois', '=', self.mois)]
        return action

    def action_drill_down_emises(self):
        self.ensure_one()
        return self._action_liste_souscriptions(self._souscriptions_par_bucket()['emise'], _('Émises'))

    def _action_liste_factures(self, factures, label):
        return {
            'type': 'ir.actions.act_window',
            'name': label,
            'res_model': 'account.move',
            'view_mode': 'list,form',
            'domain': [('id', 'in', factures.ids)],
        }

    def action_drill_down_total_emis(self):
        self.ensure_one()
        return self._action_liste_factures(self._factures_du_mois(), _('Total émis'))

    def action_drill_down_a_envoyer(self):
        self.ensure_one()
        return self._action_liste_factures(self._factures_a_envoyer(), _('À envoyer'))

    # --- Préparer les prélèvements (#186, PRD #183) : domaine partagé entre
    # le bouton (toutes périodes) et le signal dérivé « fait » (mois de la
    # campagne seulement) — mode explicitement `prelevement` uniquement,
    # jamais le mode vide (qui relève de la vue « Règlements en attente »,
    # #185). ---

    _DOMAINE_FACTURES_PRELEVEMENT_DUES = [
        ('is_facture_energie', '=', True),
        ('move_type', '=', 'out_invoice'),  # un avoir ne se prélève pas (#419)
        ('state', '=', 'posted'),
        ('amount_residual', '>', 0),
        ('mode_paiement', '=', 'prelevement'),
    ]

    def _factures_prelevement_dues_du_mois(self):
        """Factures prélèvement du mois de la campagne encore dues (#186) —
        `amount_residual > 0` encode déjà « aucun paiement (complet) en
        face » : pas de champ de verrou dédié, recalculé à chaque lecture
        (esprit ADR 0025)."""
        self.ensure_one()
        return self._factures_du_mois().filtered_domain(self._DOMAINE_FACTURES_PRELEVEMENT_DUES)

    def action_preparer_prelevements(self):
        """Bouton (#158) : ouvre la liste de TOUTES les factures prélèvement
        dues, toutes périodes confondues (le batch mensuel embarque les
        rattrapages, comme en prod) — pas seulement le mois de la campagne.
        Le module ne crée ni paiement, ni batch, ni fichier (décision PRD
        #183) : de là, le geste reste l'outillage comptable (sélection ->
        « Enregistrer un paiement » SDD -> batch -> pain.008)."""
        self.ensure_one()
        self._verifier_gate('preparer_prelevements')
        return {
            'type': 'ir.actions.act_window',
            'name': _('Préparer les prélèvements'),
            'res_model': 'account.move',
            'view_mode': 'list,form',
            'domain': self._DOMAINE_FACTURES_PRELEVEMENT_DUES,
        }

    # --- Boutons d'étape (#158) : délèguent aux actions déjà couvertes par
    # ailleurs (test_pull_meta_periodes.py, test_periode_facture.py...) —
    # aucune nouvelle couture réseau, `_ouvrir_flux`/`_tirer_prestations`
    # inchangées. ---

    def _etape(self, code):
        self.ensure_one()
        etape = self.etape_ids.filtered(lambda e: e.code == code)
        if not etape:
            raise UserError(_('Étape « %s » introuvable sur cette campagne.', code))
        return etape

    def _verifier_gate(self, code):
        """Garde-fou dur (#158) : bloque l'action tant que le DAG ne montre
        pas l'étape `code` prête — réutilise `etat_prerequis` (donc le
        catalogue ETAPES_CAMPAGNE), aucune logique de gate dupliquée."""
        self.ensure_one()
        # Cohérence déclaration/enforcement (review #350) : un appel ici sans
        # `gate: 'dure'` au catalogue est un mensonge de documentation — le
        # sens inverse (déclarée dure, appel oublié) est verrouillé par
        # test_campagne_catalogue.test_toute_gate_dure_est_reellement_appliquee.
        assert ETAPES_CAMPAGNE[code].get('gate') == 'dure', (
            f"_verifier_gate({code!r}) : appel présent mais gate non déclarée 'dure' au catalogue"
        )
        etape = self._etape(code)
        if etape.etat_prerequis != 'prete':
            # #314 AC : le message dit quoi faire — les libellés des
            # prérequis manquants (`bloquee_par`, déjà calculé pour l'affichage
            # « Bloquée par : X », #344), pas seulement « bloquée ».
            raise UserError(
                _(
                    'Étape « %(label)s » bloquée : prérequis non satisfaits (%(manquants)s).',
                    label=ETAPES_CAMPAGNE[code]['label'],
                    manquants=etape.bloquee_par,
                )
            )

    # --- Journal de campagne (#366) : « toute fin de passe poste son
    # récapitulatif au journal » — un seul point d'écriture, appelé depuis
    # chaque seam de fin de passe (les trois pulls, régulariser les
    # clôtures, la facturation, l'amorçage), zéro branche
    # `if self.code == ...` (esprit ADR 0036 décision 9). Le toast/bus reste
    # partout la trace éphémère inchangée ; ceci est la trace durable qui
    # les complète — jamais les remplace.

    def _poster_recap_journal(self, titre, comptes, erreurs=None):
        """Poste le récapitulatif de fin de passe comme note interne
        (`message_post` par défaut) — signée par l'utilisateur COURANT de
        `self.env`, jamais réécrit ici : chaque appelant a déjà posé la
        bonne identité en amont (bouton : l'utilisateur qui clique ;
        tâche de fond/amorçage : `with_user(demande_par_id)`/`with_user(create_uid)`,
        ADR 0035/0036) — jamais l'utilisateur technique du cron.

        Args:
            titre: libellé de l'étape (même texte que le toast/bus).
            comptes: lignes déjà formatées (« Créées : 3 », mêmes libellés
                que le toast/bus correspondant).
            erreurs: liste optionnelle de triplets `(libellé, res_model,
                res_id)` (#366) — un lien HTML par erreur vers
                l'enregistrement fautif (`_get_html_link`, idiome natif
                mail). Absente pour la facturation : la pile « À la main »
                porte déjà chaque échec.
        """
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

    def action_pull_sorties_c15(self):
        """Étape racine du DAG (#248, ADR 0031 décision 4) : pull des sorties
        C15 en tête de campagne — ordre voulu « pull des sorties -> date_fin
        -> périmètre -> pull des méta-périodes ». Délègue à la même
        méthode-données que le bouton autonome
        (`souscription.souscription._pull_sorties_c15_donnees`, #246), même
        périmètre toutes-souscriptions-non-résiliées (auto-cicatrisant, pas
        de fenêtre mensuelle, ADR 0031 décision 1) : aucune nouvelle couture
        réseau, aucun scope par mois de campagne — la file des sorties n'en a
        pas besoin. Poste le récapitulatif au journal (#366) avant de
        rendre le MÊME toast que le bouton autonome (`_toast_sorties_c15`,
        extrait pour ne pas dupliquer son formatage)."""
        self.ensure_one()
        ecrites, corrigees, inchangees, erreurs = self._pull_sorties_c15_donnees()
        self._poster_recap_journal(
            ETAPES_CAMPAGNE['pull_sorties_c15']['label'],
            [
                _('Écrites : %s', len(ecrites)),
                _('Corrigées : %s', len(corrigees)),
                _('Inchangées : %s', len(inchangees)),
                _('Erreurs : %s', len(erreurs)),
            ],
            erreurs=erreurs,
        )
        return self.env['souscription.souscription']._toast_sorties_c15(ecrites, corrigees, inchangees, erreurs)

    def action_regulariser_clotures(self):
        """Étape de fin de campagne (#248, ADR 0031 décision 4) : demande le solde
        des contrats sortis. Le travail vit dans `_passer_clotures`."""
        self.ensure_one()
        self._etape('regulariser_clotures')._demander_passage()

    def _passer_clotures(self, etape):
        """Régularise chaque contrat « en attente de clôture », tous mois
        confondus : la file se vide d'elle-même, une clôture ratée un mois ressort au
        suivant. Un essai par contrat et par clic, commité un par un ; une erreur
        n'annule que le sien et part au journal avec un lien vers le contrat."""
        souscriptions = self.env['souscription.souscription'].search([('etat', '=', 'en_attente_cloture')])
        self.env['ir.cron']._commit_progress(remaining=len(souscriptions))
        emises, ignorees, erreurs = 0, 0, []
        for souscription in souscriptions:
            try:
                with self.env.cr.savepoint():
                    if souscription._regulariser_cloture():
                        emises += 1
                    else:
                        ignorees += 1
            except OperationalError:
                raise
            except Exception as exc:
                _logger.warning('Clôture de %s : échec.', souscription.name, exc_info=True)
                erreurs.append((f'{souscription.name} : {exc}', souscription._name, souscription.id))
            self.env['ir.cron']._commit_progress(1)
        etape._terminer_passage(
            [
                _('Émises : %s', emises),
                _('Ignorées (rien à solder pour le moment) : %s', ignorees),
                _('Erreurs : %s', len(erreurs)),
            ],
            erreurs=erreurs,
            alerte=bool(erreurs),
        )

    def _pull_meta_periodes_donnees(self):
        """Méthode-données du pull des méta-périodes (#341, ADR 0036 décision
        13) : cible le Périmètre de campagne (#175) pour `self.mois` — aucun
        mois re-proposé, le scope est déjà celle de la campagne — et délègue
        au propriétaire durable du pull, `souscription.pull.meta.periodes.
        service` (#233, scope facturation `pull()`, même couture réseau
        `_ouvrir_flux`/fabrique client, ADR 0024).

        Returns:
            tuple[list[str], list[str], list[str], list[str], list[tuple]] :
            `(creees, rafraichies, inchangees, conservees, erreurs)`, même
            gabarit que les deux autres pulls (sorties C15, sync F15) —
            consommé par le bouton `action_pull_meta_periodes` (toast) et par
            tout appelant non-UI (automate d'amorçage, tests). `erreurs`
            porte des triplets `(libellé, res_model, res_id)` (#366)."""
        self.ensure_one()
        cibles = self._souscriptions_facturables()
        return self.env['souscription.pull.meta.periodes.service'].pull(cibles, self.mois)

    def action_pull_meta_periodes(self):
        """Lance le tirage en un clic (#176), sans fenêtre intermédiaire :
        emballe `_pull_meta_periodes_donnees` en toast (#341, ADR 0036
        décision 13) résumant créées/rafraîchies/conservées/erreurs
        (politique gardée par l'empreinte, ADR 0030 décision 1, #235) —
        sticky si des erreurs, auto-dismiss sinon. Poste aussi le même
        récapitulatif au journal de la Campagne, avec un lien HTML par
        erreur vers la souscription fautive (#366) — le toast reste la
        seule trace éphémère, le journal la trace durable."""
        self.ensure_one()
        creees, rafraichies, inchangees, conservees, erreurs = self._pull_meta_periodes_donnees()
        # Symétrie avec l'automate d'amorçage (#343, grill 19/07) : `demande`
        # marque « déjà tiré » sur cette étape 'derive' (elle ne pilote pas
        # « fait », dérivé du backlog) — c'est elle qui fait sortir la
        # campagne de la recherche du cron d'amorçage (`demande=False`).
        self._etape('pull_meta_periodes').write({'demande': True})
        self._poster_recap_journal(
            ETAPES_CAMPAGNE['pull_meta_periodes']['label'],
            [
                _('Créées : %s', len(creees)),
                _('Rafraîchies : %s', len(rafraichies)),
                _('Conservées : %s', len(conservees)),
                _('Erreurs : %s', len(erreurs)),
            ],
            erreurs=erreurs,
        )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Pull méta-périodes'),
                'message': _(
                    'Créées : %(creees)s · Rafraîchies : %(rafraichies)s · Conservées : %(conservees)s · '
                    'Erreurs : %(erreurs)s',
                    creees=len(creees),
                    rafraichies=len(rafraichies),
                    conservees=len(conservees),
                    erreurs=len(erreurs),
                ),
                'type': 'warning' if erreurs else 'success',
                'sticky': bool(erreurs),
            },
        }

    def action_sync_f15(self):
        """Délègue à la même méthode-données que le bouton autonome
        (#147), indépendante du pull (#158 — les deux racines du DAG n'ont
        aucune dépendance entre elles). Poste le récapitulatif au journal
        (#366) avant de rendre le MÊME toast que le bouton autonome
        (`_toast_sync_f15`, extrait pour ne pas dupliquer son formatage)."""
        self.ensure_one()
        creees, ignorees, erreurs = self._sync_f15_donnees()
        self._poster_recap_journal(
            ETAPES_CAMPAGNE['sync_f15']['label'],
            [_('Créées : %s', len(creees)), _('Ignorées : %s', len(ignorees)), _('Erreurs : %s', len(erreurs))],
            erreurs=erreurs,
        )
        return self.env['souscription.refacturation']._toast_sync_f15(creees, ignorees, erreurs)

    # --- Méthodes-données de l'amorçage (#342, ADR 0036 décision 9 — clé
    # `amorcage` du catalogue), consommées par la tranche suivante (#343).
    # `_pull_meta_periodes_donnees` (ci-dessus) vit déjà nativement sur la
    # Campagne (#341) ; les deux wrappers ci-dessous existent pour que les
    # TROIS méthodes nommées par `amorcage` vivent sur le même modèle, lu
    # uniformément par le futur automate — aucune nouvelle couture réseau,
    # délégation pure aux méthodes-données durables (#341) déjà couvertes. ---

    def _pull_sorties_c15_donnees(self):
        """Vue Campagne de la méthode-données du pull des sorties C15 (#341)
        — même délégation que `action_pull_sorties_c15` ci-dessus, sans le
        toast."""
        self.ensure_one()
        return self.env['souscription.souscription']._pull_sorties_c15_donnees()

    def _sync_f15_donnees(self):
        """Vue Campagne de la méthode-données de la sync F15 (#341) — même
        délégation que `action_sync_f15` ci-dessus, sans le toast."""
        self.ensure_one()
        return self.env['souscription.refacturation']._synchroniser_depuis_electricore_donnees()

    # --- Amorçage automatique à la création (#343, ADR 0036 décisions 3-8) ---
    #
    # `_cron_amorcer` est le point d'entrée du cron dédié (déclenché par
    # `_declencher_amorcage` ci-dessus) : il cherche lui-même UNE campagne
    # dont au moins un pull n'a encore jamais été demandé — `demande` (déjà
    # persisté, ADR 0035) suffit, aucun marqueur d'état nouveau (décision 4).
    # `_amorcer` fait la passe séquentielle proprement dite, sous l'identité
    # du créateur (décision 7) : au plus une tentative par étape d'amorçage,
    # dans l'ordre du catalogue — jamais de boucle (« la passe ne boucle
    # pas », décision 4). Un échec transport (UserError, cf.
    # `traduire_exceptions_electricore`) laisse l'étape « à lancer » ; ses
    # avals ne la verront jamais « prête » (`etat_prerequis`, décision 5) —
    # aucune logique de propagation dédiée, la lecture normale du DAG
    # suffit. Erreurs par souscription (skip-and-report) : déjà au chatter
    # de la souscription fautive, DANS le service (#341/#360) — la méthode-
    # données réussit quand même (tuple avec des erreurs dedans), `demande`
    # est donc posée normalement (décision 8a).

    def _amorcer(self):
        """Passe séquentielle d'amorçage pour CETTE campagne (#343). Committe
        après chaque étape réussie (API de progression `ir.cron`, ADR 0035) :
        un échec à l'étape suivante ne perd pas le succès déjà acquis."""
        self.ensure_one()
        cron = self.env['ir.cron']
        mesures = []
        for code in CODES_AMORCAGE:
            etape = self._etape(code)
            if etape.etat_prerequis != 'prete' or etape.fait:
                continue
            methode = ETAPES_CAMPAGNE[code]['amorcage']
            debut = time.monotonic()
            try:
                resultat = getattr(self, methode)()
            except UserError as exc:
                mesures.append((ETAPES_CAMPAGNE[code]['label'], None, None, time.monotonic() - debut, str(exc)))
                continue
            duree = time.monotonic() - debut
            etape.write({'demande': True})
            cron._commit_progress(1)
            nb_erreurs = len(resultat[-1])
            # « traité » = ligne aboutie — les erreurs (dernier lot, gabarit
            # commun aux trois pulls) se comptent à part, jamais deux fois
            # (grill 19/07 sur la revue de #343).
            nb_total = sum(len(lot) for lot in resultat[:-1])
            mesures.append((ETAPES_CAMPAGNE[code]['label'], nb_total, nb_erreurs, duree, None))
        self._notifier_fin_amorcage(mesures)

    @api.model
    def _cron_amorcer(self):
        """Point d'entrée du cron d'amorçage (`ir_cron_amorcage_campagne`,
        #343) : cherche UNE campagne portant encore un pull jamais demandé
        et lui délègue sa passe, sous l'identité de sa créatrice/son
        créateur — jamais l'utilisateur technique du cron (décision 7). Ne
        boucle pas (décision 4) : une campagne par appel, aucun
        re-déclenchement — le filet de sécurité quotidien du cron
        (`interval_type`, même idiome que `_cron_travailler`, ADR 0035) suffit à
        rattraper une campagne encore en attente.

        Limite assumée (grill 19/07) : une campagne antérieure à #343 dont le
        pull méta fut tiré à la main garde `demande=False` à jamais (la
        symétrisation ne vaut que pour l'avenir) et peut être matchée en tête
        par ce `limit=1` — no-op quotidien accepté, chaque création neuve a
        son propre `_trigger()`."""
        etape = self.env['souscription.campagne.etape'].search(
            [('code', 'in', list(CODES_AMORCAGE)), ('demande', '=', False)], limit=1
        )
        if etape:
            campagne = etape.campagne_id
            campagne.with_user(campagne.create_uid.id or self.env.user.id)._amorcer()
        self.env['ir.cron']._commit_progress(remaining=0)

    def _notifier_fin_amorcage(self, mesures):
        """Fin de passe d'amorçage (#343, ADR 0036 décision 8c ; #366) :
        poste le récapitulatif au journal de la Campagne (comptes et durée
        par étape tentée, erreur transport le cas échéant — persistant du
        coup la mesure « pull méta à froid » qu'ADR 0035/0036 réservaient),
        PUIS envoie la même notification bus chez le créateur (`bus.bus.
        _sendone`, natif, zéro JS) — le bus reste la trace éphémère
        inchangée, le journal la complète en trace durable, jamais ne la
        remplace. Toute la passe s'exécute déjà `with_user(create_uid)`
        (#343) : le post au journal en hérite, jamais l'utilisateur
        technique du cron. Best effort sur le bus (décision 8b) : aucune
        exception ne doit faire perdre le travail déjà committé si l'envoi
        échoue — non gardé explicitement, `_sendone` est un simple INSERT
        natif."""
        self.ensure_one()
        if not mesures:
            return
        lignes, _une_erreur = self._lignes_recap_amorcage(mesures)
        self._poster_recap_journal(_('Amorçage'), lignes)
        demandeur = self.create_uid
        if not demandeur:
            return
        self.env['bus.bus']._sendone(
            demandeur.partner_id, 'simple_notification', self._construire_notification_amorcage(mesures)
        )

    def _lignes_recap_amorcage(self, mesures):
        """Lignes de texte du récapitulatif d'amorçage — une par étape
        tentée — partagées par la notification bus
        (`_construire_notification_amorcage`) et le post au journal
        (`_notifier_fin_amorcage`, #366) : un seul endroit qui formate ces
        lignes, jamais deux formulations qui pourraient diverger."""
        self.ensure_one()
        lignes = []
        une_erreur = False
        for label, nb_total, nb_erreurs, duree, erreur_transport in mesures:
            if erreur_transport is not None:
                une_erreur = True
                lignes.append(
                    _(
                        '%(label)s : échec transport (%(duree).1fs) — %(erreur)s',
                        label=label,
                        duree=duree,
                        erreur=erreur_transport,
                    )
                )
            else:
                if nb_erreurs:
                    une_erreur = True
                lignes.append(
                    _(
                        '%(label)s : %(nb)s traité(s), %(erreurs)s en erreur (%(duree).1fs)',
                        label=label,
                        nb=nb_total,
                        erreurs=nb_erreurs,
                        duree=duree,
                    )
                )
        return lignes, une_erreur

    def _construire_notification_amorcage(self, mesures):
        self.ensure_one()
        lignes, une_erreur = self._lignes_recap_amorcage(mesures)
        return {
            'title': _('Amorçage de la campagne %s', self.name),
            'message': '\n'.join(lignes),
            'type': 'warning' if une_erreur else 'success',
            'sticky': une_erreur,
        }

    # --- Passage du matin (#408, PRD #403) : chaque jour, les données du mois
    # révolu arrivent seules. Les raisons de la pile sont des champs calculés
    # stockés : elles suivent d'elles-mêmes ce que les tirages écrivent. ---

    @api.model
    def _cron_passage_matin(self):
        mois = self._default_mois()
        campagne = self.search([('mois', '=', mois)], limit=1) or self.create({'mois': mois})
        campagne._passer_matin()

    def _compute_donnees_attendues(self):
        Periode = self.env['souscription.periode']
        for campagne in self:
            communicantes = [('mois', '=', campagne.mois), ('statut_communication', '=', 'communicante')]
            total = Periode.search_count(communicantes)
            manquantes = Periode.search_count(communicantes + [('qualite', '=', 'incalculable')])
            campagne.donnees_attendues = bool(total) and manquantes * 100 > total * self.env.company.seuil_incalculables

    def action_rafraichir(self):
        """Le passage du matin, tout de suite, en tâche de fond."""
        self.env.ref('souscriptions_odoo.ir_cron_passage_matin')._trigger()

    def _passer_matin(self):
        """Sorties C15 d'abord (le périmètre du mois en dépend), puis les données
        du mois, puis les prestations F15."""
        self.ensure_one()
        try:
            # Une panne d'electricore annule tout le passage : sans les sorties, le
            # périmètre serait faux ; un flux coupé en route remplirait la pile à moitié.
            with self.env.cr.savepoint():
                self._pull_sorties_c15_donnees()
                # Jusqu'à l'émission seulement : ensuite le mesuré ne bouge plus que
                # par une régularisation, qui le rafraîchit elle-même.
                emises = self.env['souscription.periode'].search(
                    [('mois', '=', self.mois), '|', ('facture_id', '!=', False), ('facture_legacy_ref', '!=', False)]
                )
                cibles = self._souscriptions_facturables() - emises.souscription_id
                self.env['souscription.pull.meta.periodes.service'].pull(cibles, self.mois)
                self._sync_f15_donnees()
        except UserError as exc:
            self.passage_erreur = f'{format_datetime(self.env, fields.Datetime.now())} : {exc}'
            return
        self.write({'passage_reussi_le': fields.Datetime.now(), 'passage_erreur': False})

    # Contrats traités par appel du cron, qui rappelle tant qu'il reste du travail
    # (~10 appels par exécution au moins, ADR 0035). Réglage de performance.
    _TAILLE_PAQUET = 50

    def _souscriptions_a_facturer(self):
        """Contrats qui ont au moins une Période à facturer, jusqu'au mois de la
        campagne compris : les retards se rattrapent ici (`souscription._facturer`)."""
        self.ensure_one()
        Periode = self.env['souscription.periode']
        periodes = Periode.search(self.env['souscription.souscription']._domaine_periodes_a_facturer(self.mois))
        return periodes.souscription_id.filtered(lambda s: s.active and s.ref_situation_contractuelle)

    def action_facturer(self):
        """LE bouton (#407) : demande la facturation du mois, rend la main aussitôt.

        Cliquer vaut aussi relance : les échecs précédents ont droit à un nouvel
        essai, les factures émises mais pas parties repartent en file d'envoi. Ce qui
        est déjà émis ou envoyé n'est jamais refait."""
        self.ensure_one()
        if self.donnees_attendues:
            raise UserError(
                _(
                    "Les données d'Enedis ne sont pas encore arrivées pour une bonne part des compteurs communicants. "
                    'Attendre le prochain passage, ou « Rafraîchir maintenant ».'
                )
            )
        self._verifier_gate('facturer')
        self.env['souscription.periode'].search(
            [('echec_facturation', '!=', False), ('mois', '<=', self.mois)]
        ).echec_facturation = False
        self._factures_a_envoyer()._demander_envoi()
        self._etape('facturer')._demander_passage()

    def _passer_facturation(self, etape):
        """Facture un paquet de contrats, chacun commité à part : une interruption
        ne perd que le contrat en cours, et il n'en reste rien. Chaque contrat tenté
        quitte la liste — facturé, ou dans la pile « À la main » avec son erreur —,
        donc le travail se termine toujours."""
        contrats = self._souscriptions_a_facturer()
        self.env['ir.cron']._commit_progress(remaining=len(contrats))
        for contrat in contrats[: self._TAILLE_PAQUET]:
            contrat._facturer(self.mois)
            self.env['ir.cron']._commit_progress(1)
        if len(contrats) > self._TAILLE_PAQUET:
            return
        echecs = self.env['souscription.periode'].search_count(
            [('echec_facturation', '!=', False), ('mois', '<=', self.mois)]
        )
        etape._terminer_passage(
            [_('Émises : %s', len(self._factures_du_mois())), _('Échecs (pile « À la main ») : %s', echecs)],
            alerte=bool(echecs),
        )

    # action_preparer_prelevements (#186) : déclarée plus haut, aux côtés du
    # domaine partagé avec le signal dérivé « fait ».


class SouscriptionCampagneEtape(models.Model):
    """Ligne d'état par étape de campagne (#156, ADR 0025) : le seul état
    vraiment persisté du DAG — la validation des portes manuelles. Le reste
    (libellé, prérequis, type d'étape) vient du catalogue `ETAPES_CAMPAGNE`,
    source unique — aucune configuration n'est stockée en base.
    """

    _name = 'souscription.campagne.etape'
    _description = 'Étape de campagne de facturation'
    _order = 'sequence, id'

    campagne_id = fields.Many2one(
        'souscription.campagne.facturation', required=True, ondelete='cascade', string='Campagne'
    )
    sequence = fields.Integer(default=10)

    code = fields.Selection(selection=lambda self: self._selection_code(), required=True, string='Étape')

    # Type d'étape (porte/dérivée/action) : fonction pure de `code`, jamais
    # saisi — stocké uniquement pour piloter simplement les vues (invisible=)
    # sans recalcul.
    type_etape = fields.Selection(
        [('porte', 'Porte manuelle'), ('derive', 'Signal dérivé'), ('action', 'Action')],
        compute='_compute_type_etape',
        store=True,
        string='Type',
    )

    # Phase (#342, ADR 0036 décision 14) : fonction pure de `code`, même
    # idiome que `type_etape`. `store=True` ⇒ colonne en base, donc cherchable
    # nativement — les domains des quatre one2many par phase (#374) s'appuient
    # dessus, aucune méthode `search` à écrire (elle écraserait la recherche
    # SQL native, cf. odoo.orm.domains).
    phase = fields.Selection(
        [('tirer', 'Tirer'), ('verifier', 'Vérifier'), ('facturer', 'Facturer'), ('solder', 'Solder')],
        compute='_compute_phase',
        store=True,
        string='Phase',
    )

    # Porte manuelle (#156, ADR 0025 §2) : état persisté du DAG avec `demande`
    # ci-dessous et les notes (#159). validé_par/validé_le sont estampillés au
    # write (jamais saisis à la main) — cf. write() ci-dessous.
    valide = fields.Boolean(string='Validé')
    valide_par_id = fields.Many2one('res.users', string='Validé par', readonly=True)
    valide_le = fields.Datetime(string='Validé le', readonly=True)

    # Pour une étape 'action' (sync F15, pull sorties C15...), qui tire tout d'un
    # coup sans backlog mensuel dérivable (ADR 0009 §2), « demandée » vaut « faite »
    # (posé par action_executer, cf. _compute_fait).
    demande = fields.Boolean(string='Demandé', readonly=True)
    # Intention d'un travail de fond (ADR 0035) : posée au clic, retombée à la fin.
    # Tant qu'elle est là, le cron reprend, même après un redémarrage.
    en_cours = fields.Boolean(string='En cours', readonly=True)
    demande_par_id = fields.Many2one(
        'res.users',
        string='Demandé par',
        readonly=True,
        help=(
            "La personne qui a cliqué — le travail de fond s'exécute sous son "
            "identité (with_user), jamais sous l'utilisateur technique du cron."
        ),
    )

    etat_prerequis = fields.Selection(
        [('prete', 'Prête'), ('bloquee', 'Bloquée')],
        string='Prérequis',
        compute='_compute_etat_prerequis',
    )
    # « Bloquée par : X » (#344, PRD #339) : les LIBELLÉS des prérequis pas
    # encore faits, pour ne pas demander au·à la Facturiste de connaître le
    # DAG par cœur. Affichage seul — vide pour une étape prête ou faite,
    # aucun champ nouveau persisté (même esprit que `etat_prerequis`, dont ce
    # champ reprend le calcul plutôt que de le dupliquer).
    bloquee_par = fields.Char(string='Bloquée par', compute='_compute_bloquee_par')
    # « Fait » : pour une porte manuelle, la validation ; pour une étape à
    # signal dérivé, son reste-à-faire (#157 : fait quand nb_reste_a_faire == 0) ;
    # pour une action (sync F15), sa demande (`demande`). Cf. le catalogue.
    fait = fields.Boolean(string='Fait', compute='_compute_fait')

    # Reste-à-faire dérivé (#157) : nombre de souscriptions que cette étape
    # concerne encore. Vide (0) pour les portes/actions, qui n'ont pas de
    # signal dérivé (cf. ETAPES_CAMPAGNE et campagne_id._reste_a_faire()).
    nb_reste_a_faire = fields.Integer(string='Reste à faire', compute='_compute_nb_reste_a_faire')

    @api.model
    def _selection_code(self):
        return [(code, info['label']) for code, info in ETAPES_CAMPAGNE.items()]

    @api.depends('code')
    def _compute_type_etape(self):
        for etape in self:
            etape.type_etape = ETAPES_CAMPAGNE.get(etape.code, {}).get('type')

    @api.depends('code')
    def _compute_phase(self):
        for etape in self:
            etape.phase = ETAPES_CAMPAGNE.get(etape.code, {}).get('phase')

    def write(self, vals):
        if vals.get('valide'):
            vals = dict(vals)
            vals.setdefault('valide_par_id', self.env.user.id)
            vals.setdefault('valide_le', fields.Datetime.now())
        if vals.get('demande') or vals.get('en_cours'):
            vals = dict(vals)
            vals.setdefault('demande_par_id', self.env.user.id)
        return super().write(vals)

    @api.depends('type_etape', 'code', 'campagne_id.mois')
    def _compute_nb_reste_a_faire(self):
        """#157 : lit la stratégie de reste-à-faire au catalogue (#342) —
        `reste_a_faire` (méthode dédiée, ex. « Préparer les prélèvements »,
        #186) prime sur `cible_statut` (délègue alors à
        `campagne_id._reste_a_faire(code)`, la cumulative-amont). Ni l'un ni
        l'autre : pas de signal dérivé (portes, actions sans backlog), reste
        à 0. Recompté à chaque lecture (pas de relation ORM déclarée vers
        période/facture, donc pas d'invalidation de cache automatique
        inter-modèles, ADR 0025)."""
        for etape in self:
            info = ETAPES_CAMPAGNE.get(etape.code, {})
            methode = info.get('reste_a_faire')
            if methode and etape.campagne_id:
                etape.nb_reste_a_faire = len(getattr(etape.campagne_id, methode)())
            elif info.get('cible_statut') and etape.campagne_id:
                etape.nb_reste_a_faire = len(etape.campagne_id._reste_a_faire(etape.code))
            else:
                etape.nb_reste_a_faire = 0

    @api.depends('valide', 'type_etape', 'code', 'nb_reste_a_faire', 'demande', 'en_cours')
    def _compute_fait(self):
        for etape in self:
            info = ETAPES_CAMPAGNE.get(etape.code, {})
            if etape.type_etape == 'porte':
                etape.fait = etape.valide
            elif info.get('cible_statut') or info.get('reste_a_faire'):
                etape.fait = etape.nb_reste_a_faire == 0
            else:
                # 'action' restante (sync F15, pull sorties C15, régulariser
                # les clôtures) : pas de backlog dérivable (tire tout, ADR
                # 0009 §2) — « faite » une fois demandée pour la campagne.
                etape.fait = etape.demande and not etape.en_cours

    @api.depends('code', 'valide', 'type_etape', 'campagne_id.etape_ids.fait')
    def _compute_etat_prerequis(self):
        for etape in self:
            prerequis = ETAPES_CAMPAGNE.get(etape.code, {}).get('prerequis', ())
            # Une porte validée n'est jamais « bloquée » : la validation
            # manuelle EST l'override du·de la facturiste — Bloquée veut dire
            # « pas encore le moment », pas « déjà accompli ». Sans ça une porte
            # validée hors-séquence s'affiche Bloquée ET Faite (incohérent).
            if not prerequis or (etape.type_etape == 'porte' and etape.valide):
                etape.etat_prerequis = 'prete'
                continue
            freres = {e.code: e.fait for e in etape.campagne_id.etape_ids}
            etape.etat_prerequis = 'prete' if all(freres.get(p) for p in prerequis) else 'bloquee'

    @api.depends('code', 'valide', 'type_etape', 'campagne_id.etape_ids.fait')
    def _compute_bloquee_par(self):
        """#344 : les libellés des prérequis pas encore `fait` — même lecture
        du catalogue et des frères que `_compute_etat_prerequis`, dont ce
        compute ne fait que garder la trace de CE qui manque plutôt que
        seulement « bloquée »/« prête »."""
        for etape in self:
            if etape.etat_prerequis != 'bloquee':
                etape.bloquee_par = False
                continue
            prerequis = ETAPES_CAMPAGNE.get(etape.code, {}).get('prerequis', ())
            freres = {e.code: e.fait for e in etape.campagne_id.etape_ids}
            manquants = [ETAPES_CAMPAGNE[code]['label'] for code in prerequis if not freres.get(code)]
            etape.bloquee_par = ', '.join(manquants)

    # --- Drill-down (#157 ; générique #342, ADR 0036 décision 9) : la clé
    # `drill_down` du catalogue nomme une méthode de CETTE classe qui
    # construit l'action « Voir » — absente = dispatch par défaut (liste
    # filtrée des souscriptions concernées par cette étape, pour les étapes à
    # signal dérivé, ou à défaut toutes les souscriptions facturables du
    # mois). ---

    def _drill_down_periodes_du_mois(self):
        """#336 : « Vérif périodes » ouvre les périodes mensuelles du mois de
        la campagne — pas le fallback souscriptions."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': ETAPES_CAMPAGNE.get(self.code, {}).get('label', self.code),
            'res_model': 'souscription.periode',
            'view_mode': 'list,form',
            'domain': [('mois', '=', self.campagne_id.mois)],
        }

    def _drill_down_ecran_refacturations(self):
        """#336 : « Vérif refacturations » réutilise l'écran de vérification
        des prestations existant (ADR 0012, groupé par état) par référence à
        son XML id — aucune vue ni domaine dupliqués ici."""
        self.ensure_one()
        return self.env['ir.actions.act_window']._for_xml_id('souscriptions_odoo.action_souscription_refacturation')

    def _drill_down_factures_du_mois(self):
        """#282 : le reste-à-faire compte des souscriptions, mais « Voir » ouvre les
        factures du mois."""
        self.ensure_one()
        return self.campagne_id._action_liste_factures(
            self.campagne_id._factures_du_mois(), ETAPES_CAMPAGNE[self.code]['label']
        )

    def action_drill_down(self):
        self.ensure_one()
        methode = ETAPES_CAMPAGNE.get(self.code, {}).get('drill_down')
        if methode:
            return getattr(self, methode)()
        if self.type_etape == 'derive':
            souscriptions = self.campagne_id._reste_a_faire(self.code)
        else:
            souscriptions = self.campagne_id._souscriptions_facturables()
        return {
            'type': 'ir.actions.act_window',
            'name': ETAPES_CAMPAGNE.get(self.code, {}).get('label', self.code),
            'res_model': 'souscription.souscription',
            'view_mode': 'list,form',
            'domain': [('id', 'in', souscriptions.ids)],
        }

    # --- Bouton d'étape (#158 ; générique #342) : un seul bouton générique
    # par ligne, qui dispatche vers la méthode de la Campagne nommée par la
    # clé `action` du catalogue — jamais de logique dupliquée entre la vue et
    # ETAPES_CAMPAGNE. Les portes manuelles n'ont pas de clé `action` : elles
    # se valident via le champ `valide`. ---

    def action_executer(self):
        self.ensure_one()
        methode = ETAPES_CAMPAGNE.get(self.code, {}).get('action')
        if not methode:
            raise UserError(
                _("Pas d'action pour l'étape « %s ».", ETAPES_CAMPAGNE.get(self.code, {}).get('label', self.code))
            )
        resultat = getattr(self.campagne_id, methode)()
        # Étape 'action' réussie (pas d'exception) = « pull effectué » pour la
        # campagne : débloque sa vérif (cf. champ `demande`).
        if self.type_etape == 'action':
            self.demande = True
        return resultat

    # --- Travail de fond (ADR 0035, amendé #407) : le bouton pose l'intention, le
    # cron la vide par paquets commités, au nom de la personne qui a cliqué —
    # jamais de l'utilisateur technique : les factures sont signées par un humain.

    def _demander_passage(self):
        self.ensure_one()
        # Sans droit de facturer, chaque contrat échouerait : le dire tout de suite.
        self.env['account.move'].check_access('create')
        self.write({'en_cours': True, 'demande_par_id': self.env.user.id})
        self.env.ref('souscriptions_odoo.ir_cron_travail_campagne')._trigger()

    @api.model
    def _cron_travailler(self):
        """Un paquet par étape en cours ; `ir.cron` rappelle tant qu'il en reste."""
        for etape in self.search([('en_cours', '=', True)]):
            campagne = etape.with_user(etape.demande_par_id or self.env.user).campagne_id
            getattr(campagne, ETAPES_CAMPAGNE[etape.code]['passage'])(campagne._etape(etape.code))
        self.env['ir.cron']._commit_progress(remaining=self.search_count([('en_cours', '=', True)]))

    def _terminer_passage(self, comptes, erreurs=None, alerte=False):
        """Fin du travail : l'intention retombe, le récapitulatif va au journal de
        la campagne et en notification chez la personne qui a cliqué."""
        self.ensure_one()
        self.en_cours = False
        titre = ETAPES_CAMPAGNE[self.code]['label']
        self.campagne_id._poster_recap_journal(titre, comptes, erreurs=erreurs)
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


class SouscriptionCampagneNote(models.Model):
    """Note de campagne (#159, ADR 0025) : modèle dédié, pas le chatter — le
    chatter ne sait ni flaguer « à reporter » ni se chaîner d'un mois à
    l'autre. Une note « à reporter » non traitée renaît comme **prérequis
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
    # vue. Jamais un prérequis DAG : aucune étape ne lit note_ids/reprise.
    origine_note_id = fields.Many2one(
        'souscription.campagne.note', string='Reprise de', readonly=True, ondelete='set null'
    )
    reprise = fields.Boolean(string='Prérequis repris', compute='_compute_reprise', store=True)

    @api.depends('origine_note_id')
    def _compute_reprise(self):
        for note in self:
            note.reprise = bool(note.origine_note_id)
