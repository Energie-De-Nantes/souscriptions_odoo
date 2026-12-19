# Facturer le mois

## En deux mots

Chaque mois écoulé a son écran : le mois de facturation. Il se lit comme un
parcours : **données reçues → prêtes ou à la main → émises → envoyées →
réglées**. Les données arrivent seules chaque matin ; le cas courant se facture
d'un bouton ; tout ce qui sort du cas courant attend dans la pile « À la main »,
avec sa raison et la marche à suivre. La machine tire et calcule ; l'humain
traite les exceptions et décide d'émettre.

## Le geste au quotidien

### Ouvrir le mois

Menu **Souscriptions → Facturer le mois** : un mois par ligne, avec le nombre de
factures émises et le total TTC. On n'a rien à créer : chaque matin, le
**passage du matin** ouvre le mois qui vient de s'écouler s'il n'existe pas
encore, puis rapatrie ses données d'Enedis via notre moteur de calcul
electricore — les sorties de contrat, les consommations du mois, les prestations
à refacturer. Un mois ne s'ouvre qu'une fois terminé.

### Lire l'écran

En haut, une barre de compteurs : **Données reçues**, **Prêtes**, **À la
main**, **Émises**, **Envoyées**, **Réglées**, et le **Total émis TTC**. Un clic
sur un compteur filtre la liste des périodes juste en dessous, sans quitter
l'écran ; un clic sur une ligne ouvre la période, et le fil d'Ariane ramène au
mois.

Sous le titre, la ligne **« Et maintenant ? »** dit quoi faire : attendre les
données, traiter la pile, écrire la lettre du mois, facturer.

Deux encadrés n'apparaissent que s'il le faut :

- **Données pas encore arrivées** : trop de compteurs communicants n'ont pas
  encore de consommation pour le mois. Les périodes concernées attendent, et la
  facturation est refusée jusqu'au passage suivant.
- **Dernier passage en échec** : electricore n'a pas répondu. Rien n'a bougé ;
  « Données à jour le » donne l'heure du dernier passage réussi.

**Rafraîchir maintenant** relance le passage pour le mois affiché, sans attendre
le lendemain.

### Traiter la pile « À la main »

Une période y arrive quand le calcul automatique ne suffit pas : aucune donnée
d'Enedis, consommation incalculable sur un contrat non lissé, PDL différent,
lissé sans provision, contrat facturé à la main, réglages changés, prestation
Enedis au-dessus du seuil (3 € HT par défaut) à vérifier, clôture en échec, reste
d'un chèque énergie à rembourser à un·e usager·ère parti·e… Chacune dit
quoi faire. On corrige la cause, ou on signe « Vérifié à la main » avec un mot
d'explication (voir [facture](facture.md)). Les autres périodes n'attendent pas.

### Facturer le mois

