"""L'état Enedis des contrats se recopie (#416, electricore #783, ADR-0059).

Enedis est la vérité terrain : ce qu'il sait du point se recopie, ne se saisit plus
et ne se compare pas. Une valeur qu'Enedis ne donne pas (`None`) reste saisie à la
main. La date de sortie a déjà son propre tirage (sorties C15, ADR 0031) ; le
segment n'a pas encore de champ sur le contrat (#386).
"""

import logging

from odoo import _, api, fields, models
from psycopg2 import OperationalError

from .electricore_client_fabrique import traduire_exceptions_electricore
from .souscription_periode import FORMULES

_logger = logging.getLogger(__name__)


class SouscriptionEtatEnedis(models.Model):
    _inherit = 'souscription.souscription'

    # Recopiés d'Enedis : le champ ne se saisit plus (cf. la vue).
    enedis_puissance = fields.Boolean(readonly=True, copy=False)
    enedis_formule = fields.Boolean(readonly=True, copy=False)
    enedis_date_entree = fields.Boolean(readonly=True, copy=False)
    enedis_compteur = fields.Boolean(readonly=True, copy=False)

    @api.model
    def _recopier_etat_enedis(self):
        """Un seul appel pour toutes nos RSC : electricore en déduit aussi les points
        sans contrat, un lot partiel les fausserait."""
        # Même sans contrat : sur un périmètre neuf, chaque point en service est à ranger.
        contrats = self.search([('ref_situation_contractuelle', '!=', False), ('etat', '!=', 'resiliee')])
        par_rsc = {c.ref_situation_contractuelle: c for c in contrats}
        with traduire_exceptions_electricore():
            etat = self.env['souscription.electricore.client'].client().etat_enedis(list(par_rsc))
        self.env['souscription.point.sans.contrat']._synchroniser(etat.points_sans_contrat)
        for ligne in etat.contrats:
            contrat = par_rsc.get(ligne.ref_situation_contractuelle)
            if not (contrat and ligne.connue):
                continue
            # Une erreur ne coûte que son contrat : jamais tout le passage du matin.
            try:
                with self.env.cr.savepoint():
                    contrat._recopier_depuis(ligne)
            except OperationalError:
                raise
            except Exception as exc:
                _logger.warning('Recopie Enedis de %s : échec.', contrat.name, exc_info=True)
                contrat.message_post(body=_("Recopie de l'état Enedis : échec — %s", exc))

    def _recopier_depuis(self, ligne):
        """Ce qu'Enedis donne se recopie et passe en lecture seule ; ce qu'il ne donne
        pas (ou plus) redevient saisissable, la valeur en place est gardée."""
        self.ensure_one()
        vals = {}
        kva = ligne.puissance_souscrite_kva
        grille = dict(self._fields['puissance_souscrite'].selection)
        # Hors grille (C4), la puissance s'écrit à la main.
        puissance = str(int(kva)) if kva and float(kva).is_integer() and str(int(kva)) in grille else None
        if self.puissance_hors_grille:
            puissance = None
        vals['enedis_puissance'] = bool(puissance)
        if puissance:
            vals['puissance_souscrite'] = puissance
        formule = FORMULES.get(ligne.formule_tarifaire_fournisseur)
        vals['enedis_formule'] = bool(formule)
        if formule:
            vals['type_tarif'] = formule
        vals['enedis_date_entree'] = bool(ligne.date_entree)
        if ligne.date_entree:
            vals['date_debut'] = ligne.date_entree
        vals['enedis_compteur'] = bool(ligne.num_compteur)
        if ligne.num_compteur:
            vals['ref_compteur'] = ligne.num_compteur
        changes = {champ: valeur for champ, valeur in vals.items() if self[champ] != valeur}
        if not changes:
            return
        libelles = [
            f'{self._fields[champ].string} : {self._libelle(champ, self[champ])} → {self._libelle(champ, valeur)}'
            for champ, valeur in changes.items()
            if not champ.startswith('enedis_')
        ]
        self.with_context(recopie_enedis=True).write(changes)
        if libelles:
            self.message_post(body=_("Recopié d'Enedis : %s.", ' ; '.join(libelles)))

    def _libelle(self, champ, valeur):
        if not valeur:
            return '—'
        if self._fields[champ].type == 'selection':
            return dict(self._fields[champ]._description_selection(self.env)).get(valeur, valeur)
        return valeur
