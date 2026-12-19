from babel.dates import format_date
from dateutil.relativedelta import relativedelta
from odoo import _, api, fields, models
from odoo.exceptions import UserError

PROVISIONS = ('provision_base_kwh', 'provision_hp_kwh', 'provision_hc_kwh')
# Réglages recopiés du contrat qu'un humain peut aussi saisir sur la Période ; les
# autres sont en lecture seule.
FORMULES = {'base': 'base', 'hp_hc': 'hphc'}  # formule fournisseur Enedis -> type_tarif
REGLAGES_SAISISSABLES = (*PROVISIONS, 'lignes_a_la_main')


class SouscriptionPeriode(models.Model):
    _name = 'souscription.periode'
    _description = 'Période de facturation énergétique'
    _order = 'date_debut'

    souscription_id = fields.Many2one(
        'souscription.souscription', required=True, readonly=True, ondelete='cascade', string='Souscription'
    )

    date_debut = fields.Date(required=True, readonly=True)
    date_fin = fields.Date(required=True, readonly=True)
    mois_annee = fields.Char(string='Mois', compute='_compute_mois_annee', store=True, readonly=True)

    # Mois canonique (ADR 0020 §2) : Date au 1er du mois, dérivé stocké de
    # `date_debut` — support local de la clé d'idempotence `(RSC, mois)` du pull
    # electricore (ADR 0011). Distinct de `mois_annee` (libellé d'affichage
    # français, inchangé) : la collision de nom avec le contrat v3 (qui nomme
    # `mois_annee` sa clé « YYYY-MM ») se résout en gardant l'existant Odoo.
    mois = fields.Date(string='Mois (canonique)', compute='_compute_mois', store=True, readonly=True)

    pdl = fields.Char(string='pdl', readonly=True)

    # Identité electricore (ADR 0010, ADR 0020 §3) : la Période snapshotte la RSC
    # de la Souscription — même logique que le snapshot des
    # paramètres contractuels (ADR 0006).
    ref_situation_contractuelle = fields.Char(
        string='RSC (référence situation contractuelle)',
        readonly=True,
        help='RSC de la Souscription, figée à la facturation '
        "— support de la clé d'idempotence (RSC, mois) du pull electricore.",
    )

    # Calendrier de comptage (copie de la souscription, ADR 0005).
    # Pilote le niveau de saisie de l'énergie (voir la cascade plus bas).
    config_cadrans = fields.Selection(
        [('base', 'Base (mono-index)'), ('hp_hc', 'HP/HC'), ('4_cadrans', '4 cadrans saisonniers')],
        string='Calendrier de comptage',
        readonly=True,
    )

    # Consommations détaillées par cadrans (pour calcul TURPE)
    energie_hph_kwh = fields.Float(string='Énergie HPH (kWh)', help='Heures Pleines saison Haute')
    energie_hpb_kwh = fields.Float(string='Énergie HPB (kWh)', help='Heures Pleines saison Basse')
    energie_hch_kwh = fields.Float(string='Énergie HCH (kWh)', help='Heures Creuses saison Haute')
    energie_hcb_kwh = fields.Float(string='Énergie HCB (kWh)', help='Heures Creuses saison Basse')

    # Énergie mesurée / estimée par cadran facturé (selon contrat) — cascade
    # dérivée-mais-surchargeable (ADR 0005). Chaque niveau est dérivé du niveau
    # réseau en dessous SAUF quand le calendrier de comptage en fait le niveau de
    # saisie (alors readonly=False permet la saisie directe — mesure Enedis ou
    # estimation du·de la facturiste —, conservée par les computes config-aware).
    energie_hp_kwh = fields.Float(string='Énergie HP (kWh)', compute='_compute_hp_hc', store=True, readonly=False)
    energie_hc_kwh = fields.Float(string='Énergie HC (kWh)', compute='_compute_hp_hc', store=True, readonly=False)
    energie_base_kwh = fields.Float(string='Énergie BASE (kWh)', compute='_compute_base', store=True, readonly=False)

    # Provision d'énergie par cadran facturé (#14) — l'Énergie facturée
    # universelle (ADR 0030 décision 2, #234), distincte du mesuré/estimé
    # (energie_*_kwh). C'est CETTE quantité, et elle seule, qui est portée sur
    # la facture (voir _quantite_facturee/_composer_lignes) :
    #  - Contrat lissé : provision contractuelle (peuplée à la création depuis la
    #    souscription) ; l'écart avec le mesuré (energie_*_kwh) est suivi par
    #    ecart_*_kwh et soldé en régularisation (ADR 0005).
    #  - Contrat non lissé : tamponnée `provision := energie` juste avant la
    #    facture (_tamponner_provision, appelée par _facturer) — la meilleure
    #    mesure/estimation du moment, gelée avec le reste du facturé.
    provision_hp_kwh = fields.Float(string='Provision HP (kWh)')
    provision_hc_kwh = fields.Float(string='Provision HC (kWh)')
    provision_base_kwh = fields.Float(string='Provision BASE (kWh)')

    # Écart mesuré − provision, par cadran facturé (régularisation des contrats
    # lissés — ADR 0005). Calculé, non stocké ; affiché si lissé.
    ecart_hp_kwh = fields.Float(string='Écart HP (kWh)', compute='_compute_ecart')
    ecart_hc_kwh = fields.Float(string='Écart HC (kWh)', compute='_compute_ecart')
    ecart_base_kwh = fields.Float(string='Écart BASE (kWh)', compute='_compute_ecart')

    # TURPE (calculé sur tous les cadrans)
    turpe_fixe = fields.Float(string='TURPE Fixe (€)')
    turpe_variable = fields.Float(string='TURPE Variable (€)', help='Utilise HPH+HPB+HCH+HCB')

    # Atterrissage du contrat PeriodeMeta v3 electricore (ADR 0020 §4) : noms du
    # contrat repris tels quels (single-source, ADR 0019), sauf collision. Les
    # verdicts jumeaux qualite/statut_communication remplacent le drapeau
    # data_complete d'ADR 0011 ; une période incalculable est créée quand même
    # et rejoint la pile « À la main ».
    qualite = fields.Selection(
        [('réelle', 'Réelle'), ('estimée', 'Estimée'), ('incalculable', 'Incalculable')],
        string='Qualité',
        readonly=True,
        help="Verdict electricore sur la qualité de l'énergie de cette période.",
    )
    statut_communication = fields.Selection(
        [('communicante', 'Communicante'), ('non_communicante', 'Non communicante')],
        string='Statut de communication',
        readonly=True,
        help='Verdict electricore sur la communication du compteur (Linky) sur cette période.',
    )
    has_changement = fields.Boolean(
        string='Changement pendant la période',
        readonly=True,
        help='Un événement C15 (changement de compteur, de puissance…) a eu lieu pendant cette période.',
    )
    source_hash = fields.Char(
        string='Hash source',
        readonly=True,
        help='Empreinte electricore des données sources ayant produit cette période (traçabilité du pull).',
    )
    cta_eur = fields.Float(
        string='CTA (€)',
        readonly=True,
        help="Contribution Tarifaire d'Acheminement, montant servi tel quel par electricore.",
    )
    taux_accise_eur_mwh = fields.Float(
        string='Taux accise (€/MWh)',
        readonly=True,
        help="Taux d'accise servi par electricore ; l'assiette est l'énergie facturée par Odoo "
        '(la provision, quel que soit le lissage — ADR 0030) — le montant se calcule côté Odoo.',
    )
    puissance_moyenne_kva = fields.Float(
        string='Puissance moyenne (kVA)',
        help='Moyenne pondérée physique (C15) de la puissance sur la période — grandeur réseau, '
        'distincte de la puissance souscrite (paramètre contractuel snapshotté).',
    )

    # Corrigeable à la main (#406) : jours offerts, entrée ou sortie décalée.
    jours = fields.Integer(compute='_compute_jours', store=True, readonly=False)

    # Réglages recopiés du contrat (historisation typée — #14), sous une forme
    # *typée* (clé de sélection / nombre) que la facturation lit sans parsing. Ils
    # suivent le contrat jusqu'à la facture (`_suivre_contrat`, #416), puis sont figés.
    type_tarif_periode = fields.Selection(
        [('base', 'Base'), ('hphc', 'Heures Pleines / Heures Creuses')],
        string='Type tarif (période)',
        readonly=True,
        help='Type de tarif du contrat pour cette période',
    )

    tarif_solidaire_periode = fields.Boolean(
        string='Tarif solidaire (période)',
        readonly=True,
        help='Tarif solidaire du contrat pour cette période',
    )

    regime_prix_periode = fields.Selection(
        [('standard', 'Standard'), ('moulin', 'Moulin')],
        string='Régime de prix (période)',
        default='standard',
        readonly=True,
        help='Régime de prix du contrat pour cette période (ADR 0006) — sélectionne la Grille de prix '
        'par (régime, date de fin de période) lors de la facturation.',
    )

    lisse_periode = fields.Boolean(
        string='Lissé (période)', readonly=True, help='Lissage du contrat pour cette période'
    )

    puissance_souscrite_periode = fields.Float(
        string='Puissance souscrite (période, kVA)',
        readonly=True,
        help='Puissance souscrite (kVA) du contrat pour cette période',
    )

    coeff_pro_periode = fields.Float(
        string='Coefficient PRO (période)',
        readonly=True,
        help='Coefficient PRO du contrat pour cette période',
    )

    # Relevés d'index utilisés pour le calcul d'énergie (ADR 0015). Justificatif
    # légal, figé avec le snapshot et verrouillé après facturation (#56). Saisi à
    # la main par le·la facturiste tant que le pull electricore manque (#12).
    releve_ids = fields.One2many('souscription.releve', 'periode_id', string="Relevés d'index utilisés")

    # Gating XML des colonnes du formulaire backend (#138) : `column_invisible`
    # ne peut pas appeler une méthode, et l'union des familles (_familles_relevees)
    # exige plusieurs booléens vrais simultanément — impossible avec une seule
    # Selection. Calculés, jamais stockés (source unique : releve_colonnes()).
    releve_show_base = fields.Boolean(compute='_compute_releve_show_familles')
    releve_show_hphc = fields.Boolean(compute='_compute_releve_show_familles')
    releve_show_4cadrans = fields.Boolean(compute='_compute_releve_show_familles')

    # Lien Période ↔ Facture : `account.move.periode_id` est l'unique source de
    # vérité (ADR 0004). `facture_id` en est dérivé — calculé/stocké, non écrit.
    move_ids = fields.One2many('account.move', 'periode_id', string='Documents liés', readonly=True)
    facture_id = fields.Many2one(
        'account.move',
        string='Facture associée',
        compute='_compute_facture_id',
        store=True,
        help='Facture (out_invoice) rattachée à cette période, dérivée du lien account.move.periode_id.',
    )
    # Période d'ouverture (#107, ADR 0023 décision 3) : Période légitime
    # backfillée par la migration pour un mois non régularisé d'un contrat
    # lissé, portant du facturé (provision, jours — champs existants) mais
    # liée à une facture PROD (Odoo 17), hors du système — donc sans
    # account.move (facture_id/move_ids restent vides, pas de move fictif). Ce
    # champ est le seul marqueur : sa présence identifie la Période d'ouverture,
    # qui reste dans le même périmètre qu'une Période facturée normale.
    facture_legacy_ref = fields.Char(
        string='Facture legacy (référence)',
        readonly=True,
        help='Référence de la facture prod (Odoo 17) dont cette Période est le backfill. '
        "Marque la Période comme « d'ouverture » : pas d'account.move dans ce système.",
    )

    # État « régularisée » posé par la migration (PRD #207/#208, ADR 0030
    # décision 4) : un mois déjà soldé côté prod (settled-is-settled, ADR
    # 0023 §2) avant bascule — exclu des candidats de la Régularisation,
    # silencieusement (ce n'est pas une anomalie, juste déjà réglé). Le
    # backfill qui pose ce marqueur est le chantier #208, pas celui-ci ; le
    # champ est posé ici pour que le calcul des candidats puisse déjà le
    # lire. Volontairement absent de `_LOCKED_FIELDS` : une Période legacy
    # porte déjà `facture_legacy_ref` (donc verrouillée), et le backfill
    # #208 doit pouvoir écrire ce marqueur après coup sans dé-figer le reste.
    #
    # Second auteur (ADR 0031 décision 4, #248) : à l'émission de la
    # Régularisation de CLÔTURE d'une souscription sortie (`date_fin` posé),
    # `souscription.regularisation._marquer_regularisee_si_cloture()` pose ce
    # même marqueur sur TOUS les mois de la souscription — le livre est
    # fermé, aucun candidat ne renaît même si electricore raffine encore le
    # mesuré après coup. Le champ garde son nom (pas de renommage) ; les deux
    # auteurs (migration, clôture) partagent la même sémantique d'exclusion.
    legacy_regularisee = fields.Boolean(
        string='Régularisée (legacy)',
        default=False,
        readonly=True,
        help='Mois déjà soldé — par une régularisation prod avant la bascule (PRD #207/#208), '
        'ou par la Régularisation de clôture de la souscription (ADR 0031 décision 4, #248) — '
        'exclu des candidats de la Régularisation du nouveau système.',
    )

    # Trace du tampon d'émission (ADR 0030 décision 4, tranche 6 #238) : posée
    # par `souscription.regularisation._solder_provisions()` sur CHAQUE
    # mensuelle couverte par la Régularisation émise — écart nul compris (une
    # mensuelle sans écart à ce tour-ci reçoit quand même la trace, tampon
    # +=0). « La trace pointe la dernière » : un mesuré raffiné après solde
    # fait renaître l'écart pour une régul suivante, qui écrase ce lien.
    # Jamais posée avant l'émission.
    regularisation_id = fields.Many2one(
        'souscription.regularisation',
        string='Régularisation (dernier solde)',
        readonly=True,
        help="Dernière Régularisation dont l'émission a tamponné la provision de cette Période.",
    )

    @api.depends('move_ids.move_type')
    def _compute_facture_id(self):
        for periode in self:
            # La première créée : une copie (avoir + facture corrigée, geste natif)
            # garde le lien sans prendre la place de la facture de la période. Un
            # mois au total négatif sort en avoir (#419), qui est alors LA facture.
            factures = periode.move_ids.filtered(lambda m: m.move_type in ('out_invoice', 'out_refund'))
            periode.facture_id = factures.sorted('id')[:1]

    # Unicité `(souscription, mois)` (ADR 0020 §2, amendé par ADR 0030 décision
    # 3 / #239) : support de la clé d'idempotence `(RSC, mois)` du pull
    # electricore. La Période est purement mensuelle : l'unicité est **pleine**.
    _unique_mois = models.Constraint(
        'UNIQUE(souscription_id, mois)',
        'Une période existe déjà pour cette souscription sur ce mois.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            sous = self.env['souscription.souscription'].browse(vals['souscription_id'])
            for champ, valeur in sous._reglages_periode().items():
                if champ == 'type_tarif_periode' and vals.get('formule_enedis'):
                    continue  # la formule du mois vient d'Enedis, pas du contrat
                if champ in REGLAGES_SAISISSABLES:
                    vals.setdefault(champ, valeur)  # une saisie explicite prime
                else:
                    vals[champ] = valeur

        return super().create(vals_list)

    # Champs **facturés**, gelés dès que la Facture existe : les réécrire
    # désaccorderait la facture de la période (#14, ADR 0006/0007/0032). Les champs
    # calculés (facture_id, mois_annee…) restent recalculables par l'ORM, qui ne
    # passe pas par ce write public.
    #
    # Le **mesuré** — l'atterrissage réseau v3 (énergies par cadran, verdicts,
    # TURPE fixe/variable, CTA, taux d'accise, puissance moyenne, empreinte) —
    # est volontairement ABSENT de cette liste (ADR 0030 décision 1, #235) :
    # exemption chirurgicale du verrou, il redevient réécrivable après
    # facturation, gardé par l'empreinte côté pull
    # (`souscription.pull.meta.periodes.service`) et à la main par le·la
    # facturiste (correction directe). Seul le **facturé** — provisions, jours
    # (dérivé de date_debut/date_fin, tous deux ici), snapshot contractuel,
    # relevés-justificatifs (verrou propre, souscription_releve.py) — reste
    # verrouillé ; aucun canal de pull n'écrit jamais `provision_*`.
    _LOCKED_FIELDS = frozenset(
        {
            'date_debut',
            'date_fin',
            'jours',
            'lignes_a_la_main',
            'pdl',
            'config_cadrans',
            'provision_hp_kwh',
            'provision_hc_kwh',
            'provision_base_kwh',
            'type_tarif_periode',
            'tarif_solidaire_periode',
            'regime_prix_periode',
            'lisse_periode',
            'puissance_souscrite_periode',
            'coeff_pro_periode',
            # Identité (#76, ADR 0020 §7, ADR 0010) : snapshot au même titre
            # que le reste du contrat — jamais réécrite par le pull (la clé
            # (RSC, mois) se lit sur la Souscription courante, pas la Période).
            'ref_situation_contractuelle',
            # Référence de la facture legacy (#107) : au même titre que
            # facture_id, sa présence fige la période — l'écraser romprait le
            # lien vers la facture prod sans passer par le verrou.
            'facture_legacy_ref',
        }
    )

    def _est_facturee_emise(self):
        """Le verrou : cette Période a-t-elle sa Facture ? Une facture d'énergie
        naît émise (#407), son existence suffit. Une référence legacy (#107)
        compte autant : la facture prod qu'elle désigne est hors de ce système."""
        self.ensure_one()
        return bool(self.facture_legacy_ref or self.facture_id)

    def write(self, vals):
        """Verrou de facturation (#14) : la période est l'espace de travail tant
        qu'elle n'est pas facturée ; ensuite toute réécriture du facturé est
        rejetée, y compris par RPC. On corrige par un avoir ou une régularisation.

        Seule exception, le contexte `regularisation_tampon`, posé uniquement par
        `souscription.regularisation._solder_provisions()` (ADR 0030 décision 4) :
        la facture de régularisation émise porte la provision qu'il réécrit."""
        if self._LOCKED_FIELDS.intersection(vals) and not self.env.context.get('regularisation_tampon'):
            for periode in self:
                if periode._est_facturee_emise():
                    raise UserError(
                        f'Période {periode.mois_annee} : facture émise, modification interdite. '
                        'Corrigez par un avoir ou par une régularisation.'
                    )
        return super().write(vals)

    # Mapping cadran réseau → colonne d'index, source unique pour le justificatif
    # PDF (#55), portail (#57) et formulaire backend (#138) — ADR 0015 (amendé
    # #138). Point d'extension nommé pour Tempo/EJP (hors périmètre).
    _RELEVE_COLONNES = {
        'base': [{'label': 'Base', 'field': 'index_base'}],
        'hp_hc': [{'label': 'HP', 'field': 'index_hp'}, {'label': 'HC', 'field': 'index_hc'}],
        '4_cadrans': [
            {'label': 'HPH', 'field': 'index_hph'},
            {'label': 'HPB', 'field': 'index_hpb'},
            {'label': 'HCH', 'field': 'index_hch'},
            {'label': 'HCB', 'field': 'index_hcb'},
        ],
    }

    # Ordre superficiel → profond, pour l'union ordonnée quand plusieurs
    # familles cohabitent (changement de compteur en cours de période).
    _FAMILLES = ['base', 'hp_hc', '4_cadrans']

    def _famille_non_vide(self, releve, famille):
        """Un relevé `releve` porte-t-il au moins un index non nul de `famille` ?"""
        return any(releve[champ['field']] for champ in self._RELEVE_COLONNES[famille])

    def _familles_du_releve(self, releve):
        """Famille(s) de cadrans portées par UN relevé (#139) : sa
        `famille_cadrans` — source autoritative electricore — quand elle est
        renseignée ; repli sur l'inférence Tranche 1 (#138, au moins un index
        non nul de la famille) quand le champ est vide (clé absente côté
        electricore : calendrier inconnu, données anciennes, lacunes de
        backfill). L'inférence permet en théorie plusieurs familles pour un
        même relevé (fields disjoints en pratique) ; `famille_cadrans` en
        désigne une seule."""
        if releve.famille_cadrans:
            return [releve.famille_cadrans]
        return [f for f in self._FAMILLES if self._famille_non_vide(releve, f)]

    def _familles_relevees(self):
        """Familles de cadrans (`base`/`hp_hc`/`4_cadrans`) réellement portées
        par les relevés de cette Période, ordonnées superficiel → profond
        (#138). Un changement de compteur en cours de période peut faire
        cohabiter deux familles ; chaque relevé ne remplit que les registres de
        *son* compteur. Repli sur le `config_cadrans` déclaré si aucun relevé ne
        désigne de famille — ni par `famille_cadrans` ni par inférence (saisie
        manuelle #12, qui doit garder des colonnes où écrire)."""
        self.ensure_one()
        presentes = [f for f in self._FAMILLES if any(f in self._familles_du_releve(r) for r in self.releve_ids)]
        return presentes or [self.config_cadrans or 'base']

    def releve_colonnes(self):
        """Colonnes d'index réseau (`label`, `field`) à afficher pour le
        justificatif des relevés de cette Période : l'**union** des familles de
        cadrans réellement présentes dans `releve_ids` (#138, amende ADR 0015 —
        ne suit plus `config_cadrans` directement). Itérées par les rendus PDF,
        portail et formulaire backend — un seul endroit où vit le mapping
        cadran→colonne."""
        self.ensure_one()
        return [colonne for famille in self._familles_relevees() for colonne in self._RELEVE_COLONNES[famille]]

    @api.depends(
        'config_cadrans',
        'releve_ids.index_base',
        'releve_ids.index_hp',
        'releve_ids.index_hc',
        'releve_ids.index_hph',
        'releve_ids.index_hpb',
        'releve_ids.index_hch',
        'releve_ids.index_hcb',
        'releve_ids.famille_cadrans',
    )
    def _compute_releve_show_familles(self):
        """Booléens calculés pour le gating XML du formulaire backend (#138) :
        `column_invisible` ne peut pas appeler une méthode, et l'union peut
        rendre **plusieurs** familles vraies simultanément — impossible à
        représenter par une Selection unique."""
        for periode in self:
            familles = periode._familles_relevees()
            periode.releve_show_base = 'base' in familles
            periode.releve_show_hphc = 'hp_hc' in familles
            periode.releve_show_4cadrans = '4_cadrans' in familles

    @api.depends('date_debut', 'date_fin')
    def _compute_jours(self):
        for p in self:
            if p.date_debut and p.date_fin:
                p.jours = (p.date_fin - p.date_debut).days
            else:
                p.jours = 0

    @api.depends('energie_hph_kwh', 'energie_hpb_kwh', 'energie_hch_kwh', 'energie_hcb_kwh', 'config_cadrans')
    def _compute_hp_hc(self):
        """HP/HC dérivés des 4 cadrans saisonniers en config 4_cadrans ; sinon
        saisis directement (valeur conservée).

        electricore (contrat v3, ADR 0020) sert HP/HC **déjà groupés** même en
        config ``4_cadrans`` : à la création, si HP/HC sont fournis en vals sans
        qu'aucun des 4 cadrans ne le soit, la cascade ne doit pas les remettre à
        zéro. On ne dérive donc que si au moins un cadran source est non nul —
        seule la saisie manuelle des 4 cadrans déclenche le regroupement.
        """
        for periode in self:
            cadrans_fournis = any(
                (periode.energie_hph_kwh, periode.energie_hpb_kwh, periode.energie_hch_kwh, periode.energie_hcb_kwh)
            )
            if periode.config_cadrans == '4_cadrans' and cadrans_fournis:
                periode.energie_hp_kwh = periode.energie_hph_kwh + periode.energie_hpb_kwh
                periode.energie_hc_kwh = periode.energie_hch_kwh + periode.energie_hcb_kwh
            else:
                periode.energie_hp_kwh = periode.energie_hp_kwh
                periode.energie_hc_kwh = periode.energie_hc_kwh

    @api.depends('energie_hp_kwh', 'energie_hc_kwh', 'config_cadrans')
    def _compute_base(self):
        """BASE = HP+HC sauf en config base où elle est saisie directement."""
        for periode in self:
            if periode.config_cadrans in ('4_cadrans', 'hp_hc'):
                periode.energie_base_kwh = periode.energie_hp_kwh + periode.energie_hc_kwh
            else:
                periode.energie_base_kwh = periode.energie_base_kwh

    @api.depends(
        'energie_hp_kwh',
        'energie_hc_kwh',
        'energie_base_kwh',
        'provision_hp_kwh',
        'provision_hc_kwh',
        'provision_base_kwh',
    )
    def _compute_ecart(self):
        """Écart facturé réel − provision, par cadran facturé."""
        for periode in self:
            periode.ecart_hp_kwh = periode.energie_hp_kwh - periode.provision_hp_kwh
            periode.ecart_hc_kwh = periode.energie_hc_kwh - periode.provision_hc_kwh
            periode.ecart_base_kwh = periode.energie_base_kwh - periode.provision_base_kwh

    @api.depends('date_debut')
    def _compute_mois_annee(self):
        for rec in self:
            if rec.date_debut:
                rec.mois_annee = format_date(rec.date_debut, format='MMMM yyyy', locale='fr_FR').capitalize()
            else:
                rec.mois_annee = ''

    @api.depends('date_debut')
    def _compute_mois(self):
        """Mois canonique (ADR 0020 §2) : `date_debut` tronquée au 1er du mois —
        support de la clé d'idempotence `(RSC, mois)` du pull electricore."""
        for rec in self:
            rec.mois = rec.date_debut.replace(day=1) if rec.date_debut else False

    # === Composition de la facture (candidate A / ADR 0006) ===
    # La Période compose ses lignes de facture à partir de son snapshot figé
    # (puissance, tarif, coeff PRO, solidaire, quantités) et de la grille passée
    # en paramètre. Aucun repli sur l'état live de la souscription : le snapshot
    # fait autorité (ADR 0006). Les prix restent l'affaire de la grille — la
    # règle d'assemblage vit dans grille.composants(), la Période n'en est
    # qu'une projection (ADR 0002 « référencer, pas recopier », ADR 0029).

    def _quantite_facturee(self, cadran):
        """Quantité d'énergie à facturer pour un cadran facturé ('base'/'hp'/'hc').

        La *provision* fait foi, lissé ou non (ADR 0030 décision 2). Avant la
        facture, une Période au réel n'a pas encore reçu la sienne : on lit le
        mesuré, que le tampon y copiera — c'est ce que montre le montant prévu."""
        self.ensure_one()
        if self._a_tamponner() and not self._est_facturee_emise():
            mesure = {
                'base': self.energie_base_kwh,
                'hp': self.energie_hp_kwh,
                'hc': self.energie_hc_kwh,
            }
            return mesure[cadran]
        provision = {
            'base': self.provision_base_kwh,
            'hp': self.provision_hp_kwh,
            'hc': self.provision_hc_kwh,
        }
        return provision[cadran]

    def _composer_lignes(self, grille):
        """Compose les lignes de facture (``[(0, 0, vals)]``) de cette période.

        Lit le snapshot figé de la période, résout les prix via
        ``grille.composants()`` — l'unique règle d'assemblage (ADR 0029) — et
        ne garde que la projection : quantités du snapshot, sections, notes.
        Ne crée aucun ``account.move``.

        Puissance de l'abonnement (#78) : le tarif est **affine**
        (``prix_base_3kva + coef_kva × (puissance − 3)``, ADR 0018), donc
        prixer sur la **moyenne pondérée** du mesuré (``puissance_moyenne_kva``,
        contrat v3 #76) vaut la somme exacte des sous-périodes — un
        changement de puissance en cours de mois se facture juste sans
        découper la Période. Repli sur le snapshot
        ``puissance_souscrite_periode`` (ADR 0006) quand la moyenne est
        absente (Période saisie à la main, pull pas encore passé). Le
        libellé de la ligne suit la même valeur — il affiche la puissance
        **facturée**, jamais divergente du prix appliqué. Les conditions
        particulières restent inchangées : elles projettent la puissance
        **souscrite** de la Souscription vivante
        (``souscription._prix_documents``), pas ce calcul.
        """
        self.ensure_one()

        # Snapshot figé typé — ADR 0006 (pas de repli sur la souscription live)
        # et #14 (valeurs typées : aucun parsing à la facturation). La
        # puissance moyenne (mesuré, #76) prime quand elle est connue ; sinon
        # repli sur le snapshot souscrit (#78).
        puissance_kva = self.puissance_moyenne_kva or self.puissance_souscrite_periode
        coeff_pro_historise = self.coeff_pro_periode

        if not puissance_kva:
            raise UserError(f'Aucune puissance définie pour la période {self.mois_annee}')

        composants = grille.composants(
            self.type_tarif_periode,
            puissance_kva,
            coeff_pro=coeff_pro_historise,
            tarif_solidaire=self.tarif_solidaire_periode,
        )

        lines_vals = []

        # Unités de facturation (#304) : énergie en kWh, abonnement en jours,
        # posées sur la LIGNE (`product_uom_id`) et non sur le produit — Odoo
        # interdit de changer l'unité d'un produit déjà présent sur des écritures
        # comptabilisées (account `_check_uom_not_in_invoice`), et les produits
        # legacy facturent en kg. La ligne fixe l'affichage pour tous les
        # contrats, anciens comme neufs, sans jamais toucher `product.uom_id` ni
        # regénérer les factures déjà émises.
        uom_energie = self.env.ref('uom.product_uom_kwh')
        uom_abonnement = self.env.ref('uom.product_uom_day')

        # Section Abonnement
        lines_vals.append((0, 0, {'display_type': 'line_section', 'name': 'Abonnement'}))

        produit_abo = composants['abonnement']['produit']
        type_client = 'PRO' if coeff_pro_historise > 0 else 'PART'
        puissance_desc = f'{puissance_kva:g} kVA'  # :g supprime les .0 inutiles

        lines_vals.append(
            (
                0,
                0,
                {
                    'product_id': produit_abo.id,
                    'name': f'{produit_abo.name} {puissance_desc} {type_client}',
                    'quantity': self.jours,
                    'price_unit': composants['abonnement']['prix_jour'],
                    'product_uom_id': uom_abonnement.id,
                },
            )
        )

        # Note TURPE fixe sous l'abonnement
        if self.turpe_fixe > 0:
            lines_vals.append((0, 0, {'display_type': 'line_note', 'name': f'Dont turpe fixe: {self.turpe_fixe:.2f}€'}))

        # Section Énergie
        lines_vals.append((0, 0, {'display_type': 'line_section', 'name': 'Énergie'}))

        for composant in composants['energies']:
            lines_vals.append(
                (
                    0,
                    0,
                    {
                        'product_id': composant['produit'].id,
                        'name': composant['produit'].name,
                        'quantity': self._quantite_facturee(composant['cadran']),
                        'price_unit': composant['prix_kwh'],
                        'product_uom_id': uom_energie.id,
                    },
                )
            )

        # Note TURPE variable sous l'énergie
        if self.turpe_variable > 0:
            lines_vals.append(
                (0, 0, {'display_type': 'line_note', 'name': f'Dont turpe variable: {self.turpe_variable:.2f}€'})
            )

        return lines_vals

    # === Amorçage depuis le pull electricore (#77, ADR 0011/0019/0020) ===

    # Nature du contrat (`nature_index` de l'ObjetReleve) → nature Odoo du
    # Relevé (ADR 0020 §6) : réel/corrigé sont tous deux une mesure Enedis
    # (le "corrigé" est un réel révisé) ; le reste est une estimation.
    _NATURE_RELEVE = {'reel': 'reel', 'corrige': 'reel'}

    @api.model
    def _amorcer_depuis_meta(self, souscription, meta):
        """Mappe une `PeriodeMeta` (contrat v3, duck-typée) vers `create()`.

        Aucune table de traduction (ADR 0020) : les champs du contrat
        atterrissent sous leur nom. N'écrit rien de son propre chef — construit
        les vals et délègue à `create()`, qui applique le snapshot contractuel
        habituel (type_tarif, puissance…) par-dessus. `meta` n'a besoin que des
        attributs de `PeriodeMeta` (tests : un stub/namedtuple suffit).

        Une période `qualite='incalculable'` est créée quand même, énergies
        nulles : elle rejoint la pile « À la main ».
        """
        vals = {
            'souscription_id': souscription.id,
            'date_debut': fields.Date.to_date(meta.debut),
            'date_fin': fields.Date.to_date(meta.fin),
            **self._vals_atterrissage_v3(meta),
            'releve_ids': [(0, 0, self._releve_vals_depuis_objet(releve)) for releve in (meta.releves_utilises or [])],
        }
        return self.create(vals)

    @api.model
    def _creer_sans_donnee(self, souscription, mois):
        """Période du mois pour un contrat dont electricore ne dit rien (#405) :
        elle entre dans la pile au lieu de bloquer le mois. Bornes déduites du
        contrat, remplacées par celles d'Enedis dès qu'elles arrivent."""
        debut = fields.Date.to_date(mois).replace(day=1)
        fin = debut + relativedelta(months=1)
        if souscription.date_fin:
            fin = min(fin, souscription.date_fin + relativedelta(days=1))
        return self.create(
            {
                'souscription_id': souscription.id,
                'date_debut': max(debut, souscription.date_debut or debut),
                'date_fin': fin,
                'qualite': 'absente',
            }
        )

    def _releve_vals_depuis_objet(self, releve):
        """Mappe un `ObjetReleve` (contrat v3) vers les vals d'un
        `souscription.releve` enfant (ADR 0020 §6) : provenance conservée
        (`releve_externe_id`, `origine`), nature réel/corrigé → `reel`,
        estimé → `estime`. `famille_cadrans` (#139) atterrit tel quel — source
        autoritative du calendrier de comptage, `None` si electricore ne le
        connaît pas (mapping DI→famille côté electricore, rien à porter ici)."""
        return {
            'date': fields.Date.to_date(releve.date_releve),
            'nature': self._NATURE_RELEVE.get(releve.nature_index, 'estime'),
            'index_base': releve.index_base_kwh or 0,
            'index_hp': releve.index_hp_kwh or 0,
            'index_hc': releve.index_hc_kwh or 0,
            'index_hph': releve.index_hph_kwh or 0,
            'index_hpb': releve.index_hpb_kwh or 0,
            'index_hch': releve.index_hch_kwh or 0,
            'index_hcb': releve.index_hcb_kwh or 0,
            'releve_externe_id': releve.releve_id,
            'origine': releve.evenement or releve.origine_releve,
            'famille_cadrans': releve.famille_cadrans,
        }

    # Champs de l'atterrissage v3 rafraîchis EN BLOC par le pull (ADR 0030
    # décision 1, #235) — jamais d'énergie fraîche sur TURPE périmé : un seul
    # `write()`. Volontairement absents : `date_debut`/`date_fin`/
    # `ref_situation_contractuelle` (identité, jamais réécrite
    # par le pull) et `provision_*` (le facturé, jamais écrit par aucun canal
    # de pull).
    def _vals_atterrissage_v3(self, meta):
        return {
            'puissance_moyenne_kva': meta.puissance_moyenne_kva or 0.0,
            'energie_base_kwh': meta.energie_base_kwh or 0.0,
            'energie_hp_kwh': meta.energie_hp_kwh or 0.0,
            'energie_hc_kwh': meta.energie_hc_kwh or 0.0,
            'turpe_fixe': meta.turpe_fixe_eur or 0.0,
            'turpe_variable': meta.turpe_variable_eur or 0.0,
            'cta_eur': meta.cta_eur or 0.0,
            'taux_accise_eur_mwh': meta.taux_accise_eur_mwh or 0.0,
            'has_changement': bool(meta.has_changement),
            'qualite': meta.qualite or 'incalculable',
            'statut_communication': meta.statut_communication or False,
            'pdl_enedis': meta.pdl,
            'source_hash': meta.source_hash,
            **self._vals_signalements(meta),
            **self._vals_formule(meta),
            # Le compteur n'a compté qu'en Base une partie du mois : HP et HC sont partiels.
            'ventilation_incomplete': meta.ventilation_hp_hc_complete is False,
        }

    @api.model
    def _vals_formule(self, meta):
        """Formule fournisseur du mois (#416, electricore #783) : celle du premier jour
        de la Période. Un changement dans le mois ne joue qu'au mois suivant : il
        reste en alerte. Rien si Enedis ne la donne pas : la Période garde ce qu'elle a."""
        formule = FORMULES.get(meta.formule_tarifaire_fournisseur)
        if not formule:
            return {}
        vals = {'formule_enedis': formule, 'type_tarif_periode': formule, 'changement_formule': False}
        nouvelle = FORMULES.get(meta.nouvelle_formule_tarifaire_fournisseur)
        quand = meta.date_changement_formule_fournisseur
        if nouvelle and quand and nouvelle != formule:
            libelle = dict(self._fields['type_tarif_periode']._description_selection(self.env))[nouvelle]
            vals['changement_formule'] = f'{libelle} depuis le {fields.Date.to_date(quand).strftime("%d/%m/%Y")}'
        return vals

    def _vals_signalements(self, meta):
        """Signalements d'electricore sur ce contrat et ce mois (#416, electricore
        ADR-0060) : des faits, sans gravité ; la pile décide quoi en faire."""
        return {'signalements': [{'code': s.code, 'mesures': dict(s.mesures or {})} for s in meta.signalements or []]}

    def _rafraichir_depuis_meta(self, meta):
        """Rafraîchit une Période **déjà amorcée** depuis une nouvelle `meta`
        (#235, ADR 0030 décision 1) : appelée par
        `souscription.pull.meta.periodes.service` une fois l'empreinte jugée
        nouvelle et le verdict fiable (`réelle`/`estimée`) — cette méthode
        écrit **inconditionnellement**, la garde vit chez l'appelant.

        Écrase l'atterrissage réseau v3 **en bloc** (`_vals_atterrissage_v3`) —
        un seul `write()`, jamais d'énergie fraîche sur TURPE périmé. Passe
        par `write()` (pas d'écriture directe) : l'exemption ciblée du verrou
        de facturation (#14, cf. `_LOCKED_FIELDS`) rend cette écriture valide
        même sur une Période émise — c'est précisément ce qui réalise « le
        mesuré vivant » d'ADR 0030.

        Relevés : remplacés **en bloc** (le re-pull promis par ADR 0015) tant que
        la Période n'est pas facturée ; ensuite le relevé-justificatif est figé
        (verrou propre de `souscription.releve`)."""
        self.ensure_one()
        vals = self._vals_atterrissage_v3(meta)
        if self.qualite == 'absente':
            # Née sans donnée (#405), avec des bornes déduites du contrat :
            # celles d'Enedis prennent le relais.
            vals.update(date_debut=fields.Date.to_date(meta.debut), date_fin=fields.Date.to_date(meta.fin))
            if vals['qualite'] == 'incalculable':
                # Rien de mesuré à écrire : ne pas effacer une estimation saisie.
                vals = {champ: valeur for champ, valeur in vals.items() if not champ.startswith('energie_')}
        # Rien de mesuré avant : les énergies présentes sont une estimation saisie,
        # que la vraie donnée remplace en la laissant lisible (#408).
        if self.qualite in ('absente', 'incalculable'):
            remplacees = [
                f'{self._fields[champ].string} {self[champ]:g}'
                for champ in ('energie_base_kwh', 'energie_hp_kwh', 'energie_hc_kwh')
                if champ in vals and self[champ] and self[champ] != vals[champ]
            ]
            if remplacees:
                self.souscription_id.message_post(
                    body=_(
                        "Période %(mois)s : les données d'Enedis remplacent l'estimation saisie (%(estimation)s).",
                        mois=self.mois_annee,
                        estimation=', '.join(remplacees),
                    )
                )
        if self._est_facturee_emise():
            vals.pop('signalements')  # figés à l'émission, comme les relevés
            for champ in ('type_tarif_periode', 'formule_enedis', 'changement_formule'):
                vals.pop(champ, None)  # la formule facturée ne bouge plus
        else:
            vals['releve_ids'] = [(5, 0, 0)] + [
                (0, 0, self._releve_vals_depuis_objet(releve)) for releve in (meta.releves_utilises or [])
            ]
        self.write(vals)

    def _est_periode_cloture(self):
        """Cette Période est-elle la Période de clôture de sa Souscription —
        celle qui contient `date_fin` (dernier jour servi, ADR 0031 décision
        2) ? Porteur unique de ce prédicat de bornes (demi-ouvertes, bornes
        v3 brutes) — `souscription.souscription._periode_cloture()` ne fait
        que le projeter sur `periode_ids` pour désigner la Période. Vu côté
        Période plutôt que côté Souscription : évite d'y aller-retour pour
        une simple comparaison de bornes, sur le chemin chaud `_a_tamponner`."""
        self.ensure_one()
        sous = self.souscription_id
        return bool(
            sous.date_fin and self.date_debut and self.date_fin and self.date_debut <= sous.date_fin < self.date_fin
        )

    def _a_tamponner(self):
        """Cette Période reçoit-elle le tampon ``provision := energie`` à
        l'émission (#267, ADR 0030 décision 2) ? Contrat **non lissé** :
        toujours. Contrat **lissé** : jamais, SAUF pour la Période de
        **clôture** d'une souscription sortie (`date_fin` posé, ADR 0031
        décision 4, #248) — la dernière mensuelle d'un lissé se facture **au
        réel** comme n'importe quelle non-lissée. Factorisé hors de
        ``_tamponner_provision`` : ``_quantite_facturee`` et la pile « À la main »
        partagent ce prédicat."""
        self.ensure_one()
        return not self.lisse_periode or self._est_periode_cloture()

    def _tamponner_provision(self):
        """Fige ``provision_* := energie_*`` sur une Période au réel
        (``_a_tamponner``) : l'énergie facturée est la provision pour tout contrat
        (ADR 0030 décision 2), et le mesuré continue de vivre à côté. No-op pour un
        lissé hors clôture, dont la provision contractuelle est posée à la création.

        Appelée par ``_facturer``, avant que la facture n'existe : le verrou de
        ``write()`` protège donc de lui-même une Période déjà facturée."""
        self.ensure_one()
        if self._a_tamponner():
            self.write(
                {
                    'provision_hp_kwh': self.energie_hp_kwh,
                    'provision_hc_kwh': self.energie_hc_kwh,
                    'provision_base_kwh': self.energie_base_kwh,
                }
            )

    # Underscore délibéré : ferme la porte RPC externe, même idiome que
    # `sale.order._create_invoices` (décision du grill, amende la revue d'architecture).
    def _facturer(self):
        """Facture cette Période : fige la provision, compose les lignes, crée et
        émet la facture, demande l'envoi (#407). Tout ou rien, dans la transaction de
        l'appelant (`souscription._facturer`).

        La grille est celle active à la date de DÉBUT, la grille engagée
        (CONTEXT.md « Grille de prix ») : la Période est demi-ouverte et sa date de
        fin est déjà celle de la grille suivante. Les Refacturations en file sont
        prises par la première facture qui passe et y restent liées."""
        self.ensure_one()
        self._verifier_facturable()
        self._tamponner_provision()
        grille = self.env['grille.prix'].get_grille_active(self.date_debut, regime=self.regime_prix_periode)
        refacturations = self.souscription_id.refacturation_ids.filtered(lambda r: r.etat == 'a_refacturer')
        facture = self.env['account.move']._emettre_facture_energie(
            {
                'move_type': 'out_invoice',
                'partner_id': self.souscription_id.partner_id.id,
                'invoice_date': self.date_fin,
                'periode_id': self.id,
                'invoice_line_ids': self._composer_lignes(grille) + refacturations._composer_lignes_groupees(),
            }
        )
        refacturations.facture_id = facture
        return facture
