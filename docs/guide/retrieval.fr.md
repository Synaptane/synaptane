[English](retrieval.md) | Français

# Cibler une recherche et vérifier une citation PDF

## Rechercher dans un dossier ou depuis une date

Pour retrouver la procédure de sauvegarde mise à jour dans le dossier `guide`, un assistant
peut appeler l’outil MCP `search` avec ces paramètres.

```json
{"query":"sauvegarde","spaces":["acme/infra"],"path":"guide","since":"2026-10-01","limit":10}
```

La requête REST équivalente est
`GET /api/v1/search?q=sauvegarde&spaces=acme/infra&path=guide&since=2026-10-01&limit=10`.

`path` désigne un fichier ou un dossier relatif à `content/`. `since` retient les fichiers
touchés depuis la date indiquée dans l’historique Git. Dans chaque espace accessible, les
deux filtres s’appliquent avant la sélection des meilleurs résultats, par mots comme par
sens. Les notes de l’inbox en attente de rangement restent signalées séparément, à
l’échelle des espaces choisis.

Dans MCP, reprendre avec `offset` égal à `next_offset` si ce champ est présent. `total`
apparaît à la fin d’une liste complète. REST n’a pas d’`offset` : une liste aussi longue que
`limit` peut avoir une suite, demander alors une `limit` plus grande (100 au plus).

Quand une page correspondante peut manquer même dans les résultats suivants, la réponse dit
pourquoi dans `incomplete` (MCP) ou l’en-tête `X-Search-Incomplete` (REST). Une simple page
suivante n’y est jamais signalée. Avec `pdf` seul, `total` compte quand même tous les
résultats trouvés. Vérifier la cause avant de conclure à l’absence d’une information.

| Indication | Action utile |
|---|---|
| `history` | L’historique dépasse 2 000 commits dans le périmètre, ou un espace attend sa première synchronisation. Cibler un dossier ou réessayer après synchronisation. |
| `results` | Trop de correspondances : la pagination ne les atteint pas toutes. Préciser la requête, ou cibler un dossier ou une date. Un espace donne ses 60 meilleures pages par les mots, et une recherche 100 résultats. |
| `semantic` | Le fournisseur de la recherche par le sens est indisponible, ou d’autres pages sont aussi proches par le sens que les cinq proposées au plus par espace. Essayer les termes exacts avec `mode=text`. |
| `budget` | La recherche par le sens est suspendue. La recherche par mots reste disponible. |
| `pdf` | Au moins un PDF du périmètre a des pages dont le texte n’a pas pu être lu. Les pages vides ne comptent pas. Vérifier la couverture dans la visionneuse. |

## Ouvrir la page citée et reprendre une extraction

La visionneuse indique le nombre de pages qui ont livré du texte, le nombre de pages vides et
celles qui restent à lire. Une page est vide quand l’OCR l’a lue sans y trouver de texte, ou
quand elle ne contient rien : ce n’est pas un manque. Elle est illisible quand l’OCR a échoué,
ou quand c’est une image et que l’OCR n’est pas disponible. La couverture décrit l’extraction,
sans garantir l’exactitude de l’OCR. Les numéros partent de 1 dans l’ordre physique des pages
du PDF.

Chaque passage traite au plus 500 pages, dont 100 par reconnaissance optique. Si la
visionneuse affiche « 500 pages sur 501 », un contributeur peut choisir **Reprendre
l’extraction du PDF**, puis actualiser la page une fois le traitement terminé. Le worker
conserve le texte déjà obtenu et traite en priorité les pages en attente. Un autre passage
peut réessayer les pages illisibles. Les PDF de plus de 64 Mo restent consultables
par leur nom. La commande suivante demande le même traitement ciblé pour un seul PDF.

```sh
synaptane reindex --space acme/infra --resume-pdf "guide/manuel.pdf"
```

Une nouvelle version du fichier déclenche une extraction neuve. La recherche par le sens
conserve sa limite de 200 000 caractères par fichier. La recherche par mots couvre le texte extrait
jusqu’à 10 Mio par fichier. Au-delà, seul le nom du fichier reste cherchable par mots,
la visionneuse affiche un avertissement et `pdf_coverage` indique `word_search=false`.

Les résultats REST et MCP indiquent `pdf_coverage` avec les champs `read`, `total`, `ocr`,
`blank`, `unreadable` et `missing` (les 20 premières plages de pages manquantes). Le numéro
`pdf_page` correspond au meilleur extrait. Son URL ouvre la visionneuse à cette page si le
navigateur prend en charge les liens de page PDF. L’origine de chaque extrait est indiquée
par `text` pour la couche texte ou `ocr` pour les scans. Pour lire seulement la page 501,
utiliser l’outil MCP `read` avec les paramètres suivants.

```json
{"space":"acme/infra","path":"guide/manuel.pdf","pdf_page":501}
```

## PDF indexés par la version 1.18

Après la mise à niveau, le worker compte les pages de chaque PDF au prochain passage
d’indexation. En attendant, le texte déjà extrait reste lisible et cherchable. La visionneuse
indique que les pages ne sont pas encore comptées, REST renvoie `pdf_coverage: null` et MCP
`"unknown"`. Si le comptage échoue, le texte est conservé.

Les vecteurs de ces PDF sont conservés eux aussi, tant que le comptage retrouve le même texte :
rien n’est facturé une seconde fois. Leurs résultats par le sens ne citent pas de page. Ils le
feront quand le fichier changera, ou après `synaptane reindex --space acme/infra`, qui renvoie
les textes de tout l’espace au fournisseur de vectorisation.
