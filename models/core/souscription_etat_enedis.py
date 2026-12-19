"""L'état Enedis des contrats se recopie (#416, electricore #783, ADR-0059).

Enedis est la vérité terrain : ce qu'il sait du point se recopie, ne se saisit plus
et ne se compare pas. Une valeur qu'Enedis ne donne pas (`None`) reste saisie à la
main. La date de sortie a déjà son propre tirage (sorties C15, ADR 0031) ; le
segment n'a pas encore de champ sur le contrat (#386).
"""

from odoo import _, api, fields, models

from .electricore_client_fabrique import traduire_exceptions_electricore

FORMULES = {'base': 'base', 'hp_hc': 'hphc'}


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
        contrats = self.search([('ref_situation_contractuelle', '!=', False), ('etat', '!=', 'resiliee')])
        if not contrats:
            return
        par_rsc = {c.ref_situation_contractuelle: c for c in contrats}
        with traduire_exceptions_electricore():
            etat = self.env['souscription.electricore.client'].client().etat_enedis(list(par_rsc))
        for ligne in etat.contrats:
            contrat = par_rsc.get(ligne.ref_situation_contractuelle)
            if contrat and ligne.connue:
                contrat._recopier_depuis(ligne)

    def _recopier_depuis(self, ligne):
        self.ensure_one()
        vals = {}
        kva = ligne.puissance_souscrite_kva
        # Au-delà de la grille (C4), la puissance reste écrite à la main.
        if kva and float(kva).is_integer() and str(int(kva)) in dict(self._fields['puissance_souscrite'].selection):
            vals.update(puissance_souscrite=str(int(kva)), enedis_puissance=True)
        if ligne.formule_tarifaire_fournisseur in FORMULES:
            vals.update(type_tarif=FORMULES[ligne.formule_tarifaire_fournisseur], enedis_formule=True)
        if ligne.date_entree:
            vals.update(date_debut=ligne.date_entree, enedis_date_entree=True)
        if ligne.num_compteur:
            vals.update(ref_compteur=ligne.num_compteur, enedis_compteur=True)
        changes = {champ: valeur for champ, valeur in vals.items() if self[champ] != valeur}
        if not changes:
            return
        libelles = [
            f'{self._fields[champ].string} : {self[champ] or "—"} → {valeur}'
            for champ, valeur in changes.items()
            if not champ.startswith('enedis_')
        ]
        self.write(changes)
        if libelles:
            self.message_post(body=_("Recopié d'Enedis : %s.", ' ; '.join(libelles)))
