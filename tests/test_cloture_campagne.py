"""Clôture facturée à la campagne (tranche 3 du chantier #21, ADR 0031
décision 4, #248) : ordre de campagne (pull des sorties -> date_fin ->
périmètre -> pull des méta-périodes -> mensuelles -> réguls de clôture),
dernière mensuelle d'un lissé sorti facturée au réel (branche tampon `ADR
0030 décision 2), régul de clôture ordinaire (ADR 0030), tous les mois
« régularisée » à son émission (second auteur du marqueur, PRD #207/#208).

`test_regularisation_tampon.py` couvre déjà le tampon d'émission générique ;
`test_souscription_etat.py::TestEtatEnAttenteCloture` couvre déjà le prédicat
de faits « clôture soldée » en émettant la Régularisation directement (sans
passer par la Campagne, #247). Ici : le câblage dans la Campagne
(`action_pull_sorties_c15`/`action_regulariser_clotures`) et la bascule au
réel de la dernière mensuelle d'un lissé (`_tamponner_provision`).
"""

from datetime import date
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests.common import tagged
from odoo.tools import mute_logger

from .common import (
    SouscriptionsTestCase,
    build_grille_lignes,
    client_flux_factice,
    patcher_client_fabrique,
    periode_meta,
)


@tagged('souscriptions', 'souscriptions_cloture_campagne', 'post_install', '-at_install')
class TestPeriodeClotureAuReel(SouscriptionsTestCase):
    """`_tamponner_provision` : la Période de clôture d'un lissé sorti se
    facture au réel (ADR 0031 décision 4) ; non-régression sur le cas
    normal (pas de clôture ici)."""

    def _souscription_lissee(self, ref, pdl, provision=200.0):
        return self.env['souscription.souscription'].create(
            {
                'partner_id': self.partner_test.id,
                'pdl': pdl,
                'puissance_souscrite': '6',
                'type_tarif': 'base',
                'date_debut': date(2023, 1, 1),
                'lisse': True,
                'provision_mensuelle_kwh': provision,
                'regime_prix': 'moulin',
                'ref_situation_contractuelle': ref,
            }
        )

    def _grille_moulin(self, name):
        # date_fin est dérivée (#309) : jamais passée en création.
        grille = self.env['grille.prix'].create(
            {
                'name': name,
                'date_debut': date(2024, 1, 1),
                'active': True,
                'regime_prix': 'moulin',
            }
        )
        build_grille_lignes(self.env, grille, prix_base=0.15, prix_hp=0.18, prix_hc=0.12)
        return grille

    def test_est_periode_cloture_predicat_de_bornes(self):
        souscription = self._souscription_lissee('RSC-CLOTURE-PREDICAT', 'PDL_CLOTURE_PREDICAT')
        periode = self.env['souscription.periode'].create(
            {
                'souscription_id': souscription.id,
                'date_debut': date(2024, 6, 1),
                'date_fin': date(2024, 7, 1),
            }
        )
        self.assertFalse(periode._est_periode_cloture(), 'pas de date_fin sur la souscription')

        souscription.date_fin = date(2024, 6, 11)
        self.assertTrue(periode._est_periode_cloture())

        souscription.date_fin = date(2024, 5, 31)
        self.assertFalse(periode._est_periode_cloture(), 'date_fin hors bornes de cette Période')

    def test_tamponner_provision_ne_touche_pas_un_lisse_normal_sans_sortie(self):
        """Non-régression : une Période lissée normale (pas de clôture)
        garde la provision contractuelle."""
        souscription = self._souscription_lissee('RSC-CLOTURE-NORMAL', 'PDL_CLOTURE_NORMAL')
        self._grille_moulin('Grille Clôture Normal')
        periode = self.env['souscription.periode'].create(
            {
                'souscription_id': souscription.id,
                'date_debut': date(2024, 3, 1),
                'date_fin': date(2024, 4, 1),
                'energie_base_kwh': 250.0,
            }
        )
        periode._facturer()
        self.assertEqual(periode.provision_base_kwh, 200.0, 'toujours intacte après émission')

    def test_periode_de_cloture_lissee_tamponnee_au_reel_a_lemission(self):
        """AC1 (partiel) : la Période de clôture d'un lissé sorti (jours
        exacts déjà tronqués par electricore) se voit tamponner sa provision
        à la conso réelle, comme une non-lissée, à l'ÉMISSION de la facture
        (déplacé de la création par #267, tranche 3 du PRD #264)."""
        souscription = self._souscription_lissee('RSC-CLOTURE-REEL-UNIT', 'PDL_CLOTURE_REEL_UNIT')
        self._grille_moulin('Grille Clôture Réel Unit')
        souscription.date_fin = date(2024, 6, 11)

        periode = self.env['souscription.periode']._amorcer_depuis_meta(
            souscription,
            periode_meta(
                ref_situation_contractuelle='RSC-CLOTURE-REEL-UNIT',
                debut='2024-06-01',
                fin='2024-06-12',
                mois_annee='2024-06',
                energie_base_kwh=90.0,
                turpe_fixe_eur=3.0,
                turpe_variable_eur=1.2,
                cta_eur=0.4,
                source_hash='H-CLOTURE-REEL-UNIT',
            ),
        )
        self.assertEqual(periode.jours, 11, 'jours exacts, déjà tronqués côté electricore')
        self.assertEqual(periode.provision_base_kwh, 200.0, 'provision contractuelle avant facturation')

        facture = periode._facturer()
        self.assertEqual(periode.provision_base_kwh, 90.0, 'au réel : tamponnée à la conso réelle, à l’émission')
        ligne_abo = facture.invoice_line_ids.filtered(lambda l: l.quantity == 11)
        self.assertEqual(len(ligne_abo), 1, "l'abonnement porte les 11 jours exacts")


