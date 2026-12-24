# SA/TA : revenir au partenaire et éviter une couleur adverse

Le retour au partenaire améliore l'attaque TA sur cet échantillon, mais
dégrade la défense face à Brooklyn. L'évitement seul change peu de décisions.
Les variantes restent dans `mode_cardplay.py`, hors du catalogue.

Référence : jeu v5 `896a150`, après protection des dix exposés. Les enchères
J/9 précédentes sont figées : aucune ouverture, hausse ou coinche ne change.
Les deux conseils sont mesurés seuls puis ensemble. Le retour concerne la
dernière couleur entamée par le partenaire ; une fourniture ou une défausse
ne suffit pas. À TA, l'évitement concerne une couleur annoncée par l'adversaire,
dont le valet reste adverse possible et dont notre équipe n'a pas garanti les
quatre valets. Les annonces sont des indices, jamais des localisations forcées.
L'évitement prime sur le retour. Les obligations légales et le maître SA isolé
à deux cartes sont conservés.

765 références SA/TA : 328 SA + 151 TA face à Brooklyn v5, 47 SA + 239 TA face
à Neuro v3. Chaque référence est jouée par les quatre politiques, soit 3 060
exécutions SA/TA. Il s'agit de relectures des mêmes distributions, pas de
3 060 distributions indépendantes. Les adversaires gardent leur politique.

| Adversaire / mode | Nos contrats réussis : actuel → retour | Contrats adverses mis en chute : actuel → retour | Gain moyen de points de donne du retour |
| --- | ---: | ---: | ---: |
| Brooklyn / SA | 105/166 → 104/166 | 59/162 → 60/162 | +0,91 |
| Brooklyn / TA | 52/86 → 56/86 | 21/65 → 16/65 | +1,30 |
| Neuro / SA | 15/34 → 16/34 | 3/13 → 3/13 | +0,81 |
| Neuro / TA | 9/24 → 15/24 | 47/215 → 47/215 | +1,22 |

L'évitement seul ne change aucun pli face à Brooklyn. Face à Neuro, il change
13 des 239 parcours TA, avec +0,02 point de donne moyen et les mêmes nombres
de contrats réussis/mis en chute. Ce faible effet ne démontre aucun gain.
La combinaison change 49 parcours TA face à Neuro : 15/24 contrats propres
réussis et 48/215 contrats adverses mis en chute ; +1,59 point de donne moyen.
Face à Brooklyn, elle donne les mêmes plis que le retour seul.

Les points de donne ci-dessus sont cartes et dix de der, sans prime de contrat.
Le différentiel des scores finaux, plus sensible aux coinches et chutes, donne
+3,11 points nets par référence TA face à Brooklyn pour le retour, avec un
intervalle approximatif à 95 % [−16,18 ; +22,40]. Face à Neuro, la combinaison
donne +17,11 [ +0,51 ; +33,71 ]. Ces intervalles regroupent les observations
par distribution ; les comparaisons multiples et les 24 seuls contrats TA
propres contre Neuro invitent à traiter cela comme une exploration.

Validation : mêmes cartes/historique/contrat, huit plis légaux, aucun repli
Neuro v3 ; chaque affirmation « quatre valets dans l'équipe » vérifiée après
jeu par l'observateur. Les 64 références à une couleur restent identiques
pour les quatre politiques. Vérifications ponctuelles du retour, de son
conflit avec l'évitement, des quatre valets et du reset à la donne suivante ;
aucun test tactique permanent ajouté.

La version finale n'infère pas quatre valets d'un capot TA : huit cartes
d'une seule couleur peuvent suffire. Aucun tel capot propre n'apparaît dans
les entrées ; 48 448 choix de carte de la version finale ont été rejoués
sur leurs faits publics, tous identiques aux traces mesurées. La sortie JSON
conserve cette validation et l'empreinte finale de l'adaptateur.

Reproduction : commande dans `benchmarks/README.md`, à partir des deux bruts
`%TEMP%/belote-ta-82000-final.json` et `%TEMP%/belote-ta-83000-neuro-final.json`.
Sortie détaillée : `%TEMP%/belote-modes-leads-final.json`, avec empreintes des
sources et entrées, plis et résultats par politique.
