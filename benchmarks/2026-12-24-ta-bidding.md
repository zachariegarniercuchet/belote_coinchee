# Expérience TA : annonce des valets, puis des neuf

Le système J/9 expérimental ne démontre aucun gain sur ces échantillons.
Il reste dans le benchmark, sans ajout au catalogue ni changement des bots
publiés. Les deux politiques utilisent le même moteur et le même jeu de carte,
avec la variante maison **sans belote à TA**, code moteur `04fe702`.

| Adversaire | Distributions | Comparaisons avec échange des équipes | TA réussis actuels | TA réussis J/9 | Montant TA moyen actuel → J/9 | Différentiel net J/9 par donne |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Brooklyn v5 | 1 000 | 2 000 | 44/65 (67,7 %) | 52/86 (60,5 %) | 90,6 → 99,7 | −1,315 |
| Neuro v3 | 500 | 1 000 | 6/16 (37,5 %) | 9/24 (37,5 %) | 93,1 → 106,7 | −0,620 |

68 et 31 enchères changent respectivement. Les intervalles approximatifs à
95 %, groupés par distribution, sont [−3,01 ; +0,38] et [−3,99 ; +2,75]
points nets par donne. Le barème fait annoncer davantage de TA, plus hauts ;
les taux de réussite portent sur des contrats différents, et le petit nombre
de TA contre Neuro ne permet pas une conclusion solide sur leur calibration.
Les mesures portent sur des donnes terminées, pas des parties jusqu'à 1 000.

Le filtre « deux valets forts » conserve l'ouverture v5 admissible hors belote.
Les ouvertures sont exactement 80/90/100 pour 2/3/4 valets. Le partenaire
compte +10 par valet encore non décrit, puis +10 par neuf dès que les quatre
valets sont certains, uniquement d'après sa main et les enchères publiques.
Les crédits ne sont pas répétés ; une surenchère adverse n'en crée aucun.
Une ancienne ouverture humaine 110 TA reste opaque. L'ouverture stricte
100 ne décrit pas les neuf propres de l'ouvreur : trois passes peuvent
terminer les enchères avant qu'il ait l'occasion de les annoncer.

Avec les deux mains signalées : Sud ouvre 100, Nord répond 110 pour son 9♥,
puis Sud annonce 120 pour son 9♦ ; la séquence s'arrête sans double comptage.
Le soutien actuel ignore ce 9♥ car il compte des séquences partant du valet
dans chaque couleur, sans décoder les annonces TA en nombre public de valets.

Reproduction depuis la racine :

```powershell
.\.venv\Scripts\python.exe -B benchmarks/ta_bidding.py --seeds 1000 --seed 82000 --output "$env:TEMP\belote-ta-82000-final.json"
.\.venv\Scripts\python.exe -B benchmarks/ta_bidding.py --seeds 500 --seed 83000 --opponent neuro_v3 --output "$env:TEMP\belote-ta-83000-neuro-final.json"
```

Les bruts JSON restent dans ces fichiers temporaires : mains, enchères, plis,
paramètres, résultats et SHA-256. Le premier enregistre le HEAD précédent
`352dee4`, mais les sources mesurées correspondent déjà au moteur `04fe702` :
v5 `c136505a3a27`, modes Brooklyn `706ce0c11b33`, jeu SA/TA `3927997beb13`,
scores `cb354c2f7c9e` (préfixes SHA-256).

Après mesure, l'exception historique du capot TA certain a été préservée dans
l'adaptateur (`ebd8bc9e01e7` → `ff7cfc76096a`). Aucune des 6 000 mains propres
observées chez les candidats n'active cette exception. Les 9 704 décisions
d'enchère candidates ont ensuite été rejouées sur leur histoire publique :
toutes restent identiques. Le capot certain et sa mémoire de donne ont aussi
été vérifiés ponctuellement. Aucun test tactique permanent n'a été ajouté.
