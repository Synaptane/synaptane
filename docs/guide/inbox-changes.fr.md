[English](inbox-changes.md) | Français

# Retrouver et corriger une note de l’inbox

Conservez le lien de la note ou l’identifiant fourni par `inbox_add`, par exemple
`inbox:acme/infra/2026-12-22T09-00-00Z-note-reunion-a137.md`. Ce lien donne accès à la
note puis à son reçu dans le même espace. Chaque consultation exige le droit de lire cet
espace, même quand on a soi-même déposé la note.

## Suivre le rangement

- **Dans l’inbox**, le lien ouvre la note, ses pièces jointes et, le cas échéant, la raison
  pour laquelle l’agent l’a laissée en attente.
- **Une fois la note rangée**, le même lien ouvre son reçu. Il donne le commit, les pages et
  la destination de chaque pièce jointe. L’identifiant distingue les notes de même titre.
- **Après une annulation partielle**, le reçu indique quelles pages ont été rétablies.
  Quand toutes les destinations modifiées par ce passage sont rétablies, la note et ses
  pièces reviennent dans l’inbox. Si une pièce doit être retirée du wiki, sélectionnez
  ensemble les pages indiquées par le message de confirmation pour que cette pièce reste
  accessible.
- **Anciens passages** sans identifiant de note enregistré dans le journal : quand des notes
  ont le même titre, vérifiez le commit d’origine. Pour annuler, sélectionnez toutes les
  pages de ces notes ensemble ou laissez-les toutes de côté.

Le reçu utilise l’historique Git de l’espace et le journal des rangements. Une suppression
manuelle ou un déplacement dans un autre espace ne créent pas de reçu de rangement.

### Pièces jointes

Avant de clôturer une note, le rangement vérifie que chaque fichier est dans le wiki, y
compris après la fusion avec des changements simultanés. Si une annexe manque, la note entière
reste dans l’inbox avec le nom du fichier à ranger. Le passage suivant sait où sont allés les
autres fichiers, même si quelqu’un les a complétés ou remplacés depuis. Il réutilise aussi
chaque copie identique déjà présente sous un autre nom. Pour reprendre aussitôt une note
laissée en attente, cliquez sur **Ranger maintenant**.

L’agent peut écarter un fichier sans aucune information, comme une image de signature, ou dont
tout le contenu est déjà dans le wiki. Il doit donner un motif. Le reçu et le journal du
passage indiquent le fichier et ce motif. L’historique Git conserve le fichier, et l’annulation
du passage le ramène avec la note.

## Corriger à plusieurs

Si une autre personne a enregistré une modification depuis l’ouverture de votre formulaire,
l’écran présente le texte actuel et votre brouillon. Si les corrections portent sur des
passages ou des champs distincts, vous pouvez aussi relire une **Fusion proposée**. Par
exemple, vous corrigez la salle tandis qu’un collègue corrige l’heure. Cliquez sur
**Enregistrer la note fusionnée** pour confirmer. Synaptane vérifie à nouveau la version
de la note avant d’enregistrer.

Si les corrections se recouvrent ou si la version de départ ne figure plus parmi les
20 dernières révisions de la note, combinez les corrections dans votre brouillon avant
d’enregistrer. Si l’agent a déjà rangé la note, vous pouvez relire le reçu et déposer un
complément depuis le même écran. Seul un dépôt explicite crée ce complément.

### MCP et API REST

- Pour corriger avec MCP, utilisez `fetch(id)`, puis transmettez
  `metadata.base_sha` à `inbox_update` avec le même `id`. Après rangement, `fetch(id)`
  donne le reçu, avec `status`, `run`, `commit`, `destinations`, `attachments` et, s’il y en
  a, `discarded` dans `metadata`. Après retour dans l’inbox, le statut `returned` accompagne la note.
- En REST, faites un `GET` sur
  `/api/v1/organizations/{org}/spaces/{space}/inbox/{name}`. Envoyez le champ
  `base_sha` reçu dans le corps du `PATCH` à la même adresse.
- En cas de conflit (HTTP 409 en REST), relisez la note et comparez les corrections avant
  de renvoyer le texte combiné et la nouvelle version.
- Les clients écrits pour la 1.18 fonctionnent encore pendant toute la série 1.x. Sans
  `base_sha`, la dernière correction l’emporte, même sur une version que le client n’a pas
  lue. La réponse le signale (en-tête `X-Deprecated` en REST, ligne `Warning:` en MCP). La
  version 2.0 exigera `base_sha`.
