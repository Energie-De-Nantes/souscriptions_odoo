from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class AccountMove(models.Model):
    _inherit = 'account.move'

    periode_id = fields.Many2one('souscription.periode', string='Période facturée')

    # Parallèle à periode_id (ADR 0030 décision 5, amende ADR-0004 en « toute
    # facture d'énergie référence sa source : une Période OU une
    # Régularisation »). Posé par `souscription.regularisation._facturer`
    # (tranche 5, #237). `copy=False` : un duplicate ou un avoir (Odoo passe
    # par `copy_data`) ne doit JAMAIS porter le lien — son post
    # re-consommerait les écarts figés (double-tampon, grill #259).
    regularisation_id = fields.Many2one('souscription.regularisation', string='Régularisation liée', copy=False)

    @api.constrains('periode_id', 'regularisation_id')
    def _check_source_exclusive(self):
        for move in self:
            if move.periode_id and move.regularisation_id:
                raise ValidationError(
                    'Une facture référence sa source : une Période ou une Régularisation, jamais les deux.'
                )

    # Compute (pas `related`, qui ne sait suivre qu'un seul chemin) : la
    # Souscription se lit via la Période OU la Régularisation, jamais les
    # deux (ADR 0030 décision 5, amende ADR-0004).
    souscription_id = fields.Many2one(
        'souscription.souscription',
        string='Souscription',
        compute='_compute_souscription_id',
        store=True,
        readonly=True,
    )

    is_facture_energie = fields.Boolean(string="Facture d'énergie", compute='_compute_is_facture_energie', store=True)

    # Champs du passé (PRD #207/#208, ADR 0023 §3 amendé) : distingue d'un
    # coup d'œil, en vue liste, une facture pré-module (créée par l'ETL de
    # migration) d'une facture native — posé par l'ETL au backfill, jamais
    # calculé. La clé TECHNIQUE de rattachement reste l'external id
    # `__migration__` (module `souscriptions_migration`) ; ce booléen n'est
    # qu'un filtre d'affichage, pas une seconde source de vérité.
    origine_legacy = fields.Boolean(
        string='Origine legacy',
        default=False,
        help="Facture pré-module, créée par l'ETL de migration (PRD #207/#208) — "
        "l'external id __migration__ reste la clé technique de rattachement.",
    )

    @api.depends('periode_id.souscription_id', 'regularisation_id.souscription_id')
    def _compute_souscription_id(self):
        for move in self:
            move.souscription_id = move.periode_id.souscription_id or move.regularisation_id.souscription_id

    # Plomberie dérivée (#185, PRD #183) : la Souscription est l'unique source
    # de vérité du Mode de paiement (CONTEXT.md) — jamais saisi sur la
    # Facture. related stocké pour rester filtrable/groupable (vue
    # « Règlements en attente ») ; se recalcule quand la Souscription change.
    mode_paiement = fields.Selection(
        related='souscription_id.mode_paiement',
        string='Mode de paiement',
        store=True,
        readonly=True,
    )

    # Lettre du mois (#313, ADR 0034) : compute NON stocké — la facture
    # TIRE la lettre via son propre mois (`periode_id.mois` -> campagne du
    # même mois, `UNIQUE(mois)` rend la résolution non ambiguë), la campagne
    # ne pousse jamais rien. Pas de période (régularisation) -> pas de
    # campagne -> lettre vide, sans cas particulier : la source
    # `souscription.campagne.facturation.lettre_mois` porte l'éditorial,
    # jamais la Facture.
    lettre_du_mois = fields.Html(string='Lettre du mois', compute='_compute_lettre_du_mois')

    @api.depends('periode_id.mois')
    def _compute_lettre_du_mois(self):
        Campagne = self.env['souscription.campagne.facturation']
        for move in self:
            mois = move.periode_id.mois
            campagne = Campagne.search([('mois', '=', mois)], limit=1) if mois else Campagne
            move.lettre_du_mois = campagne.lettre_mois

    # QR-code Moneko (#313, ADR 0034 « Conséquences non évidentes ») :
    # compute NON stocké, même idiome que `lettre_du_mois` — le template
    # reste bête (un `t-if` + un `t-att-src`, aucun `search`), la résolution
    # vit ici. Pas de `@api.depends` porteur : la source n'est pas un champ
    # de CE move mais la config globale du module (`souscription.mail.
    # config`), donc pas de champ à déclarer en dépendance — recalculé à
    # chaque nouvel accès (cache par recordset fraîchement browsé), comme
    # `lettre_du_mois` recalcule à chaque facture nouvellement composée.
    # `sudo()` : la config n'accorde la lecture qu'au groupe manager
    # (ADR 0034) — un envoi déclenché par un compte qui n'a que
    # `group_souscriptions_user` ne doit jamais planter sur cette
    # résolution annexe (pas plus qu'une absence de QR ne doit être une
    # erreur : « pas de donnée -> pas de bloc »).
    # ponytail: `@api.depends()` vide -> pas d'invalidation automatique si
    # le QR change APRÈS un premier accès sur le même recordset, dans le
    # même environnement (cache ORM). Sans ceiling pratique aujourd'hui : un
    # envoi de mail browse une facture fraîche. Si un jour un long-vécu
    # (cron, session) lit ce champ avant ET après un changement de QR,
    # invalider explicitement (`move.invalidate_recordset(['qr_moneko_image_url'])`).
    qr_moneko_image_url = fields.Char(string='URL du QR-code Moneko', compute='_compute_qr_moneko_image_url')

    @api.depends()
    def _compute_qr_moneko_image_url(self):
        config = self.env['souscription.mail.config'].sudo().search([], limit=1)
        url = config._qr_moneko_image_url() if config else False
        for move in self:
            move.qr_moneko_image_url = url

    @api.depends('periode_id', 'regularisation_id', 'souscription_id')
    def _compute_is_facture_energie(self):
        """Détermine si c'est une facture d'énergie (souscription électricité) —
        source Période (mensuelle) OU Régularisation (tranche 5, #237)."""
        for move in self:
            move.is_facture_energie = bool((move.periode_id or move.regularisation_id) and move.souscription_id)

    # Détection de la régularisation de CLÔTURE (#316, ADR 0031 décision 4) :
    # AUCUN champ ajouté sur `souscription.regularisation` — même prédicat de
    # faits que `souscription.regularisation._marquer_regularisee_si_cloture`
    # (« self couvre la Période de clôture de sa Souscription »), rejoué ici
    # côté Facture pour piloter le branchement du corps de mail. Compute NON
    # stocké, même idiome que `lettre_du_mois`/`qr_moneko_image_url` : le
    # template reste bête (un seul `t-if`), la résolution vit en Python.
    is_regularisation_cloture = fields.Boolean(
        string='Régularisation de clôture', compute='_compute_is_regularisation_cloture'
    )

    @api.depends('regularisation_id.periode_couverte_ids', 'regularisation_id.souscription_id.date_fin')
    def _compute_is_regularisation_cloture(self):
        for move in self:
            regul = move.regularisation_id
            if not regul:
                move.is_regularisation_cloture = False
                continue
            periode_cloture = regul.souscription_id._periode_cloture()
            move.is_regularisation_cloture = bool(periode_cloture and periode_cloture in regul.periode_couverte_ids)

    # Textes permanents des mails de régularisation (#316, ADR 0034
    # « Extension : les mails sans mois ») : trois champs `Html` du foyer de
    # config module (`souscription.mail.config`, ACL group_souscriptions_manager,
    # jamais `res.company`/`res.config.settings`), passés tels quels — même
    # idiome que `qr_moneko_image_url` (résolution en Python, `sudo()` pour
    # qu'un envoi déclenché par un compte `group_souscriptions_user` ne
    # plante jamais sur cette lecture annexe). Le template choisit LEQUEL
    # afficher selon la situation (facture / avoir / clôture) ; ces champs ne
    # portent que le contenu, jamais la logique de branchement.
    texte_regul_difficultes = fields.Html(
        string='Texte permanent : difficultés de paiement', compute='_compute_textes_permanents_regul'
    )
    texte_regul_appel_don = fields.Html(
        string='Texte permanent : appel au don (avoir)', compute='_compute_textes_permanents_regul'
    )
    texte_regul_cloture = fields.Html(
        string='Texte permanent : accusé de clôture', compute='_compute_textes_permanents_regul'
    )

    # Textes propres au fournisseur (#410), même foyer et même idiome.
    mentions_facture = fields.Html(string='Mentions de la facture', compute='_compute_textes_permanents_regul')
    nom_moneko = fields.Char(string='Nom à chercher dans Moneko', compute='_compute_textes_permanents_regul')

    @api.depends()
    def _compute_textes_permanents_regul(self):
        config = self.env['souscription.mail.config'].sudo().search([], limit=1)
        for move in self:
            move.texte_regul_difficultes = config.texte_regul_difficultes if config else False
            move.texte_regul_appel_don = config.texte_regul_appel_don if config else False
            move.texte_regul_cloture = config.texte_regul_cloture if config else False
            move.mentions_facture = config.mentions_facture
            move.nom_moneko = config.nom_moneko or move.company_id.name

    # === Émission (#407, ADR 0032 amendé) ===

    @api.model
    def _emettre_facture_energie(self, vals):
        """Crée et émet une facture d'énergie dans la même transaction : elle
        n'existe jamais en brouillon pour les autres. Réservé aux deux sources,
        `souscription.periode._facturer` et `souscription.regularisation._facturer`,
        qui ont figé ce qu'elles facturent avant d'appeler.

        Ordre : création, comptabilisation, solde de la régularisation, chèque
        énergie (le lettrage exige une écriture comptabilisée), puis demande
        d'envoi. Période et relevés se verrouillent d'eux-mêmes : la facture existe."""
        facture = self.create(vals)
        # Total négatif (indemnités Enedis > conso, #419) : Odoo refuse de poster,
        # le geste natif le change en avoir aux quantités inversées.
        if facture.amount_total < 0:
            facture.action_switch_move_type()
        facture._post(soft=False)
        if facture.regularisation_id:
            facture.regularisation_id._solder_provisions()
        if facture.move_type == 'out_invoice':
            self.env['souscription.cheque_energie'].imputer(facture)
        facture._demander_envoi()
        return facture

    def _demander_envoi(self):
        """Confie l'envoi à la tâche de fond native (`account.move.send`), au nom
        de la personne qui demande.

        Écrit dans la transaction qui émet : si elle échoue, rien ne part ; si
        elle aboutit, la demande survit à toute interruption. Une facture partie ou
        déjà en file est ignorée, relancer ne double donc rien."""
        a_envoyer = self.filtered(lambda m: not (m.is_move_sent or m.sending_data))
        if a_envoyer:
            a_envoyer.sending_data = {
                'author_user_id': self.env.user.id,
                'author_partner_id': self.env.user.partner_id.id,
            }
            # Un mail refusé laisse un exemplaire relançable : la nouvelle demande le remplace.
            self.env['mail.mail'].sudo().search(
                [
                    ('model', '=', self._name),
                    ('res_id', 'in', a_envoyer.ids),
                    ('state', '=', 'exception'),
                    ('attachment_ids', '!=', False),
                ]
            ).cancel()
            self.env.ref('account.ir_cron_account_move_send')._trigger()

    def _check_draftable(self):
        """Garde native de la remise en brouillon, que l'annulation traverse
        aussi. LA facture d'une Période ou d'une Régularisation ne se retouche pas :
        elle est partie chez le·la souscripteur·rice, sa source est figée dessus, et
        ré-émettre une régularisation solderait deux fois les provisions. Les avoirs gardent le comportement natif."""
        for move in self:
            if (move.periode_id or move.regularisation_id).facture_id == move:
                raise UserError(
                    _(
                        "%(facture)s : une facture d'énergie émise ne se modifie pas. Corrigez par un avoir "
                        'ou par une régularisation.',
                        facture=move.name,
                    )
                )
        return super()._check_draftable()

    def _get_report_base_filename(self):
        """Nom de fichier personnalisé pour les factures d'énergie"""
        self.ensure_one()
        if self.is_facture_energie and self.souscription_id:
            return f'Facture_Energie_{self.souscription_id.name}_{self.name}'
        return super()._get_report_base_filename()

    def _get_name_invoice_report(self):
        """Point d'extension natif d'Odoo — porte UNIQUE du design de facture
        d'énergie (#289). `account.report_invoice` (héritée dans
        reports/facture_energie_template.xml) lit ce hook pour choisir entre
        le document standard et `souscriptions_odoo.report_facture_energie` ;
        CE report est ce que le portail client (`get_portal_url`), le PDF
        envoyé par email et Imprimer/Télécharger par défaut traversent tous
        — un seul branchement couvre les trois surfaces.

        Les factures hors énergie (mobilier, etc.) retombent sur `super()`
        automatiquement, sans liste d'exclusion à maintenir. Les avoirs de
        régularisation aussi (hors périmètre #289) : `is_facture_energie` est
        False par conception dessus (`regularisation_id` est `copy=False`,
        cf. `account_move.py` plus haut)."""
        self.ensure_one()
        if self.is_facture_energie:
            return 'souscriptions_odoo.report_facture_energie'
        return super()._get_name_invoice_report()

    def _get_mail_template(self):
        """Racine UNIQUE de résolution du modèle d'envoi (#313, étendue #316,
        ADR 0034) : consommée aussi bien par le bouton unitaire que par
        l'envoi en masse (`account.move.send._get_default_mail_template_id`),
        donc un renvoi manuel produit exactement le même mail que la
        première émission — jamais un mail Odoo nu.

        Scope élargi de `periode_id` (mensuelle seule, #313) à
        `is_facture_energie` (mensuelles ET Régularisations, #316) : une
        Régularisation projetée en avoir (`out_refund`, net négatif,
        `souscription.regularisation._facturer`) porte
        `regularisation_id` et une `souscription_id`, donc `is_facture_energie`
        y vaut **True** — élargir sans brancher SUR le corps (pas ici) est le
        bug corrigé : le core routait ces avoirs vers son modèle d'avoir
        standard, qui n'a aucune notion de mode de paiement (production : un
        avoir de 54,25 € envoyé sur le modèle QR-code Moneko, impayé depuis
        20 mois). Ce hook intercepte donc désormais `out_invoice` **et**
        `out_refund` dès que `is_facture_energie` est vrai ; le branchement
        facture/avoir/clôture vit dans le corps unique du template
        (`t-if` sur `move_type`/`is_regularisation_cloture`), jamais ici.

        Toute facture hors énergie (`is_facture_energie` faux — ni Période ni
        Régularisation) retombe sur `super()` dans tous les cas : le modèle
        standard d'Odoo (facture ou avoir).

        `all(...)` sur `self`, jamais `self.is_facture_energie` nu (grill
        2026-07-15, 3e passage) : le core appelle ce hook sur un recordset
        potentiellement multi-facture (envoi en masse), et lire un champ
        scalaire sur un `self` de plusieurs enregistrements lève `Expected
        singleton` — un renvoi groupé de plusieurs factures d'énergie
        plantait avant même d'atteindre l'envoi. `all(...)` rend le même
        verdict qu'avant pour un singleton, et ne casse plus sur un lot."""
        if all(m.is_facture_energie and m.move_type in ('out_invoice', 'out_refund') for m in self):
            return self.env.ref('souscriptions_odoo.mail_template_facture_energie')
        return super()._get_mail_template()

    # === Encaissement une-clic pour les modes attestation-pure (#290, ADR 0033) ===
    #
    # `monnaie_locale` et `especes` n'ont **aucune** trace bancaire, jamais
    # (CONTEXT.md « Mode de paiement ») : la facturiste est l'unique source de
    # vérité de l'encaissement. Prélèvement, virement et chèque restent 100 %
    # natifs — pas de bouton, pas de résolveur pour eux.

    def _resoudre_journal_encaissement(self):
        """Résout le journal cible de l'encaissement une-clic selon
        `mode_paiement` — jamais par `type` (même idiome que
        `souscription.sepa.mandat._resoudre_journal_sdd`, gravé par ADR 0033
        amendé : un rôle de journal possédé par la société est un pointeur
        `res.company`, `type` n'est jamais un discriminateur de rôle) :
        - `monnaie_locale` -> pointeur société `journal_monnaie_locale_id`
          (calqué sur `res.company.currency_exchange_journal_id`) ;
        - `especes` -> pointeur société `journal_especes_id` (#298, calqué
          sur le même idiome — robuste au journal CHEN du chèque énergie,
          un autre journal `type='cash'` posé par le `post_init_hook` à
          chaque install, qui cassait la résolution « cash unique »
          précédente).
        Erreur explicite si le journal est absent — jamais de journal
        deviné sur un chemin monétaire."""
        self.ensure_one()
        if self.mode_paiement == 'monnaie_locale':
            journal = self.company_id.journal_monnaie_locale_id
            if not journal:
                raise UserError(
                    _(
                        'Aucun journal « monnaie locale » configuré pour %(societe)s : renseignez le champ '
                        "Journal monnaie locale de la société avant d'encaisser.",
                        societe=self.company_id.name,
                    )
                )
            return journal
        if self.mode_paiement == 'especes':
            journal = self.company_id.journal_especes_id
            if not journal:
                raise UserError(
                    _(
                        'Aucun journal « espèces » configuré pour %(societe)s : renseignez le champ '
                        "Journal espèces de la société avant d'encaisser.",
                        societe=self.company_id.name,
                    )
                )
            return journal
        raise UserError(
            _(
                'Encaissement une-clic indisponible pour le mode de paiement « %(mode)s ».',
                mode=self.mode_paiement,
            )
        )

    def action_encaisser(self):
        """Le bouton une-clic de la vue « Règlements en attente » (#290, ADR
        0033) : crée, poste et lettre un `account.payment` entrant du
        reste-à-payer intégral sur le journal résolu — même gate que
        `action_valider()` du chèque énergie (ADR 0026), en déléguant le
        lettrage au wizard natif `account.payment.register._create_payments()`
        plutôt qu'en le réimplémentant. Le paiement naît ICI, au clic —
        jamais pré-créé à l'émission (ADR 0033) : sans l'Enterprise
        `account_accountant`, l'enregistrer fait passer la facture
        directement à `paid`, donc le créer c'est affirmer « encaissé »."""
        self.ensure_one()
        journal = self._resoudre_journal_encaissement()
        self.env['account.payment.register'].with_context(active_model='account.move', active_ids=self.ids).create(
            {'journal_id': journal.id, 'amount': self.amount_residual}
        )._create_payments()
