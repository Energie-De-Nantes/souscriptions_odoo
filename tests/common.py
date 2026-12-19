"""
Helpers et mixins communs pour les tests du module souscriptions.
"""

from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from odoo.addons.souscriptions_odoo.models.core import electricore_client_fabrique as _fabrique_module
from odoo.tests.common import TransactionCase

# --- Couture de test electricore (ADR 0024 §6, #222) ---
#
# Aucun faux transport complet : on patche soit la méthode de transport
# NOMMÉE de l'appelant (`_appeler`, `_tirer_prestations`...), soit — pour les
# endpoints en flux (meta_periodes/chronologie) — le client rendu par la
# fabrique unique. Partagé par toutes les suites d'endpoint (résolution RSC,
# pull méta-périodes, sync F15, chronologie).


def patcher_transport(model_cls, method_name, *, return_value=None, side_effect=None):
    """Patch de la méthode de transport nommée d'un appelant — la couture de
    test décidée par ADR 0024 §6. Seul le point qui parle réseau est
    remplacé ; mapping et écriture restent réels."""
    return patch.object(model_cls, method_name, return_value=return_value, side_effect=side_effect)


def patcher_client_fabrique(client):
    """Patch la fabrique unique (`souscription.electricore.client`, ADR 0024)
    pour qu'elle rende `client` sans construire de vrai client ni lire la
    config — la garde paquet/config est testée une fois dans
    test_electricore_client_fabrique.py, jamais re-testée par les suites
    d'endpoint."""
    return patch.object(_fabrique_module.SouscriptionElectricoreClient, 'client', return_value=client)


@contextmanager
def flux_electricore(items):
    """Mime un `JsonlStream` electricore : context manager itérable à usage
    unique (cf. electricore_client.streaming.JsonlStream)."""
    yield iter(items)


def client_flux_factice(endpoint, items=(), *, leve=None):
    """Client electricore factice dont l'unique endpoint en flux (`meta_periodes`
    ou `chronologie`) rend `items`, ou lève `leve` — à l'ouverture, à chaque
    appel (`side_effect`, jamais `return_value` : un flux est à usage unique,
    un `MagicMock` en `return_value` casse un 2ᵉ appel, #158)."""
    client = MagicMock()
    method = getattr(client, endpoint)
    if leve is not None:
        method.side_effect = leve
    else:
        method.side_effect = lambda *args, **kwargs: flux_electricore(items)
    return client


def resultat_rsc(id_affaire, rsc=None, error=None):
    """Stub duck-typé de `ResultatResolutionRsc` (contrat RSC, xor rsc/error)."""
    return SimpleNamespace(id_affaire=id_affaire, ref_situation_contractuelle=rsc, error=error)


def ligne_sortie(ref_situation_contractuelle, date_sortie, *, evenement_declencheur='RES', pdl='14000000000001'):
    """Stub duck-typé de `LigneSortie` (electricore-client 0.5.0,
    `electricore_client/models/sorties.py`) : mêmes attributs, jamais
    l'import réel (garde absente en CI, #246/ADR 0031)."""
    return SimpleNamespace(
        ref_situation_contractuelle=ref_situation_contractuelle,
        pdl=pdl,
        evenement_declencheur=evenement_declencheur,
        date_sortie=date_sortie,
    )


def client_sorties_factice(items=(), *, leve=None):
    """Client electricore factice dont l'unique endpoint utilisé (`sorties`,
    un RPC — pas un flux) rend la liste `items`, ou lève `leve`."""
    client = MagicMock()
    if leve is not None:
        client.sorties.side_effect = leve
    else:
        client.sorties.return_value = list(items)
    return client


