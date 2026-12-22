[English](questions.md) | Français

# Demander une information à l’équipe

Si la recherche ne donne aucun résultat, ouvrez **Demander à l’équipe**. Vérifiez
d’abord les éventuels avertissements sur les PDF incomplets ou le budget. Choisissez
l’espace, reformulez votre question en 300 caractères au maximum et confirmez l’envoi.
Vous pouvez aussi utiliser l’onglet **Questions** d’un espace.

Tous les lecteurs de cet espace peuvent lire la question. Évitez les informations
confidentielles. Seul l’envoi explicite crée une demande. Elle reste dans la base de
Synaptane, à part des notes que l’agent range dans Git.

Un contributeur voit les demandes ouvertes sur l’accueil. Dans **Questions**, il peut
indiquer le chemin d’une page Markdown du même espace ou en créer une, puis associer
son chemin. L’auteur reçoit un lien sur son accueil et peut marquer la réponse comme
lue. Le compteur de l’onglet indique combien de demandes renvoient à une page encore
présente dans la version locale du wiki.

- **Mauvaise page associée** : tout contributeur peut choisir **Corriger le lien**. L’auteur
  en est de nouveau informé.
- **Page supprimée depuis** : la question est de nouveau ouverte et attend une autre page.
- **Aucune page n’y répondra** : un contributeur peut choisir **Décliner cette question** et
  donner un motif. Tous les lecteurs de l’espace peuvent le lire, et l’auteur le voit sur son
  accueil. Une page peut encore être associée plus tard.
- **Question posée par erreur** : son auteur ou un administrateur de l’organisation peut
  choisir **Retirer la question**. Son texte et son lien sont supprimés définitivement.

Chaque personne peut poser 10 questions par heure et avoir 10 questions ouvertes par espace.
L’accueil affiche les 5 demandes ouvertes les plus récentes. Les autres sont dans l’onglet
**Questions** de chaque espace.

Si une autre personne cherche « Qui restaure les sauvegardes ? », elle retrouve la page
liée à cette formulation, même si son titre est « Permanence ». La recherche ignore la
casse et les espaces répétés. Elle respecte les droits, le dossier et la date. L’association
directe ne s’applique pas aux expressions régulières.

## Depuis un assistant

Depuis un assistant, demandez explicitement de publier la question. L’outil MCP
`ask_team` exige le droit de contribuer et un accès en écriture.

```json
{"space":"acme/infra","question":"Qui restaure les sauvegardes ?"}
```

`pages_to_review` liste les questions avec leur `id`, après les pages à revoir : pour un
espace, les 20 premières, celles qui attendent avant celles qui sont réglées ; pour tous les
espaces, les mêmes que sur votre accueil. Les lecteurs et les connexions en lecture seule y ont
accès aussi. `ask_team` permet ensuite d’en régler une :

```json
{"space":"acme/infra","action":"answer","id":"<id>","path":"infra/permanence.md"}
{"space":"acme/infra","action":"decline","id":"<id>","reason":"Service arrêté en 2024."}
{"space":"acme/infra","action":"withdraw","id":"<id>"}
```

Pour corriger un mauvais lien, ajoutez à `answer` la page associée actuellement, dans
`replaces` : si quelqu’un d’autre l’a corrigée entre-temps, son lien est gardé.

## Depuis un script

L’[API REST](../reference/api.fr.md#questions-à-léquipe) propose les mêmes actions, avec les
mêmes limites. Marquer une réponse comme lue reste réservé au site : cela ne fait que vider
votre accueil. Comme en MCP, un lecteur pose et retire ses questions sur le site seulement.
