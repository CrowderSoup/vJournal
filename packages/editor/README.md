# @vjournal/editor

The note editor's CodeMirror 6 extensions: the Markdown dialect (frontmatter,
`[[wikilinks]]`, `#tags`), the live preview that draws Markdown as it reads, and
the list and formatting keys.

Both apps build it from this source, so the editor cannot differ between them:

- the web app bundles it into `server/static/web/editor.js`
  (`server/assets/web`);
- the native app imports it in `native/ui/src/lib/Editor.svelte`.

The hosts own the view and saving. The CSS for the `cm-*` classes is
`@vjournal/theme` (`../theme/editor.css`).
`livePreview({ remoteImages: true })` fetches and shows http(s) images; without
it an image is a label, because the native app loads nothing from the network.

`hostedEditor(host)` (`src/host.ts`) is what the editor asks of the app:

- `imageUrl(target)`: a URL for an image in the vault, for `![[photo.png]]` and
  `![](photo.png)`. The web app asks the server (`/n/<id>/link`); the native
  app resolves the name itself (`native/ui/src/lib/links.ts`, held to the
  server's resolver by fixtures) and loads the bytes over `vjfile:`.
- `openLink(link)`: a click on a wikilink, a link, or a tag. It opens unless
  the cursor is in that link, so a link can still be edited.

```sh
npm ci                                 # once, at the repository root
npm -w @vjournal/editor test
npm -w @vjournal/editor run check
npm -w vjournal-web-assets run build   # after a change: rebuild the web bundle
```

The web bundle is committed. CI rebuilds it and fails if the committed file
is out of date.
