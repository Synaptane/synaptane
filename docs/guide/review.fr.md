[English](review.md)

# Vérifier une version et traiter les signalements

Une procédure indique que la sauvegarde démarre à 2 h. Vous la vérifiez lundi matin. Un collègue
remplace ensuite « 2 h » par « 14 h ». La page conserve sa date de vérification et affiche
**Modifiée depuis la vérification**, même le lundi. Elle perd son bonus de classement. Le lien
**Différences depuis la vérification** permet de comparer les textes.

## Relire avant de valider

1. Ouvrez la page et comparez les versions si une différence est signalée. Si Synaptane ne
   retrouve pas le texte de référence, relisez la page entière.
2. Corrigez la procédure si nécessaire. Pour chaque erreur signalée, vérifiez la correction,
   puis choisissez **Clôturer ce signalement**. **Écarter tous les signalements** demande une
   confirmation et convient lorsque chaque motif a été examiné.
3. Dans le menu ⋮, choisissez **Marquer comme vérifiée**. Si la page a changé pendant votre
   lecture, la validation échoue et les différences s’affichent. Relisez la version actuelle
   avant de la valider. Le bouton **Enregistrer** permet de changer le propriétaire ou la
   périodicité sans vérifier le texte.

La vérification et la clôture des signalements sont deux opérations indépendantes. Par exemple,
une correction de l’horaire laisse ouvert le signalement concernant le numéro d’astreinte.
Dans **Santé**, le délai médian de résolution couvre les signalements clôturés de l’espace,
depuis leur création, en heures. Le calcul exclut les retraits des auteurs et les motifs ouverts.

## Qui doit intervenir

L’accueil et `pages_to_review(mine=true)` donnent la priorité aux pages signalées, même avant
l’échéance. Viennent aussi, comme dans l’onglet **Santé**, les pages échues, modifiées ou dont
la version relue est inconnue. Une page à ne jamais revoir (`review_every: never`, sur la page
ou pour l’espace) n’y figure que si un signalement est ouvert. La page elle-même affiche
toujours **Modifiée depuis la vérification**.

L’e-mail hebdomadaire ne contient que les pages dont l’échéance est passée ou qui ont un
signalement ouvert. Une page seulement modifiée, par exemple par un lien ajouté pendant le
rangement de la nuit, ne déclenche aucun e-mail.

Un compte actif désigné par `owner` doit pouvoir lire l’espace.
Pour les signalements sans propriétaire actif autorisé, le relais est assuré par les membres
actifs des groupes explicitement contributeurs de l’espace ou, à défaut, par les administrateurs
de l’organisation. Le récapitulatif respecte les préférences d’e-mail et ne contient pas les
motifs. Un même destinataire reçoit une seule entrée par page.

## Adapter un client REST ou MCP

- REST renvoie `sha` dans `GET …/files/{path}`. Envoyez cette valeur dans le corps de
  `POST …/verify/{path}` avec `{"base_sha":"<sha lu>"}`. En cas d’écart, une erreur 409
  invite à relire le fichier.
- MCP fournit le `sha` dans `read` et dans les cartes de `pages_to_review`. Après confirmation
  de la personne, passez-le comme `base_sha` à `verify_page`. Évitez toute nouvelle tentative
  automatique après un conflit. Ces deux outils donnent aussi l’identifiant de chaque
  signalement ouvert : `verify_page` avec ce `report_id` (ou `all`) le clôture, après
  confirmation de la personne, sans vérifier la page.
- **Les clients écrits pour la 1.18** fonctionnent encore pendant toute la série 1.x. Sans
  `base_sha`, Synaptane vérifie la version actuelle et clôt les signalements ouverts de la
  page, comme avant. La réponse le signale par l’en-tête `X-Deprecated` en REST et par une
  ligne `Warning:` en MCP. La version 2.0 exigera `base_sha`. Une simple mise à jour de suivi
  avec `{"verify":false,"owner":"ada"}` n’en a jamais besoin.
- Le champ REST `freshness.state` et le champ MCP `verification_state` de `search` et `fetch`
  distinguent `verified`, `stale`, `never`, `modified` et `unknown`. Seul `verified` donne
  le bonus. `stale` reste vrai si l’échéance est passée, même pour un texte modifié.
- `GET …/reports/{path}` fournit l’`id` de chaque motif. Un contributeur peut choisir
  `DELETE …/reports/{path}?report_id=<id>` ou `?all=true`. Sans paramètre, la personne
  retire son propre signalement.

## Comment Git conserve la référence

Le champ `verified_sha256` est l’empreinte SHA-256 du texte UTF-8 dont les fins de ligne
CRLF sont ramenées à LF. Les cinq champs de suivi `owner`, `verified`, `review_every`,
`reconfirmed` et `verified_sha256` sont exclus, ainsi que l’en-tête devenu vide.
L’indentation, le titre et les autres métadonnées comptent. Cette empreinte sert à comparer
le contenu. Toute personne pouvant écrire directement dans le dépôt peut modifier les champs.

Si une ancienne page a uniquement une date, Synaptane inspecte jusqu’à 50 changements Git.
Il cherche le passage à cette date sans modification du texte. Un import sans historique
probant ou une comparaison impossible affiche **Version vérifiée inconnue** et supprime le
bonus. Cette lecture ne produit aucun commit. Son résultat est gardé dans le dossier de
données tant que la page et l’historique ne changent pas. La prochaine vérification inscrit
l’empreinte.
La comparaison Web est également bornée à 50 changements et aux textes de 2 Mio au maximum.