Le bouton **Facturer le mois** montre d'abord un récapitulatif : combien de
factures vont partir (retards compris), pour quel montant hors taxes, l'écart
avec le mois précédent, ce qui reste à la main, et si la lettre du mois est
écrite. On confirme, l'écran rend la main, et une tâche de fond crée, émet et
envoie chaque facture, contrat par contrat. Elle survit à un redémarrage du
serveur et ne facture jamais deux fois. Les contrats sortis se soldent à la fin
du même passage (voir [regulariser](regulariser.md), section « La sortie
d'un·e usager·ère »). À la fin, une notification prévient la personne qui a
cliqué, et le récapitulatif est posté au journal du mois.

Il n'y a **pas de facture brouillon** : tout se corrige avant, sur la période.
Une facture émise est définitive.

Si un contrat échoue, rien n'est émis pour lui : sa période rejoint la pile avec
le message. Recliquer « Facturer le mois » reprend seulement ce qui manque, et
renvoie les factures émises qui ne sont pas parties (pas d'adresse, refus du
serveur mail).

### Relevés à commander

Le mois dit quand commander les relevés M023 sur SGE : trop tôt avant le jour
de commande (le 3 du mois suivant, réglable), puis à commander. Une fois la
demande déposée, cliquer **Relevés commandés** ; **Annuler** si on s'est
trompé·e.

### Prélèvements

Les prélèvements ne dépendent pas d'un mois : le menu **Prélèvements à
préparer** liste toutes les factures en prélèvement encore dues, rattrapages
compris (voir [encaisser](encaisser.md)).

### Lettre, notes et journal

- L'onglet **Lettre du mois** porte le texte qui accompagne les factures du mois,
  reporté du mois précédent (voir [mails](mails.md)).
- L'onglet **Notes** est le pense-bête du mois. Une note cochée « À reporter »
  et pas encore traitée se recopie dans le mois suivant.
- Le **journal du mois** (le fil de discussion de la fiche) reçoit le
  récapitulatif signé de chaque facturation, avec des liens vers les fiches en
  erreur.

!!! question "🤖 À valider avec vous"
    - Les prestations Enedis sous 3 € HT (mises en service télé-opérées…) partent
      seules ; au-dessus, elles s'arrêtent dans la pile. Les seuils se règlent
      dans Paramètres › Souscriptions › Seuils et alertes. Le bon niveau ?
    - La barre de compteurs reste visible tant qu'on est sur l'écran du mois,
      mais pas quand on ouvre une période ou la liste des factures. Ça suffit à
      l'usage, ou la voulez-vous partout ?

## Les règles du jeu

- **Un mois révolu à la fois.** On ne facture jamais un mois en cours.
- **Le cas courant part seul, le reste attend avec sa raison.** On ne vérifie
  pas le mois en bloc : seules les périodes de la pile demandent un regard.
- **Tout est signé.** La signature d'une période dit qui, quand et pourquoi ; la
  facturation s'exécute sous l'identité de la personne qui a cliqué, jamais sous
  un utilisateur technique.
- **On corrige avant, sur la période.** Après l'émission, toute correction passe
  par un avoir ou une régularisation (voir [facture](facture.md) et
  [regulariser](regulariser.md)).
- **Une adresse mail invalide n'empêche jamais d'émettre.** La facture est émise,
  et reste « Émise » tant qu'elle n'est pas partie.
- **Un échec n'emporte jamais les autres**, et un reclic ne refait jamais ce qui
  est déjà fait.
- **Les retards se rattrapent.** Un mois resté en attente est facturé avec le
  suivant, dans l'ordre.

!!! question "🤖 À valider avec vous"
    - Point en chantier : l'inaltérabilité des factures (le hachage anti-fraude)
      est un réglage à activer à la main sur le journal de ventes en production.
      Le module refuse de retoucher une facture émise, mais seul ce réglage le
      prouve. Qui le fait, et quand ?

## Sous le capot

- **Modèles** : `souscription.campagne.facturation` (le mois),
  `souscription.facturer.mois` (le récapitulatif) et `souscription.campagne.note`
  dans
  [models/core/souscription_campagne.py](https://github.com/Energie-De-Nantes/souscriptions_odoo/blob/main/models/core/souscription_campagne.py).
  L'état de chaque période est dérivé des périodes et des factures ; le mois ne
  garde que sa lettre, ses notes, le filtre affiché et l'état des deux tâches de
  fond.
- **Vues** :
  [views/core/souscription_campagne_views.xml](https://github.com/Energie-De-Nantes/souscriptions_odoo/blob/main/views/core/souscription_campagne_views.xml).
- **Crons** :
  [data/ir_cron_passage_matin.xml](https://github.com/Energie-De-Nantes/souscriptions_odoo/blob/main/data/ir_cron_passage_matin.xml)
  (le passage du matin),
  [data/ir_cron_facturer_mois.xml](https://github.com/Energie-De-Nantes/souscriptions_odoo/blob/main/data/ir_cron_facturer_mois.xml)
  (facturation et clôtures par paquets, reprise après redémarrage).
- **ADRs** :
  [0025 — le mois de facturation (amendée : un parcours, plus de DAG)](https://github.com/Energie-De-Nantes/souscriptions_odoo/blob/main/docs/adr/0025-campagne-facturation-dag-rollup-porte-verif-maille-campagne.md),
  [0035 — la tâche de fond : le clic pose une intention, le cron vidange](https://github.com/Energie-De-Nantes/souscriptions_odoo/blob/main/docs/adr/0035-campagne-etapes-lourdes-tache-de-fond-intention-vidange.md),
  [0036 — le mois naît tiré (amendée : par le passage du matin)](https://github.com/Energie-De-Nantes/souscriptions_odoo/blob/main/docs/adr/0036-campagne-nait-tiree-amorcage-creation-catalogue-interface-dag.md),
  [0011 — contrat de pull facturation, clé (RSC, mois)](https://github.com/Energie-De-Nantes/souscriptions_odoo/blob/main/docs/adr/0011-contrat-pull-facturation-electricore-cle-rsc-mois.md),
  [0034 — la lettre du mois](https://github.com/Energie-De-Nantes/souscriptions_odoo/blob/main/docs/adr/0034-lettre-du-mois-editorial-sur-campagne-squelette-en-git.md).
- Le contenu des factures : [facture](facture.md). Les clôtures :
  [regulariser](regulariser.md). Les règlements : [encaisser](encaisser.md).
  L'envoi : [mails](mails.md).
