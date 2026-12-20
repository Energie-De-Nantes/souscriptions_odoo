from dateutil.relativedelta import relativedelta
from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .souscription_periode import PROVISIONS

# Raisons qui sortent une Période du cas nominal (#405, PRD #403), dans l'ordre
# d'affichage : code -> (libellé, quoi faire). Recalculées, jamais saisies.
RAISONS = {
    'echec': (
        'Échec de la facturation',
        'Corriger la cause, puis relancer « Facturer le mois ».',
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
    'borne': (
        'Relevé manquant à une borne du mois',
        "Enedis n'a pas transmis de relevé à une borne du mois. Attendre le relevé, ou saisir une estimation "
        "de l'énergie.",
    ),
    'incalculable': (
        'Consommation incalculable',
        "Un index manque au début ou à la fin du mois. Attendre le relevé, ou saisir une estimation de l'énergie.",
    ),
    'ventilation': (
        'Heures pleines / creuses incomplètes',
        "Le compteur n'a compté qu'en Base une partie du mois : seule l'énergie Base est entière. Saisir des "
        'énergies HP et HC estimées, ou écrire les lignes à la main.',
    ),
    'pdl': (
        'PDL différent chez Enedis',
        "La RSC du contrat désigne un autre point de livraison : corriger l'un ou l'autre avant de facturer.",
    ),
    'provision': (
        'Lissé sans provision',
        'Saisir la provision sur le contrat : cette période la reprend.',
    ),
    'prestation': (
        'Prestation Enedis à vérifier',
        'Vérifier la prestation (motif, montant), puis signer. Si elle ne doit pas partir ce mois-ci, '
        'la mettre en attente dans les prestations à refacturer.',
    ),
    'cloture': (
        'Clôture : chèque énergie à rembourser',
        "Le contrat est soldé et son titulaire n'a plus de contrat facturé : lui rembourser le reste de son "
        'chèque énergie (paiement sortant lettré avec le chèque), puis signer.',
    ),
    'reglages': (
        'Réglages différents du contrat',
        'Le contrat a changé alors que ce mois était déjà passé. Si le contrat était faux, « Reprendre les réglages '
        'du contrat ». Si le changement est postérieur à ce mois, signer : il se facture avec ses anciens réglages.',
    ),
}
# Façons de dire « pas de consommation » : signer l'une vaut pour les autres.
SANS_CONSO = {'absente', 'incalculable', 'borne'}

# Codes de signalement electricore rangés en raison (#416) ; tout autre code est une alerte.
SIGNALEMENTS_RAISONS = {'borne_manquante': 'borne'}

# Réglages qui peuvent changer en cours de contrat, sans que le contrat dise à
# partir de quand : un mois déjà passé ne les reprend pas sans un humain (#416).
REGLAGES_DATES = (
    'type_tarif_periode',
    'puissance_souscrite_periode',
    'lisse_periode',
    'tarif_solidaire_periode',
    'regime_prix_periode',
    'coeff_pro_periode',
    'lignes_a_la_main',
)


class SouscriptionPeriodePile(models.Model):
    """Pile « À la main » : on automatise le cas nominal, le reste se traite
    ici, avec sa raison. Une Période dans la pile ne peut pas être facturée ; elle
    en sort quand la cause disparaît, ou quand quelqu'un la signe."""

    _inherit = 'souscription.periode'

    partner_id = fields.Many2one(related='souscription_id.partner_id', string='Souscripteur·rice')
    qualite = fields.Selection(selection_add=[('absente', 'Aucune donnée')])
    pdl_enedis = fields.Char(string='PDL chez Enedis', readonly=True)
    signalements = fields.Json(string='Signalements electricore', readonly=True, copy=False)
    formule_enedis = fields.Selection(
        [('base', 'Base'), ('hphc', 'Heures Pleines / Heures Creuses')],
        string='Formule du mois (Enedis)',
        readonly=True,
        help='Formule fournisseur du premier jour de la période, donnée par Enedis : elle prime sur le contrat.',
    )
    changement_formule = fields.Char(string='Changement de formule dans le mois', readonly=True)
    ventilation_incomplete = fields.Boolean(
        string='HP/HC incomplètes',
        readonly=True,
        help="Le compteur n'a compté qu'en Base une partie du mois : seule l'énergie Base est entière.",
    )

    lignes_a_la_main = fields.Boolean(
        string='Écrire les lignes à la main',
        help='Les lignes ci-dessous remplacent le calcul par la grille de prix.',
    )
    ligne_ids = fields.One2many('souscription.periode.ligne', 'periode_id', string='Lignes à la main')
    piece_ids = fields.Many2many('ir.attachment', string='Pièces jointes', help='Le tableur du calcul, par exemple.')
    montant_prevu = fields.Float(
        string='Montant prévu HT (€)',
        compute='_compute_montant_prevu',
        help='Ce que la période facturerait maintenant, prestations Enedis en file comprises. Négatif : un avoir.',
    )

    # Le message de l'erreur qui a empêché la facture (#407). Effacé à chaque
    # relance humaine : un essai par clic, jamais de boucle.
    echec_facturation = fields.Char(string='Échec de la facturation', readonly=True, copy=False)

    reglages_repris = fields.Char(
        string='Réglages repris du contrat',
        readonly=True,
        copy=False,
        help='Réglages de prix changés sur le contrat après la création de cette période, et repris ici.',
    )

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

    contrat_a_regler = fields.Text(related='souscription_id.a_regler', string='À régler sur le contrat')

    verification_note = fields.Text(string='Explication', help='Ce qui a été vérifié ou corrigé, et pourquoi.')
    verifie_par_id = fields.Many2one('res.users', string='Vérifié par', readonly=True, copy=False)
    verifie_le = fields.Datetime(string='Vérifié le', readonly=True, copy=False)
    raisons_verifiees = fields.Char(readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        energies = [champ for champ in self._fields if champ.startswith('energie_')]
        for vals in vals_list:
            # Ni verdict ni énergie : personne n'a rien mesuré ni estimé.
            if not vals.get('qualite') and not any(vals.get(champ) for champ in energies):
                vals['qualite'] = 'absente'
        return super().create(vals_list)

    @api.depends('souscription_id.name', 'mois_annee')
    def _compute_display_name(self):
        for periode in self:
            periode.display_name = f'{periode.souscription_id.name} — {periode.mois_annee or ""}'

    # === Suivre le contrat tant que la facture n'existe pas (#416, ADR 0006 amendé) ===

    def _est_en_retard(self):
        """Mois antérieur au dernier mois révolu, celui qu'on facture normalement."""
        self.ensure_one()
        return self.mois < fields.Date.context_today(self).replace(day=1) - relativedelta(months=1)

    def _compte_pour_la_facture(self, champ):
        """Changer ce réglage changerait-il quelque chose à ce qu'on facture ici ?"""
        self.ensure_one()
        if self.lignes_a_la_main:
            return champ == 'lignes_a_la_main'
        if champ == 'config_cadrans':
            return False  # ne pilote que la saisie
        if champ == 'puissance_souscrite_periode':
            return not self.puissance_moyenne_kva  # sinon la puissance d'Enedis fait le prix
        if champ == 'lisse_periode':
            return not self._est_periode_cloture()  # au réel dans tous les cas
        if champ in PROVISIONS:
            return not self._a_tamponner()
        return True

    def _libelles_reglages(self, champs):
        return ', '.join(self._fields[champ].string.split(' (')[0].lower() for champ in champs)

    def _ecarts_contrat(self):
        """Réglages datés où cette Période diffère de son contrat, et qui comptent."""
        self.ensure_one()
        if self.lignes_a_la_main or not self.souscription_id:
            return []
        reglages = self.souscription_id._reglages_periode()
        # Ce qu'Enedis donne n'est pas un réglage daté : la Période garde le sien.
        enedis = {
            'type_tarif_periode': self.souscription_id.enedis_formule or self.formule_enedis,
            'puissance_souscrite_periode': self.souscription_id.enedis_puissance,
        }
        return [
            c
            for c in REGLAGES_DATES
            if self[c] != reglages[c] and self._compte_pour_la_facture(c) and not enedis.get(c)
        ]

    def _suivre_contrat(self, avant, apres):
        """Le contrat est passé des réglages `avant` à `apres` : les Périodes non
        facturées reprennent ce qui a changé.

        Recopié ou saisi ? Une valeur égale à l'ancienne valeur du contrat en était la
        copie, elle suit ; une valeur différente a été saisie ici, elle reste.

        Un mois en retard garde ses réglages datés et sa provision, sauf s'il n'en
        avait pas : la raison « réglages » demande à un humain.

        La signature tombe si le changement compte pour la facture."""
        changes = [champ for champ in apres if apres[champ] != avant[champ]]
        for periode in self:
            if periode._est_facturee_emise():
                continue
            suivis = [champ for champ in changes if periode[champ] == avant[champ]]
            if periode.formule_enedis and 'type_tarif_periode' in changes:
                # La formule du mois vient d'Enedis : ni elle, ni ce qui en dépend (cadrans, provisions).
                bloques = {'type_tarif_periode', 'config_cadrans', *PROVISIONS}
                suivis = [champ for champ in suivis if champ not in bloques]
            if periode.ligne_ids and 'lignes_a_la_main' in suivis:
                suivis.remove('lignes_a_la_main')
            en_retard = periode._est_en_retard()
            if en_retard and 'provision' not in periode._raisons():
                suivis = [champ for champ in suivis if champ not in PROVISIONS]
            comptent = [champ for champ in suivis if periode._compte_pour_la_facture(champ)]
            if en_retard:
                suivis = [champ for champ in suivis if champ not in REGLAGES_DATES]
            vals = {champ: apres[champ] for champ in suivis}
            if 'config_cadrans' in vals:
                # Écrites avec lui, les énergies ne sont pas recalculées : changer de
                # calendrier ne doit pas effacer une consommation mesurée ou estimée.
                vals.update({c: periode[c] for c in ('energie_base_kwh', 'energie_hp_kwh', 'energie_hc_kwh')})
            if comptent:
                vals['raisons_verifiees'] = False
            repris = [champ for champ in comptent if champ in suivis and champ in REGLAGES_DATES]
            if repris:
                vals['reglages_repris'] = periode._libelles_reglages(repris)
            if vals:
                periode.write(vals)

    def action_reprendre_contrat(self):
        """Le contrat était faux, ce mois en retard aussi : il en reprend les réglages."""
        for periode in self:
            ecarts = periode._ecarts_contrat()
            if periode._est_facturee_emise() or not ecarts:
                continue
            reglages = periode.souscription_id._reglages_periode()
            vals = {champ: reglages[champ] for champ in REGLAGES_DATES}
            if periode.formule_enedis:
                vals.pop('type_tarif_periode')  # la formule du mois vient d'Enedis
            if {'type_tarif_periode', 'lisse_periode'} & set(ecarts):
                # L'ancienne provision ne vaut plus : autres cadrans, ou plus de lissage.
                vals.update({champ: reglages[champ] for champ in PROVISIONS})
            periode.souscription_id.message_post(
                body=_(
                    'Période %(mois)s : réglages repris du contrat (%(reglages)s).',
                    mois=periode.mois_annee,
                    reglages=periode._libelles_reglages(ecarts),
                )
            )
            periode.write({**vals, 'raisons_verifiees': False})

    def _raisons(self):
        """Codes des raisons actives, dans l'ordre de ``RAISONS``."""
        self.ensure_one()
        if self._est_facturee_emise():
            # Seule la Période de clôture revient après émission : la clôture se
            # traite au même endroit que le reste (#409).
            if not self._est_periode_cloture():
                return []
            actives = {'echec': self.echec_facturation, 'cloture': self._cheque_a_rembourser()}
            return [code for code in RAISONS if actives.get(code)]
        souscription = self.souscription_id
        au_reel = self._a_tamponner()
        actives = {
            'echec': self.echec_facturation,
            'manuel': souscription.motif_facturation_manuelle,
            'lignes': self.lignes_a_la_main,
            'absente': self.qualite == 'absente',
            # Un lissé se facture sur sa provision : sa conso du mois n'y change rien.
            # Le relevé manquant rend l'énergie incalculable : même règle.
            'borne': au_reel and 'borne' in self._raisons_signalees(),
            'incalculable': self.qualite == 'incalculable' and au_reel,
            'ventilation': au_reel and self.type_tarif_periode == 'hphc' and self.ventilation_incomplete,
            'pdl': self.pdl_enedis and self.pdl_enedis != souscription.pdl,
            # Sur les cadrans facturés : une provision Base ne couvre pas un tarif HP/HC.
            'provision': not au_reel
            and not any(
                self[f'provision_{cadran}_kwh']
                for cadran, _libelle in self.env['grille.prix']._CADRANS_FACTURES.get(self.type_tarif_periode, ())
            ),
            'prestation': bool(self._prestations_a_verifier()),
            'reglages': self._ecarts_contrat(),
        }
        return [code for code in RAISONS if actives.get(code)]

    def _recalculer_raisons(self):
        """Force le recalcul des raisons, quand ce qui les change ne le déclenche pas."""
        for nom in ('raisons', 'raison', 'a_la_main', 'a_la_main_depuis'):
            self.env.add_to_compute(self._fields[nom], self)
        self.flush_recordset(['raisons', 'raison', 'a_la_main', 'a_la_main_depuis'])

    @api.model
    def _periodes_cloture(self, souscriptions):
        return self.browse([s._periode_cloture().id for s in souscriptions if s._periode_cloture()])

    def _cheque_a_rembourser(self):
        """Reste des chèques énergie validés du titulaire, une fois son contrat
        soldé et s'il n'en a plus aucun autre facturé ; 0 sinon."""
        self.ensure_one()
        souscription = self.souscription_id
        if souscription.etat != 'resiliee':
            return 0.0
        autres = self.env['souscription.souscription'].search_count(
            [
                ('partner_id', '=', souscription.partner_id.id),
                ('id', '!=', souscription.id),
                # Un contrat qui attend sa RSC (déménagement) prendra le chèque.
                ('etat', 'in', ('en_instance', 'en_service', 'en_attente_cloture')),
            ]
        )
        if autres:
            return 0.0
        cheques = self.env['souscription.cheque_energie'].search(
            [('partner_id', '=', souscription.partner_id.id), ('state', '=', 'valide')]
        )
        return sum(cheques.mapped('solde'))

    def _raisons_signalees(self):
        """Raisons que les signalements d'electricore portent sur cette Période."""
        self.ensure_one()
        return {
            SIGNALEMENTS_RAISONS[s.get('code')]
            for s in self.signalements or []
            if s.get('code') in SIGNALEMENTS_RAISONS
        }

    def _detail_bornes(self):
        """Bornes sans relevé et dernier relevé reçu pour ce contrat, tels que mesurés
        par electricore (mesures de `borne_manquante`, contrat 3.11.1)."""
        self.ensure_one()

        def jour(valeur):
            try:
                return fields.Date.to_date(valeur).strftime('%d/%m/%Y')
            except (TypeError, ValueError, AttributeError):
                return str(valeur)  # mesure mal formée : on l'affiche telle quelle plutôt que de planter

        details = []
        for signalement in self.signalements or []:
            if signalement.get('code') != 'borne_manquante':
                continue
            mesures = signalement.get('mesures') or {}
            bornes = mesures.get('dates_bornes') or mesures.get('date_borne') or []
            if isinstance(bornes, str):
                bornes = [bornes]
            bornes = [borne for borne in bornes if borne]
            if bornes:
                details.append(f'borne du {", ".join(jour(b) for b in bornes)}')
            dernier = mesures.get('dernier_releve_contrat')
            details.append(
                f'dernier relevé reçu le {jour(dernier)}' if dernier else 'aucun relevé reçu pour ce contrat'
            )
        return f' ({" ; ".join(details)})' if details else ''

    def _prestations_a_verifier(self):
        """Prestations Enedis en file pour ce contrat, au-dessus du seuil, que
        personne n'a encore regardées. Le seuil porte sur le montant de la ligne."""
        self.ensure_one()
        seuil = self.env.company.seuil_prestations
        return self.souscription_id.refacturation_ids.filtered(
            lambda r: (
                r.etat == 'a_refacturer'
                and r.nature == 'prestation'
                and not r.verifiee
                and abs(r.prix * r.quantite) > seuil
            )
        )

    # Certaines raisons lisent ce qui ne déclenche pas ce calcul (seuils de la
    # société, solde des chèques, autres contrats du titulaire) : le passage du
    # matin les recalcule chaque jour, et la validation d'un chèque tout de suite.
    @api.depends(
        'signalements',
        'formule_enedis',
        'ventilation_incomplete',
        'echec_facturation',
        'qualite',
        'pdl_enedis',
        'puissance_moyenne_kva',
        *REGLAGES_DATES,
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
        'souscription_id.type_tarif',
        'souscription_id.puissance_souscrite',
        'souscription_id.puissance_hors_grille',
        'souscription_id.lisse',
        'souscription_id.tarif_solidaire',
        'souscription_id.regime_prix',
        'souscription_id.coeff_pro',
        'souscription_id.refacturation_ids.etat',
        'souscription_id.refacturation_ids.nature',
        'souscription_id.refacturation_ids.prix',
        'souscription_id.refacturation_ids.quantite',
        'souscription_id.refacturation_ids.verifiee',
        # La clôture soldée (émission de la régul) : le reste du chèque se lit alors.
        'souscription_id.etat',
        'regularisation_id',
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

    @api.depends(
        'signalements',
        'raisons',
        'echec_facturation',
        'souscription_id.motif_facturation_manuelle',
        'souscription_id.refacturation_ids.verifiee',
    )
    def _compute_consigne(self):
        for periode in self:
            consignes = {code: ' : '.join(raison) for code, raison in RAISONS.items()}
            consignes['manuel'] = f'Contrat facturé à la main : {periode.souscription_id.motif_facturation_manuelle}'
            consignes['echec'] = f'{periode.echec_facturation}\n{RAISONS["echec"][1]}'
            consignes['reglages'] += f' ({periode._libelles_reglages(periode._ecarts_contrat())})'
            prestations = ', '.join(
                f'{r.libelle} {r.prix * r.quantite:.2f} €' for r in periode._prestations_a_verifier()
            )
            consignes['prestation'] += f' ({prestations})'
            consignes['borne'] += periode._detail_bornes()
            if 'cloture' in (periode.raisons or ''):
                consignes['cloture'] += f' Reste : {periode._cheque_a_rembourser():.2f} €.'
            lignes = [consignes[code] for code in (periode.raisons or '').split(',') if code]
            periode.consigne = '\n'.join(lignes)

    @api.depends(
        'signalements',
        'changement_formule',
        'qualite',
        'has_changement',
        'puissance_moyenne_kva',
        'puissance_souscrite_periode',
        'reglages_repris',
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
            if periode.reglages_repris:
                alertes.append(f'contrat changé après la création du mois : {periode.reglages_repris}')
            if periode.changement_formule:
                alertes.append(
                    f'formule changée dans le mois : {periode.changement_formule}, le mois reste à la formule du 1er'
                )
            inconnus = {s.get('code') for s in periode.signalements or []} - set(SIGNALEMENTS_RAISONS)
            alertes += [f'signalement electricore : {code}' for code in sorted(inconnus)]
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
            # Même chose pour les prestations : on vérifie celles-ci, pas les prochaines.
            raisons.discard('prestation')
            montrees = 'prestation' in periode.raisons.split(',')
            prestations = periode._prestations_a_verifier() if montrees else self.env['souscription.refacturation']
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
            prestations.verifiee = True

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
        *REGLAGES_DATES,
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
        'souscription_id.refacturation_ids.etat',
        'souscription_id.refacturation_ids.prix',
        'souscription_id.refacturation_ids.quantite',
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
            # Elles partent avec la première facture du contrat, pas avec chaque mois en retard.
            ouvertes = periode.souscription_id.periode_ids.filtered(lambda p: not p._est_facturee_emise())
            premiere = periode == ouvertes.sorted('date_debut')[:1]
            en_file = periode.souscription_id.refacturation_ids.filtered(lambda r: r.etat == 'a_refacturer')
            if not premiere:
                en_file = en_file.browse()
            periode.montant_prevu = sum(
                vals['quantity'] * vals['price_unit'] for _cmd, _id, vals in lignes if vals.get('product_id')
            ) + sum(r.prix * r.quantite for r in en_file)
