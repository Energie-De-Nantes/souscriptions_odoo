import logging

from dateutil.relativedelta import relativedelta
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from psycopg2 import OperationalError

_logger = logging.getLogger(__name__)


class Souscription(models.Model):
    _name = 'souscription.souscription'
    _description = 'Souscription Électricité'
    # mail.activity.mixin (#89) : porte l'alerte du poll quotidien des affaires
    # Enedis quand la Souscription n'a pas de demande de raccordement liée
    # (saisie manuelle) — sinon l'alerte est portée par la demande.
    _inherit = ['mail.thread', 'mail.activity.mixin', 'portal.mixin']

    name = fields.Char(string='Référence', required=True, copy=False, readonly=True, default='Nouveau')
    partner_id = fields.Many2one('res.partner', string='Souscripteur·trice')
    cotitulaires = fields.Many2many(
        'res.partner',
        'souscription_cotitulaire_rel',
        'souscription_id',
        'partner_id',
        string='Cotitulaires',
        help='Co-titulaires du contrat, au-delà du·de la souscripteur·rice principal·e.',
    )
    active = fields.Boolean(string='Active', default=True)

    date_debut = fields.Date(string='Début de la souscription')
    date_fin = fields.Date(string='Fin de la souscription')
    facture_ids = fields.One2many(
        'account.move', compute='_compute_factures_via_periodes', string='Factures', store=False
    )
    facture_count = fields.Integer(string='Nombre de factures', compute='_compute_facture_count')
    periode_ids = fields.One2many('souscription.periode', 'souscription_id', string='Périodes de facturation')
    refacturation_ids = fields.One2many('souscription.refacturation', 'souscription_id', string='Refacturations')
    regularisation_ids = fields.One2many('souscription.regularisation', 'souscription_id', string='Régularisations')
    regularisation_count = fields.Integer(string='Nombre de régularisations', compute='_compute_regularisation_count')
    consentement_ids = fields.One2many('souscription.consentement', 'souscription_id', string='Journal des actes')
    # Données métier

    ## Utiles facturation
    pdl = fields.Char(string='pdl')
    lisse = fields.Boolean(string='Lissé', default=False)
    puissance_souscrite = fields.Selection(
        selection=[
            ('3', '3 kVA'),
            ('6', '6 kVA'),
            ('9', '9 kVA'),
            ('12', '12 kVA'),
            ('15', '15 kVA'),
            ('18', '18 kVA'),
            ('24', '24 kVA'),
            ('30', '30 kVA'),
            ('36', '36 kVA'),
        ],
        string='Puissance souscrite (kVA)',
        tracking=True,
    )
    puissance_hors_grille = fields.Char(
        string='Puissance hors grille',
        tracking=True,
        help='Au-delà de 36 kVA (C4) la grille ne sait pas prixer : indiquer les puissances telles '
        "qu'elles doivent s'imprimer. Les lignes de facture s'écrivent à la main.",
    )
    puissance_affichee = fields.Char(string='Puissance', compute='_compute_puissance_affichee')
    provision_mensuelle_kwh = fields.Float(
        string='Provision mensuelle (kWh)',
        help='Énergie estimée mensuelle à facturer si lissage activé (tarif Base).',
        tracking=True,
    )
    provision_hp_kwh = fields.Float(
        string='Provision HP mensuelle (kWh)',
        help='Énergie estimée mensuelle Heures Pleines si lissage activé (tarif HP/HC).',
        tracking=True,
    )
    provision_hc_kwh = fields.Float(
        string='Provision HC mensuelle (kWh)',
        help='Énergie estimée mensuelle Heures Creuses si lissage activé (tarif HP/HC).',
        tracking=True,
    )
    type_tarif = fields.Selection(
        [('base', 'Base'), ('hphc', 'Heures Pleines / Heures Creuses')],
        default='base',
        string='Type de tarif',
        required=True,
        tracking=True,
    )
    tarif_solidaire = fields.Boolean(string='Tarif solidaire', default=False, tracking=True)

    # Régime de prix (CONTEXT.md « Régime de prix », « Tarif Moulin ») : quel
    # barème s'applique. Orthogonal au Tarif solidaire (isolation comptable) et
    # à la Majoration PRO (surcoût %) : les trois axes se composent librement
    # jusqu'à la ligne de facture. Le Moulin ne change QUE le prix via la
    # Grille — fiscalité et comptes restent ceux du standard (le solidaire, lui,
    # isole comptablement — ADR 0013).
    regime_prix = fields.Selection(
        [('standard', 'Standard'), ('moulin', 'Moulin')],
        string='Régime de prix',
        default='standard',
        required=True,
        tracking=True,
        help='Barème appliqué à cette Souscription. Sélectionne la Grille de '
        'prix par (régime, date) — aucun produit dédié : seul le prix change.',
    )

    # Calendrier de comptage du compteur (cadrans réseau mesurés) — source
    # Configuration Enedis / electricore. Orthogonal au type de tarif facturé
    # (ADR 0005). Détermine le niveau de saisie de l'énergie sur les périodes.
    config_cadrans = fields.Selection(
        [('base', 'Base (mono-index)'), ('hp_hc', 'HP/HC'), ('4_cadrans', '4 cadrans saisonniers')],
        string='Calendrier de comptage',
        help='Cadrans réseau mesurés par le compteur (Configuration Enedis). '
        "Détermine la granularité saisissable de l'énergie, indépendamment "
        'du type de tarif facturé.',
    )

    motif_facturation_manuelle = fields.Char(
        string='Facturer à la main',
        tracking=True,
        help='Vide : facturation automatique. Rempli (C4, accord particulier…) : chaque période de ce '
        'contrat attend une vérification humaine, avec ce motif.',
    )

    ## Utiles paiement

    mode_paiement = fields.Selection(
        [
            ('prelevement', 'Prélèvement'),
            ('monnaie_locale', 'Monnaie locale'),
            ('especes', 'Espèces'),
            ('virement', 'Virement'),
            ('cheque', 'Chèque'),
        ],
        string='Mode de paiement',
        tracking=True,
    )

    # Coefficient PRO personnalisé
    coeff_pro = fields.Float(
        'Majoration PRO (%)',
        default=0.0,
        digits=(5, 2),
        help='Majoration en % appliquée au tarif de base (0% pour les particuliers)',
        tracking=True,
    )

    # Critère « pro » du repo (cf. _prix_engages) — exposé pour l'invisibilité
    # de coeff_pro dans la vue formulaire.
    partner_is_company = fields.Boolean(related='partner_id.is_company')

    # Chèques énergie du·de la souscripteur·rice : rattachés au partner, pas à
    # la Souscription (ADR 0026, l'imputation FIFO cherche par partner_id) —
    # projection lecture seule pour la fiche.
    cheque_energie_ids = fields.Many2many(
        'souscription.cheque_energie',
        string='Chèques énergie',
        compute='_compute_cheque_energie_ids',
        help='Chèques énergie du·de la souscripteur·rice (rattachés au partner, ADR 0026).',
    )

    @api.depends('partner_id')
    def _compute_cheque_energie_ids(self):
        Cheque = self.env['souscription.cheque_energie']
        for souscription in self:
            souscription.cheque_energie_ids = (
                Cheque.search([('partner_id', '=', souscription.partner_id.id)]) if souscription.partner_id else Cheque
            )

    ## Informations
    ref_compteur = fields.Char(string='Référence compteur')
    # Champ d'atterrissage migration (#106, ADR 0023) : adresse du point de
    # livraison, distincte de l'adresse du·de la souscripteur·rice
    # (`partner_id`) — le PDL peut être ailleurs (locatif, second logement...).
    adresse_pdl = fields.Text(
        string='Adresse du PDL',
        help="Adresse du point de livraison, distincte de l'adresse du·de la souscripteur·rice.",
    )

    # Identité électricore (ADR 0010, ADR 0020 §3, ADR 0021). `ref_situation_contractuelle`
    # est la clé d'articulation du pull de méta-périodes (RSC, unique par couple
    # PDL/usager·ère) ; `id_affaire` est l'amorce de réconciliation (référence
    # d'affaire Enedis, connue tôt et non ambiguë). `id_affaire` est recopié depuis
    # raccordement.demande à la création (#87) ; la RSC est acquise par le poll
    # quotidien ou l'action manuelle (#88/#89) — écriture restreinte au groupe
    # gestionnaire (ADR 0021 §5), c'est l'échappatoire quand Enedis/electricore
    # déraille.
    ref_situation_contractuelle = fields.Char(
        string='RSC (référence situation contractuelle)',
        tracking=True,
        help="Clé d'articulation du pull de méta-périodes electricore, unique par "
        'couple PDL/usager·ère. Non affichée dans SGE : acquise par le poll quotidien '
        'des affaires Enedis, ou saisissable à la main (groupe gestionnaire) quand '
        'le suivi automatique déraille.',
    )
    id_affaire = fields.Char(
        string="N° d'affaire Enedis",
        tracking=True,
        help="Référence d'affaire Enedis, renvoyée dès la demande de raccordement. "
        'Amorce de réconciliation (audit + ré-résolution de la RSC) — recopiée '
        'depuis raccordement.demande à la création, corrigeable ensuite (rattrapage de typo).',
    )
    id_affaire_date_saisie = fields.Date(
        string="Date de saisie de l'id_Affaire",
        help="Date de saisie de l'id_Affaire — recopiée depuis raccordement.demande à la "
        'création, ré-amorcée à chaque correction. Amorce le délai de grâce du poll '
        'quotidien des affaires Enedis (#89).',
    )
    etat = fields.Selection(
        [
            ('en_instance', 'En instance'),
            ('en_service', 'En service'),
            ('en_attente_cloture', 'En attente de clôture'),
            ('resiliee', 'Résiliée'),
        ],
        string='État',
        compute='_compute_etat',
        store=True,
        tracking=True,
        help='Cycle de vie calculé depuis les faits (ADR 0021, ADR 0031), jamais saisi : '
        '*en instance* (RSC absente, non facturable), *en service* (RSC acquise, '
        'facturable), *en attente de clôture* (date de fin passée, clôture non '
        'soldée — la file des sorties à traiter), *résiliée* (clôture soldée). '
        'Se corrige par le fait (la RSC, le C15 de sortie), jamais par ce champ.',
    )
    motif_resolution_rsc = fields.Char(
        string='Motif dernière résolution RSC',
        help='Motif renvoyé par electricore (contrat RSC) quand la dernière tentative '
        "de résolution (poll ou manuelle, #88/#89) n'a pas renvoyé de RSC. Effacé dès "
        'que la RSC est résolue.',
    )
    date_derniere_resolution_rsc = fields.Date(
        string='Date de dernière résolution RSC',
        help='Date de la dernière tentative de résolution RSC (#88/#89), succès ou échec.',
    )

    # Une RSC identifie un contrat unique (#15, ADR 0010) : deux souscriptions
    # successives sur un même PDL portent des RSC différentes, et le pull clé
    # sur RSC ne peut pas être ambigu. Les NULL (en instance) ne se gênent pas
    # entre eux (sémantique UNIQUE de Postgres).
    _rsc_unique = models.Constraint(
        'UNIQUE(ref_situation_contractuelle)',
        'Cette RSC est déjà portée par une autre souscription — une RSC identifie un contrat unique.',
    )

    @api.depends(
        'ref_situation_contractuelle',
        'date_fin',
        'periode_ids.date_debut',
        'periode_ids.date_fin',
        'periode_ids.facture_id',
        'periode_ids.facture_legacy_ref',
        'periode_ids.legacy_regularisee',
        'periode_ids.lisse_periode',
        'periode_ids.regularisation_id',
    )
    def _compute_etat(self):
        today = fields.Date.context_today(self)
        for sous in self:
            if sous.date_fin and sous.date_fin < today:
                sous.etat = 'resiliee' if sous._cloture_soldee() else 'en_attente_cloture'
            elif sous.ref_situation_contractuelle:
                sous.etat = 'en_service'
            else:
                sous.etat = 'en_instance'

    def _periode_cloture(self):
        """La Période mensuelle contenant `date_fin` (dernier jour servi,
        ADR 0031 décision 2). Projection de sélection : le prédicat de bornes
        vit côté Période (`souscription.periode._est_periode_cloture()`, seul
        porteur) — ici on ne fait que le filtrer sur `periode_ids`."""
        self.ensure_one()
        if not self.date_fin:
            return self.env['souscription.periode']
        return self.periode_ids.filtered(lambda p: p._est_periode_cloture())[:1]

    def _cloture_soldee(self):
        """Prédicat de faits « clôture soldée » (ADR 0031 décision 3, #247) :
        la Période contenant `date_fin` est facturée ET (une Régularisation
        de clôture est émise OU rien à solder). Aucun statut à la main.

        « Émise » : `periode.regularisation_id` n'est posé que par
        `souscription.regularisation._solder_provisions()`, à l'émission de la
        facture : le champ trace donc exactement le fait « une Régularisation qui
        couvre cette Période a été émise ».

        « Rien à solder » : non-lissé (écarts nuls par construction — le
        tampon de facturation pose `provision := energie` à chaque
        facturation, #234) ou résilié migré déjà réglé avant bascule (mois
        « régularisée », `legacy_regularisee`, ADR 0023/PRD #207).
        """
        self.ensure_one()
        periode = self._periode_cloture()
        if not periode:
            return False
        if not (periode.facture_id or periode.facture_legacy_ref):
            return False
        if periode.regularisation_id:
            return True
        return not periode.lisse_periode or periode.legacy_regularisee

    @api.depends('puissance_souscrite', 'puissance_hors_grille')
    def _compute_puissance_affichee(self):
        for souscription in self:
            souscription.puissance_affichee = souscription.puissance_hors_grille or (
                f'{souscription.puissance_souscrite} kVA' if souscription.puissance_souscrite else ''
            )

    @api.constrains('puissance_souscrite', 'puissance_hors_grille', 'motif_facturation_manuelle')
    def _check_puissance(self):
        for souscription in self:
            if bool(souscription.puissance_souscrite) == bool(souscription.puissance_hors_grille):
                raise ValidationError(
                    f'{souscription.name} : renseignez la puissance souscrite, ou une puissance hors grille, pas les deux.'
                )
            if souscription.puissance_hors_grille and not souscription.motif_facturation_manuelle:
                raise ValidationError(
                    f'{souscription.name} : une puissance hors grille se facture à la main, indiquez le motif.'
                )

    @api.model
    def souscriptions_concernees(self, mois):
        """Périmètre de campagne (CONTEXT.md « Périmètre de campagne ») : les
        Souscriptions concernées par le mois `M`, par recouvrement de
        l'intervalle de service avec `M` sur les dates propres de la
        Souscription — RSC acquise ET `date_debut <= dernier jour de M` ET
        (`date_fin` vide OU `date_fin >= premier jour de M`).

        Point unique du prédicat : la Campagne (`_souscriptions_facturables`)
        et la méthode-données du pull méta-périodes le consomment tous les
        deux, pour ne jamais diverger. Historique et figé par le mois — à
        distinguer de `etat == 'en_service'`, un instantané vivant
        (aujourd'hui), qui sur-compte les Souscriptions entrées après `M` et
        sous-compte celles résiliées depuis (ADR 0025)."""
        premier_jour = fields.Date.to_date(mois).replace(day=1)
        dernier_jour = premier_jour + relativedelta(day=31)
        return self.search(
            [
                ('ref_situation_contractuelle', '!=', False),
                ('date_debut', '<=', dernier_jour),
                '|',
                ('date_fin', '=', False),
                ('date_fin', '>=', premier_jour),
            ]
        )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('ref_situation_contractuelle') and not self._peut_ecrire_rsc():
                raise AccessError(self._MESSAGE_RSC_RESTREINTE)
            if vals.get('name', 'Nouveau') == 'Nouveau':
                vals['name'] = self.env['ir.sequence'].next_by_code('souscription.sequence') or 'Nouveau'
            # Amorçage du calendrier de comptage tant qu'electricore ne l'alimente
            # pas (#12) : par défaut aligné sur le type de tarif.
            if not vals.get('config_cadrans'):
                vals['config_cadrans'] = '4_cadrans' if vals.get('type_tarif') == 'hphc' else 'base'
            # id_Affaire saisi/corrigé (#87) : date de saisie auto-stampée, sauf
            # si le vals la fixe explicitement (recopie depuis la demande, tests
            # antidatant la grâce du poll #89).
            if vals.get('id_affaire') and not vals.get('id_affaire_date_saisie'):
                vals['id_affaire_date_saisie'] = fields.Date.context_today(self)
        return super().create(vals_list)

    @api.model
    def naitre_depuis_demande(self, demande):
        """Naissance d'une Souscription à l'acceptation d'un raccordement
        (#218, PRD #215 tranche 3/3). CONTEXT.md « Raccordement » : « naître
        d'une demande » est un événement du domaine — la Souscription en
        devient propriétaire, la demande reste un intake transitoire. Porte
        **tous** les invariants de naissance : mapping des champs (provisions
        selon `type_tarif`, cotitulaires, `id_affaire` + date de saisie,
        `coeff_pro`), naissance lissée, octroi du portail, journalisation des
        actes (ADR 0027 : consentements RGPD par finalité, acceptation CGV et
        renonciation horodatées à la date de signature — pas de date de
        signature, pas d'acte).

        Hors de `create()` (invariant du #218) : migration et imports créent
        des Souscriptions sans déclencher ces effets.

        Args:
            demande: `raccordement.demande` déjà pourvue de son `partner_id`
                (l'intake — création/dédup du partner, banque, mandat SEPA —
                reste la responsabilité de l'appelant, cf.
                `raccordement.demande._create_odoo_entries`).

        Returns:
            La Souscription créée, en instance.
        """
        souscription_vals = {
            'partner_id': demande.partner_id.id,
            'pdl': demande.pdl,
            'date_debut': demande.date_debut_souhaitee,
            'puissance_souscrite': demande.puissance_souscrite,
            'type_tarif': demande.type_tarif,
            'tarif_solidaire': demande.tarif_solidaire,
            'mode_paiement': demande.mode_paiement,
            'lisse': True,  # Naissance toujours lissée.
            # Cotitulaires captés à l'adhésion → la Souscription en devient
            # propriétaire (ADR 0016). Les actes d'adhésion (acceptation CGV,
            # renonciation) ne sont plus recopiés en champs plats : ils sont
            # journalisés ci-dessous (ADR 0027).
            'cotitulaires': [(6, 0, demande.cotitulaires.ids)],
            # Identité electricore (ADR 0010/0021) : id_Affaire recopié comme
            # amorce de réconciliation, avec sa date de saisie (grâce du poll #89).
            'id_affaire': demande.id_affaire,
            'id_affaire_date_saisie': demande.id_affaire_date_saisie,
            # Majoration PRO négociée par le Collège (#101, ADR 0022 §7).
            'coeff_pro': demande.coeff_pro,
        }

        # Provisions selon le type de tarif.
        if demande.type_tarif == 'base':
            souscription_vals['provision_mensuelle_kwh'] = demande.provision_mensuelle_kwh
        else:  # HP/HC
            souscription_vals['provision_hp_kwh'] = demande.provision_hp_kwh
            souscription_vals['provision_hc_kwh'] = demande.provision_hc_kwh

        souscription = self.create(souscription_vals)

        # Accès portail donné dès l'onboarding : le·la souscripteur·trice reçoit
        # l'invitation à activer son espace usager·ère (Odoo ne le fait pas seul).
        souscription._octroyer_acces_portail()

        # Journal des actes (ADR 0017/0027) : capture back-office (preuve
        # faible), tracée comme telle ; l'acte réel du·de la souscripteur·rice
        # viendra du formulaire public (#62).
        source = f'Raccordement {demande.name} (back-office)'

        # Consentements RGPD : une finalité cochée = un acte 'donné'.
        if demande.consent_conso_quotidienne:
            souscription.enregistrer_consentement('conso_quotidienne', source=source)
        if demande.consent_courbe_charge:
            souscription.enregistrer_consentement('courbe_charge', source=source)

        # Actes d'adhésion irrévocables : journalisés (pas recopiés en champs
        # plats, ADR 0027) — l'horodatage de la ligne EST la date de signature
        # saisie sur la demande. Sans date de signature, aucun acte n'est
        # journalisé (pas d'acte = pas de preuve) : une demande peut être close
        # avant que l'adhésion soit signée.
        if demande.date_validation:
            horodatage = fields.Datetime.to_datetime(demande.date_validation)
            souscription.enregistrer_consentement('acceptation_cgv', source=source, date_consentement=horodatage)
            if demande.renonce_retractation:
                souscription.enregistrer_consentement(
                    'renonciation_retractation', source=source, date_consentement=horodatage
                )

        return souscription

    def _octroyer_acces_portail(self):
        """Donne l'accès portail au·à la souscripteur·trice.

        Odoo ne le fait pas par défaut : un contact n'a aucun login. On réutilise
        le wizard standard « Grant portal access » (crée le user portail + envoie
        l'email d'invitation). Appelé depuis l'onboarding raccordement uniquement
        (`naitre_depuis_demande`), pas depuis `create()` — sinon tests, imports et
        synchro electricore déclencheraient des invitations en masse.
        Idempotent : partenaires déjà portail/interne ignorés (`is_portal`/
        `is_internal`), user portail archivé réactivé, sans email ignoré. Un échec
        (email en doublon…) n'annule pas la souscription.
        """
        partners = self.partner_id.filtered('email')
        if not partners:
            return
        wizard = self.env['portal.wizard'].with_context(active_ids=partners.ids).sudo().create({})
        for wu in wizard.user_ids:
            if wu.is_portal or wu.is_internal:
                continue
            try:
                wu.action_grant_access()
            except Exception as e:  # noqa: BLE001 — un souci portail ne bloque pas la souscription
                _logger.warning('Accès portail non octroyé pour %s : %s', wu.partner_id.display_name, e)

    def _compute_access_url(self):
        """URL portail de la souscription (portal.mixin) → route custom."""
        super()._compute_access_url()
        for souscription in self:
            souscription.access_url = f'/my/souscription/{souscription.id}'

    def action_apercu_portail(self):
        """Bouton « Aperçu » : ouvre la page portail du·de la souscripteur·rice
        (URL signée par access_token) sans se connecter en tant que client."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_url',
            'url': self.get_portal_url(),
            'target': 'new',
        }

    @api.depends('facture_ids')
    def _compute_facture_count(self):
        for sous in self:
            sous.facture_count = len(sous.facture_ids)

    @api.depends('regularisation_ids')
    def _compute_regularisation_count(self):
        for sous in self:
            sous.regularisation_count = len(sous.regularisation_ids)

    def _regularisation_brouillon(self):
        """Trouve ou crée LA Régularisation **brouillon** de cette
        Souscription — jamais deux simultanées. Source unique, partagée par
        le bouton « Régulariser » (#236) et la Régularisation de clôture
        pilotée par la Campagne (`regulariser_clotures`, #248, ADR 0031
        décision 4)."""
        self.ensure_one()
        regularisation = self.regularisation_ids.filtered(lambda r: r.etat == 'brouillon')[:1]
        if not regularisation:
            regularisation = self.env['souscription.regularisation'].create({'souscription_id': self.id})
        return regularisation

    def action_regulariser(self):
        """Bouton « Régulariser » (#236, tranche 4 du PRD #231) : trouve ou
        crée la Régularisation **brouillon** de cette Souscription puis la
        recalcule (refresh du mesuré + candidats, ADR 0030 décision 4) —
        recalculable à volonté, jamais deux brouillons simultanés. Une fois
        une Régularisation facturée (`etat == 'facturee'`, tranche 5, #237),
        elle est verrouillée (`_recalculer` refuse) : ce bouton en ouvre alors
        une **nouvelle** plutôt que de heurter le verrou."""
        self.ensure_one()
        regularisation = self._regularisation_brouillon()
        regularisation._recalculer()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Régularisation',
            'res_model': 'souscription.regularisation',
            'res_id': regularisation.id,
            'view_mode': 'form',
        }

    def action_voir_factures(self):
        """Bouton stat « N Factures » de la button box (#199) : ouvre la liste
        des factures d'énergie liées à cette Souscription via ses Périodes
        (`facture_ids`, ADR 0004 — la Période porte le lien unique vers la
        Facture)."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Factures',
            'res_model': 'account.move',
            'view_mode': 'list,form',
            'domain': [('id', 'in', self.facture_ids.ids)],
        }

    _MESSAGE_RSC_RESTREINTE = (
        'La RSC (référence situation contractuelle) ne peut être modifiée que par '
        'un·e gestionnaire Souscriptions, ou par la résolution automatique (#88/#89).'
    )

    def _peut_ecrire_rsc(self):
        """Écriture RSC restreinte (#87, ADR 0021 §5) : gestionnaire, ou
        résolution automatique (poll/bouton, #88/#89) via la clé de contexte
        `rsc_automatisme` — la RSC vient alors d'electricore, pas d'une saisie
        manuelle."""
        return bool(self.env.context.get('rsc_automatisme')) or self.env.user.has_group(
            'souscriptions_odoo.group_souscriptions_manager'
        )

    def write(self, vals):
        if 'ref_situation_contractuelle' in vals and not self._peut_ecrire_rsc():
            raise AccessError(self._MESSAGE_RSC_RESTREINTE)
        if vals.get('id_affaire') and 'id_affaire_date_saisie' not in vals:
            vals = dict(vals, id_affaire_date_saisie=fields.Date.context_today(self))

        reglages_avant = {s: s._reglages_periode() for s in self}

        # RSC nouvellement acquise (#90) : la demande liée avance à « En
        # service » — que la RSC vienne du poll (#89) ou d'une saisie
        # manuelle (#87), l'automatisme s'accroche au fait, pas au canal.
        rsc_avant = (
            {s.id: s.ref_situation_contractuelle for s in self} if 'ref_situation_contractuelle' in vals else None
        )

        res = super().write(vals)

        if rsc_avant is not None:
            nouvellement_resolues = self.filtered(lambda s: s.ref_situation_contractuelle and not rsc_avant.get(s.id))
            nouvellement_resolues._avancer_demande_valide_sge()

        # Corriger le contrat suffit (#416) : ses Périodes non facturées suivent.
        # Pas une recopie d'Enedis : elle dit l'état d'aujourd'hui, pas celui du mois.
        for sous, avant in reglages_avant.items():
            if self.env.context.get('recopie_enedis'):
                break
            apres = sous._reglages_periode()
            if apres != avant:
                sous.periode_ids._suivre_contrat(avant, apres)

        return res

    def _reglages_periode(self):
        """Ce que le contrat recopie sur ses Périodes : à leur création, puis à
        chaque changement tant qu'elles ne sont pas facturées (#416). Source unique,
        valeurs typées (#14) : la facturation les lit sans parsing."""
        self.ensure_one()
        base = self.type_tarif == 'base'
        provisions = self._provisions_cadrans() if self.lisse else dict.fromkeys(('base', 'hp', 'hc'), 0.0)
        return {
            'pdl': self.pdl,
            'ref_situation_contractuelle': self.ref_situation_contractuelle,
            'config_cadrans': self.config_cadrans or ('base' if base else '4_cadrans'),
            'type_tarif_periode': self.type_tarif,
            'puissance_souscrite_periode': float(self.puissance_souscrite or 0),
            'lisse_periode': self.lisse,
            'tarif_solidaire_periode': self.tarif_solidaire,
            'regime_prix_periode': self.regime_prix,
            # Arrondi comme en base : comparé plus tard à la copie de la Période.
            'coeff_pro_periode': round(self.coeff_pro, 2),
            'lignes_a_la_main': bool(self.puissance_hors_grille),
            'provision_base_kwh': provisions['base'] if base else 0.0,
            'provision_hp_kwh': 0.0 if base else provisions['hp'],
            'provision_hc_kwh': 0.0 if base else provisions['hc'],
        }

    def _avancer_demande_valide_sge(self):
        """Auto-move (#90, reciblé #100 ADR 0022 §3 — pas de RSC sans C15
        d'effectivité, RSC résolue ≡ validé sur SGE) : la demande liée avance
        à « Validé sur SGE », seulement si elle est encore en amont (jamais
        de recul), avec trace au chatter de la demande."""
        stage = self.env.ref('souscriptions_odoo.stage_valide_sge', raise_if_not_found=False)
        if not stage:
            return
        for sous in self:
            demande = sous._demande_liee()
            if not demande or demande.stage_id.sequence >= stage.sequence:
                continue
            demande.with_context(raccordement_automove=True).stage_id = stage.id
            demande.message_post(
                body=f'Étape avancée automatiquement à « Validé sur SGE » (RSC {sous.ref_situation_contractuelle} acquise).'
            )

    def action_resoudre_rsc_maintenant(self):
        """Bouton « résoudre la RSC maintenant » (#88) : résout la RSC des
        Souscriptions sélectionnées via le service electricore, en un seul
        appel batch même pour une seule Souscription. Idempotent : seule une
        Souscription *en instance* est ciblée — une Souscription déjà *en
        service* ou *résiliée* n'est jamais re-ciblée, même en lot depuis la
        vue liste (#136, même garde que le poll quotidien #89) — aucun appel
        si le lot filtré est vide."""
        cibles = self.filtered(lambda s: s.etat == 'en_instance')
        if not cibles:
            return
        sans_affaire = cibles.filtered(lambda s: not s.id_affaire)
        if sans_affaire:
            raise UserError(
                f'Impossible de résoudre la RSC : id_Affaire manquant sur : {", ".join(sans_affaire.mapped("name"))}.'
            )
        cibles._resoudre_rsc()

    def _resoudre_rsc(self):
        """Résout `self` en un seul appel batch via le service electricore
        (#88) et applique le mapping des motifs du contrat RSC (xor
        `ref_situation_contractuelle`/`error`) : succès -> RSC écrite
        (bascule *en service* + trace au chatter, #87) ; motif -> stocké
        avec la date de tentative, visible sur la Souscription. Ne filtre
        pas `self` : à l'appelant de ne cibler que ce qui doit l'être
        (idempotence du bouton, ciblage du poll #89)."""
        if not self:
            return
        resultats = self.env['souscription.rsc.service'].resoudre(self.mapped('id_affaire'))
        today = fields.Date.context_today(self)
        for sous in self:
            resultat = resultats.get(sous.id_affaire)
            if resultat is None:
                continue  # ne devrait pas arriver (contrat : une réponse par entrée)
            if resultat.ref_situation_contractuelle:
                sous.with_context(rsc_automatisme=True).write(
                    {'ref_situation_contractuelle': resultat.ref_situation_contractuelle}
                )
                sous.write({'motif_resolution_rsc': False, 'date_derniere_resolution_rsc': today})
                sous.message_post(body=f'RSC résolue par electricore : {resultat.ref_situation_contractuelle}')
            else:
                sous.write({'motif_resolution_rsc': resultat.error, 'date_derniere_resolution_rsc': today})

    # --- Pull des sorties C15 (#246, ADR 0031 décisions 1-2) ---

    def _pull_sorties_c15_donnees(self):
        """Méthode-données du pull des sorties C15 (#341, ADR 0036 décision
        13) : scope (toutes les Souscriptions non résiliées à RSC résolue,
        quelle que soit la sélection de la liste — même indépendance au
        recordset appelant que le pull des prestations F15) + appel au
        service, `souscription.pull.meta.periodes.service.pull_sorties`.
        `date_fin` en sort à auteur unique (ADR 0031), jamais saisie à la
        main.

        Returns:
            tuple[list[str], list[str], list[str], list[tuple]] : `(ecrites,
            corrigees, inchangees, erreurs)`, même gabarit que les deux
            autres pulls (méta-périodes, sync F15) — consommé par le bouton
            `action_tirer_sorties_c15` (toast) et par tout appelant non-UI
            (passage du matin, tests). `erreurs` porte des triplets
            `(libellé, res_model, res_id)` (#366) — les trois autres listes
            restent des libellés simples."""
        perimetre = self.search([('etat', '!=', 'resiliee'), ('ref_situation_contractuelle', '!=', False)])
        return self.env['souscription.pull.meta.periodes.service'].pull_sorties(perimetre)

    def _toast_sorties_c15(self, ecrites, corrigees, inchangees, erreurs):
        """Toast du pull des sorties C15 (#341) — extrait de
        `action_tirer_sorties_c15` pour être réutilisé tel quel par
        `souscription.campagne.facturation.action_pull_sorties_c15` (#366) :
        la Campagne poste le récapitulatif au journal SANS dupliquer ce
        toast, en appelant `_pull_sorties_c15_donnees` puis ce même
        formatage."""
        message = _(
            'Sorties C15 : %(ecrites)s date(s) de fin écrite(s), %(corrigees)s corrigée(s), '
            '%(inchangees)s inchangée(s), %(erreurs)s en erreur.',
            ecrites=len(ecrites),
            corrigees=len(corrigees),
            inchangees=len(inchangees),
            erreurs=len(erreurs),
        )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Sync sorties C15'),
                'message': message,
                'type': 'warning' if erreurs else 'success',
                'sticky': False,
            },
        }

    def action_tirer_sorties_c15(self):
        """Bouton autonome (motif sync F15, cf.
        `souscription.refacturation.synchroniser_depuis_electricore`) :
        emballe `_pull_sorties_c15_donnees` en toast (#341, ADR 0036 décision
        13) — aucune couture réseau ici, seuls les comptes traversent la
        frontière UI. Le câblage dans l'ordre de la campagne relève de la
        tranche 3 du chantier #21."""
        ecrites, corrigees, inchangees, erreurs = self._pull_sorties_c15_donnees()
        return self._toast_sorties_c15(ecrites, corrigees, inchangees, erreurs)

    # --- Poll quotidien des affaires Enedis (#89, ADR 0021 §3-4) ---

    _DELAI_GRACE_INCONNUE_JOURS = 3
    _ACTIVITY_SUMMARY_RSC = 'Anomalie affaire Enedis (RSC)'

    @api.model
    def _cron_poll_affaires_enedis(self):
        """Cron quotidien : cible les Souscriptions en instance à id_Affaire
        renseigné, non archivées — indépendamment de l'existence d'une
        demande, donc les Souscriptions saisies à la main sont couvertes.
        Un seul appel batch. Échec réseau/service : skip silencieux total
        (aucun état modifié, aucune activité), nouvel essai au poll suivant."""
        cibles = self.search([('etat', '=', 'en_instance'), ('id_affaire', '!=', False), ('active', '=', True)])
        if not cibles:
            return
        try:
            cibles._resoudre_rsc()
        except Exception:
            _logger.warning('Poll RSC : échec réseau/service, nouvel essai au poll suivant.', exc_info=True)
            return
        cibles._appliquer_alertes_rsc()

    def _appliquer_alertes_rsc(self):
        """Mapping des motifs -> alerte (#89, ADR 0021 §4) pour les
        Souscriptions venant d'être poll-ées. *Résolue* : lève toute alerte
        (attente silencieuse). *Connue sans C15* : attente silencieuse,
        c'est l'état normal du suivi. *Inconnue* : tolérée
        `_DELAI_GRACE_INCONNUE_JOURS` jours depuis la saisie de l'id_Affaire,
        puis alerte. *Ambiguë* : alerte immédiate. Une alerte n'est jamais
        recréée tant qu'elle persiste ; elle se lève dès que le motif
        disparaît."""
        today = fields.Date.context_today(self)
        for sous in self:
            if sous.etat == 'en_service':
                sous._lever_alerte_rsc()
                continue
            motif = sous.motif_resolution_rsc or ''
            if motif.startswith('Résolution ambiguë'):
                sous._signaler_alerte_rsc()
            elif motif.startswith('Affaire inconnue'):
                saisie = sous.id_affaire_date_saisie
                en_grace = bool(saisie) and (today - saisie).days <= sous._DELAI_GRACE_INCONNUE_JOURS
                if en_grace:
                    sous._lever_alerte_rsc()
                else:
                    sous._signaler_alerte_rsc()
            else:  # « connue sans C15 » ou motif inattendu : attente silencieuse
                sous._lever_alerte_rsc()

    def _demande_liee(self):
        """La demande de raccordement ayant engendré `self`, s'il y en a une
        (les Souscriptions saisies à la main n'en ont pas)."""
        self.ensure_one()
        return self.env['raccordement.demande'].search([('souscription_id', '=', self.id)], limit=1)

    def _signaler_alerte_rsc(self):
        """Alerte : carte bloquée (demande liée) + une activité unique pour
        l'accueilliste, jamais recréée tant que l'anomalie persiste.
        Souscription sans demande liée -> activité portée par elle-même."""
        self.ensure_one()
        demande = self._demande_liee()
        cible = demande or self
        if demande and demande.kanban_state != 'blocked':
            demande.kanban_state = 'blocked'
        deja_signalee = cible.activity_ids.filtered(lambda a: a.summary == self._ACTIVITY_SUMMARY_RSC)
        if not deja_signalee:
            cible.activity_schedule(
                'mail.mail_activity_data_todo',
                summary=self._ACTIVITY_SUMMARY_RSC,
                note=f"Suivi de l'affaire {self.id_affaire} bloqué : {self.motif_resolution_rsc}",
            )

    def _lever_alerte_rsc(self):
        """Lève l'alerte #89 : débloque la carte de la demande liée et
        retire l'activité de suivi si elles existent (no-op sinon)."""
        self.ensure_one()
        demande = self._demande_liee()
        cible = demande or self
        if demande and demande.kanban_state == 'blocked':
            demande.kanban_state = 'normal'
        cible.activity_ids.filtered(lambda a: a.summary == self._ACTIVITY_SUMMARY_RSC).unlink()

    @api.depends('periode_ids.facture_id')
    def _compute_factures_via_periodes(self):
        for sous in self:
            sous.facture_ids = sous.periode_ids.mapped('facture_id')

    def _provisions_cadrans(self):
        """Provision mensuelle par cadran facturé ('base'/'hp'/'hc') — source
        unique (#73). HP/HC explicites (`provision_hp_kwh`/`provision_hc_kwh`)
        si renseignées, tel que peuplé par le raccordement ; sinon répartition
        70% HP / 30% HC de `provision_mensuelle_kwh`. Consommée par les réglages
        recopiés sur la Période (ADR 0006) et par la projection documents
        (ADR 0016) : la règle de répartition ne vit qu'ici.
        """
        self.ensure_one()
        if self.provision_hp_kwh or self.provision_hc_kwh:
            hp, hc = self.provision_hp_kwh, self.provision_hc_kwh
        else:
            hp, hc = self.provision_mensuelle_kwh * 0.7, self.provision_mensuelle_kwh * 0.3
        return {
            'base': self.provision_mensuelle_kwh,
            'hp': hp,
            'hc': hc,
        }

    def _prix_documents(self, a_date=None):
        """Prix engagés à projeter sur les *Conditions particulières* (ADR 0016).

        Résout les tarifs via ``grille.composants()`` — l'unique règle
        d'assemblage (ADR 0029) — sur la *Grille de prix* en vigueur à
        ``a_date`` (défaut : ``date_debut``, la grille **engagée** ; la facture
        prixe, elle, avec la grille historique de chaque Période — les valeurs
        divergent dans le temps, la règle jamais). Rendus **TTC pour un
        particulier** (la TVA est portée par le *Produit de facturation*),
        **HT pour une société** — choix piloté par ``partner_id.is_company``.
        Pour un contrat lissé, calcule la mensualité estimée. Le rapport ne
        fait que projeter ce dict, il ne recalcule aucun prix (module profond,
        interface étroite).
        """
        self.ensure_one()
        if self.puissance_hors_grille:
            raise UserError(f'{self.name} : prix hors grille, conditions particulières à établir à la main.')
        a_date = a_date or self.date_debut or fields.Date.today()
        grille = self.env['grille.prix'].get_grille_active(a_date, regime=self.regime_prix)
        is_company = bool(self.partner_id.is_company)

        composants = grille.composants(
            self.type_tarif,
            self.puissance_souscrite,
            coeff_pro=self.coeff_pro,
            tarif_solidaire=self.tarif_solidaire,
        )

        def affiche(product, montant_ht):
            """HT tel quel pour une société ; TTC via la TVA du produit sinon."""
            if is_company or not product.taxes_id:
                return montant_ht
            # `compute_all` arrondit au centime : calculé sur 1000 unités, sinon
            # 0,198 €/kWh TTC s'imprime 0,2000 au contrat.
            taxes = product.taxes_id.compute_all(
                montant_ht,
                currency=self.env.company.currency_id,
                quantity=1000.0,
                product=product,
                partner=self.partner_id,
            )
            return taxes['total_included'] / 1000.0

        # Abonnement (€/an et €/mois) pour la puissance souscrite.
        abo_product = composants['abonnement']['produit']
        abo_jour_ht = composants['abonnement']['prix_jour']
        abo_an = affiche(abo_product, abo_jour_ht * 365.0)
        abo_mois = affiche(abo_product, abo_jour_ht * 365.0 / 12.0)

        # Provision mensuelle par cadran facturé (utilisée pour la mensualité) —
        # source unique _provisions_cadrans() (#73).
        provisions = self._provisions_cadrans()

        energies = []
        mensualite = abo_mois
        for composant in composants['energies']:
            prix_kwh = affiche(composant['produit'], composant['prix_kwh'])
            energies.append({'code': composant['cadran'], 'label': composant['libelle'], 'prix_kwh': prix_kwh})
            mensualite += provisions.get(composant['cadran'], 0.0) * prix_kwh

        return {
            'grille': grille,
            'taxe_incluse': not is_company,
            'mention_taxe': 'HT' if is_company else 'TTC',
            'abonnement': {
                'puissance': self.puissance_souscrite,
                'prix_an': abo_an,
                'prix_mois': abo_mois,
            },
            'energies': energies,
            'mensualite': mensualite if self.lisse else 0.0,
        }

    def _dernier_acte(self, finalite):
        """La **dernière** ligne de journal pour une finalité (Journal des actes,
        ADR 0027) — recordset vide si la finalité n'a jamais été tracée. Source
        unique pour les rapports et le portail : l'absence de ligne est la seule
        représentation du « non » (pas d'acte = pas de preuve)."""
        self.ensure_one()
        return self.env['souscription.consentement'].search(
            [('souscription_id', '=', self.id), ('finalite', '=', finalite)],
            order='date_consentement desc, id desc',
            limit=1,
        )

    def etat_consentement(self, finalite):
        """État courant d'une finalité = état de sa **dernière** ligne de journal
        (ADR 0017). Retourne ``'donne'`` / ``'retire'`` / ``False`` si la finalité
        n'a jamais été tracée."""
        self.ensure_one()
        return self._dernier_acte(finalite).etat or False

    def enregistrer_consentement(self, finalite, etat='donne', source=None, date_retrait=None, date_consentement=None):
        """Ajoute une ligne au journal des actes append-only (ne réécrit jamais
        une ligne existante). La version du texte est figée par défaut du modèle
        (intégrité texte ↔ preuve, ADR 0017). ``date_consentement`` permet de
        journaliser à une date antérieure à « maintenant » (l'horodatage d'un
        acte d'adhésion **est** sa date de signature, ADR 0027) ; sans lui, le
        défaut du modèle (maintenant) s'applique — cas des consentements RGPD."""
        self.ensure_one()
        vals = {
            'souscription_id': self.id,
            'finalite': finalite,
            'etat': etat,
            'source': source,
        }
        if date_consentement:
            vals['date_consentement'] = date_consentement
        if date_retrait:
            vals['date_retrait'] = date_retrait
        return self.env['souscription.consentement'].create(vals)

    def _facturer(self, mois):
        """UNE opération par contrat (#407) : facture, émet et met en envoi ses
        Périodes en attente, jusqu'à `mois` compris et dans l'ordre — un mois
        d'avance attend sa propre campagne, un mois en retard est rattrapé ici.

        Tout ou rien : à la moindre erreur, rien n'est émis pour ce contrat, ses
        Refacturations restent en file, et les Périodes tentées rejoignent la pile
        « À la main » avec le message — donc jamais de nouvel essai avant qu'un
        humain ne relance. Ne lève pas, pour ne pas arrêter les autres contrats."""
        self.ensure_one()
        # `sorted` sans clé : l'ordre du modèle, donc la date de début.
        periodes = self.periode_ids.filtered_domain(self._domaine_periodes_a_facturer(mois)).sorted()
        factures = self.env['account.move']
        periode = periodes[:1]
        try:
            with self.env.cr.savepoint():
                for periode in periodes:
                    factures += periode._facturer()
        except OperationalError:
            raise  # conflit d'accès ou base perdue : pas la faute du contrat, la tâche de fond reprendra
        except Exception as exc:
            _logger.warning('Facturation de %s : échec.', self.name, exc_info=True)
            periodes.echec_facturation = f'{periode.mois_annee} : {exc}'
            return self.env['account.move']
        return factures

    @api.model
    def _domaine_periodes_a_facturer(self, mois):
        return [
            ('mois', '<=', mois),
            ('facture_id', '=', False),
            ('facture_legacy_ref', '=', False),
            ('a_la_main', '=', False),
        ]

    def _regulariser_cloture(self):
        """Régularisation de clôture (#248, ADR 0031 décision 4), une
        Régularisation ordinaire émise par le chemin ordinaire. Retourne la facture,
        ou rien s'il n'y a rien à solder pour le moment : la dernière mensuelle
        n'est pas encore facturée, ou aucun écart. Le contrat reste alors « en
        attente de clôture » et revient au passage suivant."""
        self.ensure_one()
        periode = self._periode_cloture()
        if not periode or not periode._est_facturee_emise():
            return self.env['account.move']
        regularisation = self._regularisation_brouillon()
        regularisation._recalculer()
        return regularisation._facturer() if regularisation.ligne_ids else self.env['account.move']