def periode_meta(**overrides):
    """Stub duck-typé de `PeriodeMeta` (contrat v3, ADR 0011/0020) : miroir
    **complet** (~20 champs) du modèle pydantic réel, mêmes noms — le mapping
    ne fait aucune traduction — y compris `pdl`, `nb_jours`,
    `formule_tarifaire_acheminement` que le mapping ne lit pas (même
    philosophie que `resultat_rsc`/`ligne_sortie`). Défauts réalistes (280 kWh,
    TURPE 8,5/4,2 €, CTA 1,1 €, accise 21,0) repris du `_periode_meta`
    canonique de test_pull_meta_periodes.py.

    Centralise ce qui était ré-encodé à la main dans 5 sites (#356).
    Renversement assumé de la note « dupliqué ici (petit, local) pour ne pas
    coupler les deux suites de tests » qui accompagnait l'ancien
    `test_regularisation._meta_stub` : le couplage au contrat pydantic v3
    existait déjà, juste invisible derrière 5 copies indépendantes — et
    `common.py` couple déjà ces suites via `client_flux_factice`/
    `patcher_client_fabrique`. Un passage v3→v4 du contrat ne touche plus
    qu'un seul endroit.

    Les suites régul/tampon posent leurs zéros (TURPE/CTA/accise/énergie) en
    overrides **explicites** au site d'appel plutôt que d'hériter d'un
    wrapper local : ces zéros sont porteurs de sens (écart mesuré − facturé
    lisible de tête), ils doivent se voir."""
    base = dict(
        ref_situation_contractuelle='RSC-00000000000001',
        pdl=None,
        mois_annee='2024-01',
        debut='2024-01-01',
        fin='2024-02-01',
        nb_jours=31,
        puissance_moyenne_kva=6.0,
        formule_tarifaire_acheminement='CU4',
        formule_tarifaire_fournisseur=None,
        date_changement_formule_fournisseur=None,
        nouvelle_formule_tarifaire_fournisseur=None,
        energie_base_kwh=280.0,
        energie_hp_kwh=None,
        energie_hc_kwh=None,
        ventilation_hp_hc_complete=None,
        turpe_fixe_eur=8.5,
        turpe_variable_eur=4.2,
        cta_eur=1.1,
        taux_accise_eur_mwh=21.0,
        has_changement=False,
        qualite='réelle',
        statut_communication='communicante',
        releves_utilises=[],
        signalements=[],
        source_hash='hash-abc123',
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def objet_releve(**overrides):
    """Stub duck-typé d'`ObjetReleve` (contrat v3) — stub enfant de
    `periode_meta` (même contrat, champ `releves_utilises`) : mêmes
    attributs, valeurs par défaut à None pour les champs optionnels du
    contrat. `famille_cadrans` (#139, source autoritative du calendrier de
    comptage) par défaut à `None` — clé absente côté electricore, comportement
    des appelants existants inchangé."""
    base = dict(
        releve_id='ELC-RELEVE-001',
        date_releve='2024-01-31',
        nature_index='reel',
        origine_releve='flux_R151',
        evenement=None,
        index_base_kwh=None,
        index_hp_kwh=None,
        index_hc_kwh=None,
        index_hph_kwh=None,
        index_hch_kwh=None,
        index_hpb_kwh=None,
        index_hcb_kwh=None,
        famille_cadrans=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


# Tarif d'abonnement affine (ADR 0018) : base 3 kVA + coefficient par kVA.
# prix_an(P) = base + coef * (P - 3)
ABO_BASE_3KVA_STD = 150.0
ABO_COEF_KVA_STD = 12.0
ABO_BASE_3KVA_SOL = 120.0
ABO_COEF_KVA_SOL = 10.0


def abo_annuel_std(puissance_kva):
    """Tarif annuel standard attendu (€/an) pour une puissance, selon l'affine."""
    return ABO_BASE_3KVA_STD + ABO_COEF_KVA_STD * (float(puissance_kva) - 3.0)


def abo_annuel_sol(puissance_kva):
    """Tarif annuel solidaire attendu (€/an) pour une puissance, selon l'affine."""
    return ABO_BASE_3KVA_SOL + ABO_COEF_KVA_SOL * (float(puissance_kva) - 3.0)


# Tarifs annuels par puissance dérivés de l'affine, pour les assertions des tests
# qui raisonnent encore en €/an par palier (le tarif est désormais calculé, pas
# énuméré dans la grille).
_PUISSANCES = ('3', '6', '9', '12', '15', '18', '24', '30', '36')
ABO_ANNUEL_STD = {p: abo_annuel_std(p) for p in _PUISSANCES}
ABO_ANNUEL_SOL = {p: abo_annuel_sol(p) for p in _PUISSANCES}


def build_grille_lignes(
    env,
    grille,
    *,
    prix_base,
    prix_hp,
    prix_hc,
    base_std=ABO_BASE_3KVA_STD,
    coef_std=ABO_COEF_KVA_STD,
    base_sol=ABO_BASE_3KVA_SOL,
    coef_sol=ABO_COEF_KVA_SOL,
):
    """Crée les 8 lignes d'une grille : 2 abonnement (affine) + 6 énergie.

    L'abonnement est une ligne par univers (ADR 0018) portant le tarif affine
    base 3 kVA + coefficient par kVA ; l'univers est porté par le produit du
    catalogue (ADR 0013), jamais ré-encodé ici. Énergies inchangées.
    """
    std = env.ref('souscriptions_odoo.souscriptions_product_abonnement_standard')
    sol = env.ref('souscriptions_odoo.souscriptions_product_abonnement_solidaire')
    base = env.ref('souscriptions_odoo.souscriptions_product_energie_base')
    hp = env.ref('souscriptions_odoo.souscriptions_product_energie_hp')
    hc = env.ref('souscriptions_odoo.souscriptions_product_energie_hc')
    base_sol_prod = env.ref('souscriptions_odoo.souscriptions_product_energie_base_solidaire')
    hp_sol = env.ref('souscriptions_odoo.souscriptions_product_energie_hp_solidaire')
    hc_sol = env.ref('souscriptions_odoo.souscriptions_product_energie_hc_solidaire')

    vals = [
        {
            'grille_id': grille.id,
            'product_id': std.id,
            'type_produit': 'abonnement',
            'prix_base_3kva': base_std,
            'coef_kva': coef_std,
        },
        {
            'grille_id': grille.id,
            'product_id': sol.id,
            'type_produit': 'abonnement',
            'prix_base_3kva': base_sol,
            'coef_kva': coef_sol,
        },
    ]
    vals += [
        {'grille_id': grille.id, 'product_id': base.id, 'type_produit': 'energie', 'prix_unitaire': prix_base},
        {'grille_id': grille.id, 'product_id': hp.id, 'type_produit': 'energie', 'prix_unitaire': prix_hp},
        {'grille_id': grille.id, 'product_id': hc.id, 'type_produit': 'energie', 'prix_unitaire': prix_hc},
        # Jumeaux solidaires (ADR 0013) : mêmes prix énergie, produits isolés.
        {'grille_id': grille.id, 'product_id': base_sol_prod.id, 'type_produit': 'energie', 'prix_unitaire': prix_base},
        {'grille_id': grille.id, 'product_id': hp_sol.id, 'type_produit': 'energie', 'prix_unitaire': prix_hp},
        {'grille_id': grille.id, 'product_id': hc_sol.id, 'type_produit': 'energie', 'prix_unitaire': prix_hc},
    ]
    return env['grille.prix.ligne'].create(vals)


class SouscriptionsTestMixin:
    """Mixin commun pour les tests de souscriptions avec données partagées."""

    @classmethod
    def setUpSouscriptionsData(cls):
        """
        Setup des données communes de test pour souscriptions.
        À appeler dans setUpClass ou setUp des tests qui en ont besoin.
        """
        # Client de test standard
        cls.partner_test = cls.env['res.partner'].create(
            {
                'name': 'Client Test Standard',
                'street': '123 rue de Test',
                'city': 'TestVille',
                'zip': '12345',
                'country_id': cls.env.ref('base.fr').id,
                'email': 'test@example.com',
            }
        )

        # Client entreprise
        cls.partner_company = cls.env['res.partner'].create(
            {
                'name': 'Entreprise Test SARL',
                'additional_identifiers': {'FR_SIRET': '73282932000074'},
                'street': '456 avenue du Test',
                'city': 'TestVille Pro',
                'zip': '67890',
                'country_id': cls.env.ref('base.fr').id,
            }
        )

        # Grille de prix active avec lignes, pour que la facturation
        # fonctionne sans dépendre des données de démo. La grille est résolue
        # par date (get_grille_active), jamais par un drapeau (ADR 0018).
        # date_fin est dérivée (#309) : rien à saisir, aucune grille suivante
        # du même régime -> la grille reste ouverte.
        cls.grille_prix = cls.env['grille.prix'].create(
            {
                'name': 'Grille Test',
                'date_debut': date(2024, 1, 1),
                'active': True,
            }
        )
        build_grille_lignes(
            cls.env,
            cls.grille_prix,
            prix_base=0.15,
            prix_hp=0.18,
            prix_hc=0.12,
        )

        # Souscription Base standard
        cls.souscription_base = cls.env['souscription.souscription'].create(
            {
                'partner_id': cls.partner_test.id,
                'pdl': 'PDL_TEST_STANDARD',
                'puissance_souscrite': '6',
                'type_tarif': 'base',
                'date_debut': date(2024, 1, 1),
                'provision_mensuelle_kwh': 300.0,
                'ref_compteur': 'COMP_TEST_001',
            }
        )

        # Souscription HP/HC
        cls.souscription_hphc = cls.env['souscription.souscription'].create(
            {
                'partner_id': cls.partner_test.id,
                'pdl': 'PDL_TEST_HPHC',
                'puissance_souscrite': '9',
                'type_tarif': 'hphc',
                'date_debut': date(2024, 1, 1),
                'provision_hp_kwh': 200.0,  # Provision HP mensuelle
                'provision_hc_kwh': 120.0,  # Provision HC mensuelle
                'lisse': True,
                'ref_compteur': 'COMP_TEST_002',
            }
        )

    def create_test_periode(self, souscription, date_debut=None, date_fin=None, **kwargs):
        """
        Helper pour créer une période de test avec des données réalistes.

        Args:
            souscription: Instance de souscription
            date_debut: Date de début (défaut: 1er du mois courant)
            date_fin: Date de fin (défaut: fin du mois)
            **kwargs: Autres champs à surcharger

        Returns:
            Instance de souscription.periode
        """
        if not date_debut:
            date_debut = date(2024, 1, 1)
        if not date_fin:
            date_fin = date(2024, 1, 31)

        jours = (date_fin - date_debut).days + 1

        # Données par défaut selon le type de tarif
        if souscription.type_tarif == 'base':
            base_kwh = kwargs.pop('base_kwh', 280.0)
            defaults = {
                'energie_hph_kwh': base_kwh * 0.5,
                'energie_hpb_kwh': base_kwh * 0.2,
                'energie_hch_kwh': base_kwh * 0.2,
                'energie_hcb_kwh': base_kwh * 0.1,
                'provision_base_kwh': base_kwh if souscription.lisse else 0,
                'turpe_fixe': 8.5,
                'turpe_variable': base_kwh * 0.015,
            }
        else:  # HP/HC
            hp_kwh = kwargs.pop('hp_kwh', 200.0)
            hc_kwh = kwargs.pop('hc_kwh', 120.0)
            defaults = {
                'energie_hph_kwh': hp_kwh * 0.6,
                'energie_hpb_kwh': hp_kwh * 0.4,
                'energie_hch_kwh': hc_kwh * 0.6,
                'energie_hcb_kwh': hc_kwh * 0.4,
                'provision_hp_kwh': hp_kwh if souscription.lisse else 0,
                'provision_hc_kwh': hc_kwh if souscription.lisse else 0,
                'turpe_fixe': 12.8,
                'turpe_variable': (hp_kwh + hc_kwh) * 0.018,
            }

        # Merger avec les kwargs fournis
        data = {
            'souscription_id': souscription.id,
            'date_debut': date_debut,
            'date_fin': date_fin,
            'jours': jours,
            **defaults,
            **kwargs,  # Les kwargs écrasent les defaults
        }

        return self.env['souscription.periode'].create(data)

    def create_test_invoice(self, souscription, periode=None, **periode_kwargs):
        """
        Helper pour créer une facture de test complète.

        Args:
            souscription: Instance de souscription
            periode: Période existante ou None pour en créer une
            **periode_kwargs: Arguments pour create_test_periode si période=None

        Returns:
            Tuple (periode, facture)
        """
        if periode is None:
            periode = self.create_test_periode(souscription, **periode_kwargs)

        facture = periode._facturer()
        return periode, facture

    def facturer(self, souscriptions, mois=date(2099, 1, 1)):
        """Facture tout ce qui attend sur ces contrats ; un échec fait échouer le
        test au lieu de rejoindre la pile en silence."""
        for souscription in souscriptions:
            souscription._facturer(mois)
            self.assertFalse(any(souscription.periode_ids.mapped('echec_facturation')))

    def assert_invoice_structure(self, facture):
        """
        Helper pour vérifier la structure d'une facture d'énergie.

        Args:
            facture: Instance de account.move
        """
        expected_sections = ['Abonnement', 'Énergie']
        expected_notes = 2

        lines = facture.invoice_line_ids

        # Vérifier que c'est une facture d'énergie
        self.assertTrue(facture.is_facture_energie, "Devrait être une facture d'énergie")

        # Vérifier les sections
        sections = lines.filtered(lambda l: l.display_type == 'line_section')
        section_names = [s.name for s in sections]

        for expected_section in expected_sections:
            self.assertIn(expected_section, section_names, f"Section '{expected_section}' manquante")

        # Vérifier les notes TURPE
        notes = lines.filtered(lambda l: l.display_type == 'line_note')
        turpe_notes = [n for n in notes if 'turpe' in n.name.lower()]

        self.assertGreaterEqual(len(turpe_notes), expected_notes, f'Au moins {expected_notes} notes TURPE attendues')

        # Vérifier les lignes produit
        product_lines = lines.filtered(lambda l: l.display_type == 'product')
        self.assertGreater(len(product_lines), 0, 'Au moins une ligne produit attendue')


class SouscriptionsTestCase(SouscriptionsTestMixin, TransactionCase):
    """
    Classe de base pour les tests de souscriptions.
    Combine TransactionCase avec le mixin de données communes.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.setUpSouscriptionsData()
