# Vue d'ensemble

Cette page fait le tour du site en dix paragraphes : un par geste métier, dans
l'ordre de la navigation. Chaque paragraphe dit ce que la page couvre et à quel
moment on en a besoin — de quoi choisir sa porte d'entrée sans lire tout le
sommaire. Les mots du métier, eux, sont définis dans [lexique](lexique.md).

Par où commencer ? Pour une prise en main, trois pages suffisent : le contrat
([contrat.md](contrat.md)) pour comprendre la fiche centrale, la campagne ([facturer.md](facturer.md)) pour
le rythme mensuel, et la facture ([facture.md](facture.md)) pour savoir d'où viennent les
chiffres. Le reste se lit quand le besoin se présente — chaque page renvoie
vers ses voisines au bon moment.

Au fil des pages, vous croiserez des encarts « 🤖 À valider avec vous » : ce
sont les questions que la doc vous pose. Le robot signale que la règle décrite
n'a pas encore été relue ensemble — y répondre, en relecture ou en réunion,
c'est exactement l'usage prévu de ce site. Une fois validé, l'encart disparaît
et la page devient référence.

## [Le contrat de fourniture](contrat.md)

Chaque personne fournie a sa fiche de contrat : la Souscription. La page raconte
comment lire cette fiche (titulaire, adresse du compteur, tarif, paiement),
comment un contrat naît, vit et se termine — ses quatre états de vie se
déduisent toujours de faits vérifiables, jamais d'une étiquette choisie à la
main — et quels documents en sortent : les conditions particulières et
l'attestation de fourniture.

## [Les prix](prix.md)

Les prix ne vivent pas dans les contrats mais dans des grilles : des barèmes
datés qui changent toujours un 1er du mois et ne réécrivent jamais le passé.
La page montre comment lire une grille, comment changer de tarif (« dupliquer
puis ajuster »), et comment une facture retrouve toujours les prix de l'époque
du mois qu'elle facture — y compris pour le tarif solidaire et les tarifs
négociés des professionnel·les.

## [Piloter la campagne du mois](facturer.md)

Chaque mois écoulé a son tableau de bord : la Campagne de facturation, la
check-list partagée du·de la facturiste. Quatre temps s'y déroulent — Tirer,
Vérifier, Facturer, Solder : la machine rapatrie les données et calcule,
l'humain vérifie, décide et engage. La page explique les étapes, les portes de
vérification, les compteurs d'avancement et le journal du mois.

## [La facture d'énergie](facture.md)

Ici on ouvre le document lui-même : d'où viennent les chiffres d'une facture.
Tout part d'un brouillon mensuel — la Période — rempli avec les mesures du
compteur, relu par le·la facturiste, puis transformé en lignes de facture avec
son justificatif de relevés. La règle de la maison : tout reste corrigeable
jusqu'à l'émission, puis plus rien ne bouge.

## [Régulariser](regulariser.md)

Beaucoup de contrats paient une mensualité fixe pendant que le compteur tourne
à son rythme. Régulariser, c'est comparer ce qui a été facturé avec ce qui a
été réellement consommé, puis solder la différence — complément ou
remboursement — aux prix de l'époque de chaque mois. La page couvre aussi la
sortie d'un·e usager·ère : la régularisation de clôture qui ferme le livre.

## [Encaisser](encaisser.md)

Une fois les factures parties, il reste à recevoir l'argent. Chaque contrat
porte son mode de paiement (prélèvement, monnaie locale, espèces, virement,
chèque) ; une vue unique montre ce qui reste à encaisser, une étape de campagne
prépare les prélèvements, et le chèque énergie — l'aide de l'État — a son
registre complet, du courrier reçu au paiement des factures.

## [Le raccordement](raccordement.md)

Quand quelqu'un·e demande à être fourni·e, sa demande entre dans un tableau de
suivi, colonne par colonne, de l'accueil à la mise en service. L'équipe vérifie
le dossier et accepte ; à partir de là le contrat existe, et les cartes
avancent toutes seules au rythme des confirmations du gestionnaire du réseau.
Le rôle humain : surveiller, et débloquer quand une carte s'allume en rouge.

## [Le portail usager·ère](portail.md)

L'espace en ligne de chaque souscripteur·rice : ses contrats, son historique de
consommation, les relevés de son compteur et ses factures — avec de quoi
refaire le calcul soi-même. La page détaille ce qui s'y voit et la règle
d'étanchéité : chacun·e ne voit que ses contrats, et uniquement des documents
émis — jamais un brouillon en préparation côté équipe.

## [Les mails](mails.md)

À chaque moment important, un mail part tout seul : accusé de prise en compte,
pack de bienvenue, facture, remboursement. L'équipe garde la main sur les mots
qui changent — la lettre du mois, les textes d'accompagnement — pendant que le
code garde les chiffres : montants et instructions de paiement ne peuvent plus
être cassés par une faute de frappe.

## [Le consentement (données de consommation)](consentement.md)

Pour facturer, le relevé du compteur suffit : aucune autorisation à demander.
Pour collecter plus fin — la consommation jour par jour, la courbe détaillée —
il faut la permission explicite de la personne. La page explique comment cette
permission se donne, se retire, et comment chaque geste laisse une trace datée
dans un journal où rien ne s'efface : c'est lui, la preuve.

---

!!! info "Qui voit quoi"
    Tout le monde n'a pas les mêmes menus à l'écran, et c'est voulu.

    - Le·la **facturiste** voit tout le quotidien : les Souscriptions, les
      Périodes, la Campagne de facturation (menu « Cycle de facturation »),
      les Régularisations, les Règlements en attente, les Chèques énergie et
      le tableau des raccordements.
    - Le rôle **gestionnaire** (« Souscriptions / Gestionnaire » dans Odoo) voit en plus les menus de réglage :
      **Grilles de Prix**, **Textes des mails et documents** et les **Étapes de
      raccordement** (la configuration du tableau d'accueil).
    - Le menu **Paramètres** (le réglage du journal d'encaissement de la
      monnaie locale) demande, lui, les droits de configuration comptable.
    - L'**usager·ère**, enfin, ne voit que son espace en ligne : ses contrats
      et ses factures émises, rien du travail en cours ([portail.md](portail.md)).

    Moralité : si un menu manque à l'écran, ce n'est pas une panne — c'est une
    question de rôle.