@tagged('souscriptions', 'souscriptions_cloture_campagne', 'post_install', '-at_install')
class TestRegulariserClotures(SouscriptionsTestCase):
    """`souscription.campagne.facturation.action_regulariser_clotures` : la
    régul de clôture, ordinaire, émise pour toute souscription
    `en_attente_cloture` — critères d'acceptation de #248."""

    def _souscription_lissee(self, ref, pdl, provision=200.0):
        return self.env['souscription.souscription'].create(
            {
                'partner_id': self.partner_test.id,
                'pdl': pdl,
                'puissance_souscrite': '6',
                'type_tarif': 'base',
                'date_debut': date(2023, 1, 1),
                'lisse': True,
                'provision_mensuelle_kwh': provision,
                'regime_prix': 'moulin',
                'ref_situation_contractuelle': ref,
            }
        )

    def _grille_moulin(self, name):
        # date_fin est dérivée (#309) : jamais passée en création.
        grille = self.env['grille.prix'].create(
            {
                'name': name,
                'date_debut': date(2024, 1, 1),
                'active': True,
                'regime_prix': 'moulin',
            }
        )
        build_grille_lignes(self.env, grille, prix_base=0.15, prix_hp=0.18, prix_hc=0.12)
        return grille

    def _periode_legacy(self, souscription, mois_index, **overrides):
        debut = date(2024, mois_index, 1)
        fin = date(2024, mois_index + 1, 1)
        vals = {
            'souscription_id': souscription.id,
            'date_debut': debut,
            'date_fin': fin,
            'provision_base_kwh': 200.0,
            'energie_base_kwh': 200.0,
            'qualite': 'réelle',
            'statut_communication': 'communicante',
            'facture_legacy_ref': f'LEGACY-{souscription.pdl}-{mois_index}',
        }
        vals.update(overrides)
        return self.env['souscription.periode'].create(vals)

    def _campagne(self, mois):
        return self.env['souscription.campagne.facturation'].create({'mois': mois})

    def _regulariser(self, campagne):
        """Le clic, puis le cron réel (#407 : même tâche de fond que « Facturer »)."""
        campagne.action_facturer()
        with self.enter_registry_test_mode():
            self.env.ref('souscriptions_odoo.ir_cron_facturer_mois').method_direct_trigger()
        self.assertFalse(campagne.facturation_en_cours)

    def _sans_appel_reseau(self):
        return patcher_client_fabrique(client_flux_factice('meta_periodes', []))

    # --- AC1 : sortie d'un lissé, dernière mensuelle au réel + régul de
    # clôture soldant les mois antérieurs ---

    def test_derniere_mensuelle_lissee_au_reel_puis_regul_solde_le_passe(self):
        souscription = self._souscription_lissee('RSC-CLOTURE-REEL', 'PDL_CLOTURE_REEL')
        self._grille_moulin('Grille Clôture Réel')

        mai = self._periode_legacy(souscription, 5, energie_base_kwh=225.0)  # écart +25

        souscription.date_fin = date(2024, 6, 11)
        self.assertEqual(souscription.etat, 'en_attente_cloture')

        periode_juin = self.env['souscription.periode']._amorcer_depuis_meta(
            souscription,
            periode_meta(
                ref_situation_contractuelle='RSC-CLOTURE-REEL',
                debut='2024-06-01',
                fin='2024-06-12',
                mois_annee='2024-06',
                energie_base_kwh=90.0,
                turpe_fixe_eur=3.0,
                turpe_variable_eur=1.2,
                cta_eur=0.4,
                source_hash='H-CLOTURE-REEL-JUIN',
            ),
        )
        self.assertEqual(periode_juin.jours, 11)

        # « Mensuelles » : facturation normale de la campagne.
        periode_juin._facturer()
        self.assertEqual(periode_juin.provision_base_kwh, 90.0, 'juin au réel')
        self.assertEqual(souscription.etat, 'en_attente_cloture', 'mai pas encore soldé')

        # « Réguls de clôture ».
        campagne = self._campagne(date(2024, 6, 1))
        with self._sans_appel_reseau():
            self._regulariser(campagne)
        self.assertTrue(any('Émises : 1' in corps for corps in campagne.message_ids.mapped('body')))

        regularisations = souscription.regularisation_ids.filtered(lambda r: r.etat == 'facturee')
        self.assertEqual(len(regularisations), 1)
        regularisation = regularisations
        self.assertEqual(len(regularisation.ligne_ids), 1, 'seul mai porte un écart')
        self.assertAlmostEqual(regularisation.ligne_ids.ecart_kwh, 25.0, places=2)

        # AC3 : tous les mois « régularisée », souscription resiliee.
        self.assertEqual(mai.regularisation_id, regularisation)
        self.assertEqual(periode_juin.regularisation_id, regularisation, 'écart nul compris : couverte quand même')
        self.assertTrue(mai.legacy_regularisee)
        self.assertTrue(periode_juin.legacy_regularisee)
        self.assertEqual(souscription.etat, 'resiliee')

    # --- AC2 (+ AC5) : mensualité déjà émise avant détection -> la régul
    # avale l'écart, trop-perçu -> avoir ---

    def test_mensualite_deja_emise_avant_detection_lecart_est_avale_par_la_regul(self):
        souscription = self._souscription_lissee('RSC-CLOTURE-DEJA-EMISE', 'PDL_CLOTURE_DEJA_EMISE')
        self._grille_moulin('Grille Clôture Déjà Émise')

        periode_juin = self.env['souscription.periode'].create(
            {
                'souscription_id': souscription.id,
                'date_debut': date(2024, 6, 1),
                'date_fin': date(2024, 7, 1),
                'qualite': 'réelle',
                'statut_communication': 'communicante',
                'energie_base_kwh': 200.0,
                'source_hash': 'H-JUIN-AVANT-SORTIE',
            }
        )
        self.assertEqual(periode_juin.provision_base_kwh, 200.0)

        periode_juin._facturer()
        self.assertEqual(periode_juin.provision_base_kwh, 200.0, 'déjà facturée avant détection : aucun tampon')

        # Sortie détectée après coup : la clôture tombe rétroactivement dans
        # le mois déjà facturé — aucun cas spécial (`facture_id` bloque déjà
        # `_tamponner_provision`).
        souscription.date_fin = date(2024, 6, 11)
        self.assertTrue(periode_juin._est_periode_cloture())

        # electricore raffine ensuite le mesuré (nouvelle empreinte) : la
        # vraie conso des 11 jours, plus faible que le mois plein provisionné.
        periode_juin._rafraichir_depuis_meta(
            periode_meta(
                source_hash='H-JUIN-REEL-TRONQUE',
                energie_base_kwh=80.0,
                turpe_fixe_eur=0.0,
                turpe_variable_eur=0.0,
                cta_eur=0.0,
                taux_accise_eur_mwh=0.0,
            )
        )
        self.assertAlmostEqual(periode_juin.ecart_base_kwh, -120.0, places=2)

        campagne = self._campagne(date(2024, 6, 1))
        with self._sans_appel_reseau():
            self._regulariser(campagne)

        self.assertEqual(periode_juin.provision_base_kwh, 80.0, "l'écart est avalé : même conso au total")
        self.assertEqual(periode_juin.ecart_base_kwh, 0.0)
        regularisation = souscription.regularisation_ids.filtered(lambda r: r.etat == 'facturee')
        self.assertEqual(len(regularisation), 1)
        self.assertEqual(regularisation.facture_id.move_type, 'out_refund', 'trop-perçu -> avoir')
        self.assertTrue(periode_juin.legacy_regularisee)
        self.assertEqual(souscription.etat, 'resiliee')

    # --- AC4 : plus aucune Période ni facture créée après la sortie ---

    def test_plus_aucune_periode_ni_facture_creee_apres_la_sortie(self):
        souscription = self._souscription_lissee('RSC-CLOTURE-APRES', 'PDL_CLOTURE_APRES')
        self._grille_moulin('Grille Clôture Après')
        souscription.date_fin = date(2024, 6, 11)

        campagne_juillet = self._campagne(date(2024, 7, 1))
        self.assertNotIn(souscription, campagne_juillet._souscriptions_facturables())

        # Même si electricore renverrait encore une méta-période de juillet
        # pour cette RSC, le périmètre — pas le flux — est la garde.
        meta_juillet = periode_meta(
            ref_situation_contractuelle='RSC-CLOTURE-APRES',
            pdl='PDL_CLOTURE_APRES',
            mois_annee='2024-07',
            debut='2024-07-01',
            fin='2024-08-01',
            energie_base_kwh=200.0,
            turpe_variable_eur=3.0,
            cta_eur=1.0,
            source_hash='H-JUILLET-JAMAIS',
        )
        with patcher_client_fabrique(client_flux_factice('meta_periodes', [meta_juillet])):
            self.env['souscription.pull.meta.periodes.service'].pull(
                campagne_juillet._souscriptions_facturables(), campagne_juillet.mois
            )

        self.assertFalse(
            self.env['souscription.periode'].search(
                [('souscription_id', '=', souscription.id), ('mois', '=', date(2024, 7, 1))]
            ),
            'souscription hors périmètre de juillet : aucune Période créée malgré le flux',
        )

    # --- Idempotence structurelle : hors de la file, non-événement ---

    def test_regulariser_clotures_reste_no_op_une_fois_resiliee(self):
        souscription = self._souscription_lissee('RSC-CLOTURE-IDEMP', 'PDL_CLOTURE_IDEMP')
        self._grille_moulin('Grille Clôture Idemp')
        self._periode_legacy(souscription, 1, energie_base_kwh=225.0)
        souscription.date_fin = date(2024, 1, 31)

        campagne = self._campagne(date(2024, 2, 1))
        with self._sans_appel_reseau():
            self._regulariser(campagne)
        self.assertEqual(souscription.etat, 'resiliee')
        nb_regularisations = len(souscription.regularisation_ids)

        with self._sans_appel_reseau():
            self._regulariser(campagne)

        self.assertEqual(len(souscription.regularisation_ids), nb_regularisations, 'plus dans la file : non-événement')

    # --- Une erreur ne coûte que son contrat (#407) ---

    def test_une_cloture_en_erreur_n_arrete_pas_les_autres(self):
        self._grille_moulin('Grille Clôture Erreur')
        contrats = self.env['souscription.souscription']
        for i in (1, 2):
            contrat = self._souscription_lissee(f'RSC-CLOTURE-ERR-{i}', f'PDL_CLOTURE_ERR_{i}')
            self._periode_legacy(contrat, 1, energie_base_kwh=225.0)
            contrat.date_fin = date(2024, 1, 31)
            contrats |= contrat
        ko, saine = contrats
        facturer = type(ko.regularisation_ids)._facturer

        def planter(regularisation):
            facture = facturer(regularisation)
            if regularisation.souscription_id == ko:
                raise UserError('panne après émission')
            return facture

        campagne = self._campagne(date(2024, 2, 1))
        with (
            self._sans_appel_reseau(),
            patch.object(type(ko.regularisation_ids), '_facturer', planter),
            mute_logger('odoo.addons.souscriptions_odoo.models.core.souscription_campagne'),
        ):
            self._regulariser(campagne)

        self.assertEqual(saine.etat, 'resiliee')
        self.assertEqual(ko.etat, 'en_attente_cloture')
        self.assertFalse(ko.regularisation_ids, 'rien ne reste de la tentative')
        self.assertEqual(ko.periode_ids.provision_base_kwh, 200.0)
        recap = next(corps for corps in campagne.message_ids.mapped('body') if 'Clôtures soldées : 1' in corps)
        self.assertIn('panne après émission', recap)
        self.assertIn(f'data-oe-id="{ko.id}"', recap, 'lien vers le contrat fautif')

        # La clôture ratée rejoint la pile, sur sa Période de clôture (#409).
        self.assertTrue(ko._periode_cloture().a_la_main)
        self.assertIn('panne après émission', ko._periode_cloture().consigne)
        self.assertFalse(saine._periode_cloture().a_la_main)

    # --- Le reste d'un chèque énergie se rembourse, depuis la pile (#409) ---

    def _contrat_sorti_avec_cheque(self, montant):
        client = self.env['res.partner'].create({'name': 'Usager sorti', 'email': 'sorti@example.com'})
        contrat = self._souscription_lissee('RSC-CLOTURE-CHEQUE', 'PDL_CLOTURE_CHEQUE')
        contrat.partner_id = client
        self._periode_legacy(contrat, 1, energie_base_kwh=225.0)  # écart +25 kWh : facture de clôture
        contrat.date_fin = date(2024, 1, 31)
        cheque = self.env['souscription.cheque_energie'].create(
            {'numero': 'CHQ-SORTIE', 'partner_id': client.id, 'montant': montant, 'date_expiration': date(2025, 3, 31)}
        )
        cheque.action_valider()
        return contrat, cheque

    def test_le_reste_du_cheque_a_rembourser_rejoint_la_pile(self):
        self._grille_moulin('Grille Clôture Chèque')
        contrat, cheque = self._contrat_sorti_avec_cheque(194.0)

        with self._sans_appel_reseau():
            self._regulariser(self._campagne(date(2024, 2, 1)))

        self.assertEqual(contrat.etat, 'resiliee')
        self.assertGreater(cheque.solde, 0, 'la facture de clôture a consommé une partie du chèque')
        periode = contrat._periode_cloture()
        self.assertTrue(periode.a_la_main)
        self.assertIn('cloture', periode.raisons)
        self.assertIn(f'{cheque.solde:.2f}', periode.consigne)

        periode.verification_note = 'Remboursé par virement le 5 février'
        periode.action_verifier()
        self.assertFalse(periode.a_la_main)

    def test_un_cheque_consomme_par_la_cloture_ne_va_pas_dans_la_pile(self):
        self._grille_moulin('Grille Clôture Chèque Consommé')
        contrat, cheque = self._contrat_sorti_avec_cheque(1.0)

        with self._sans_appel_reseau():
            self._regulariser(self._campagne(date(2024, 2, 1)))

        self.assertFalse(cheque.solde)
        self.assertFalse(contrat._periode_cloture().a_la_main)

    def test_un_cheque_valide_apres_la_sortie_rejoint_la_pile(self):
        """Le client envoie son chèque après être parti : il faut quand même le rembourser."""
        self._grille_moulin('Grille Clôture Chèque Tardif')
        contrat, _cheque = self._contrat_sorti_avec_cheque(1.0)  # consommé par la clôture
        with self._sans_appel_reseau():
            self._regulariser(self._campagne(date(2024, 2, 1)))
        self.assertFalse(contrat._periode_cloture().a_la_main)

        tardif = self.env['souscription.cheque_energie'].create(
            {
                'numero': 'CHQ-TARDIF',
                'partner_id': contrat.partner_id.id,
                'montant': 50.0,
                'date_expiration': date(2025, 3, 31),
            }
        )
        tardif.action_valider()

        self.assertTrue(contrat._periode_cloture().a_la_main)

    def test_pas_de_remboursement_si_un_nouveau_contrat_attend_sa_rsc(self):
        """Déménagement : le chèque servira sur le nouveau contrat."""
        self._grille_moulin('Grille Clôture Déménagement')
        contrat, _cheque = self._contrat_sorti_avec_cheque(194.0)
        self.env['souscription.souscription'].create(
            {
                'partner_id': contrat.partner_id.id,
                'pdl': 'PDL_NOUVEAU_LOGEMENT',
                'puissance_souscrite': '6',
                'type_tarif': 'base',
                'date_debut': date(2024, 2, 1),
            }
        )
        with self._sans_appel_reseau():
            self._regulariser(self._campagne(date(2024, 2, 1)))

        self.assertFalse(contrat._periode_cloture().a_la_main)
