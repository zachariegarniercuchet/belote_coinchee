# Portraits des bots

20 portraits cartoon pour un jeu de cartes, lisibles en miniature et sans
personnages repris de Chess.com.

- de Belote : Charles, Aliénor, Octave, Apolline ; hauts-de-forme et parures
  (12 illustrations historiques avec West et Bohème, générées avec l'outil
  intégré `image_gen` ; prompts dans [prompts.json](prompts.json)).
- West (archivé) : Buck, Daisy, Hank, Bonnie ; chapeaux de cowboy et foulards.
- Bohème (archivé) : Basile, Alma, Marceau, Suzon ; bonnets et lunettes.
- Brooklyn : Miles, Nora, Eli, Maya ; portraits modernes sur fond ocre chaud,
  générés avec le style **Adventurer** de DiceBear (API 9.x, 256 px).
  Crédit : Adventurer par Lisa Wischofsky, licence CC BY 4.0
  (https://www.dicebear.com/styles/adventurer/).
- Neuro : Ada, Alan, Grace, Kurt ; têtes de robots colorées sur fond bleu-vert,
  générées avec le style **Bottts** de DiceBear (API 9.x, 256 px).
  Crédit : Bottts par Pablo Stanley, libre pour un usage personnel et commercial
  (https://www.dicebear.com/styles/bottts/).

Les versions d'une famille partagent ses quatre portraits. Les fichiers PNG
sont les sorties originales ; les prompts, styles, graines et URL de génération
sont conservés dans [prompts.json](prompts.json). Charles a servi de référence
de style aux onze autres portraits historiques.

West et Bohème ne figurent plus dans le catalogue actif (`ARCHIVED_BOTS`) :
leurs portraits restent archivés dans ce dossier mais ne sont plus servis par
Flask tant qu'ils ne sont pas réactivés.

Flask sert uniquement les images référencées dans le catalogue actif, via
`/assets/bots/<fichier>`, avec un cache de 24 h. Les README/prompts ne sont pas
servis par cette route. GitHub Pages dispose directement des mêmes fichiers.
L'interface charge les portraits à la demande et arrondit légèrement les coins
(4 px), sans les recadrer en cercle.
