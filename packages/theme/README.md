# @vjournal/theme

What every vJournal app looks like, in one place:

- `tokens.css`: the colours (light and dark), the type stacks and the measures,
  as custom properties on `:root`.
- `fonts.css` and `fonts/`: Plus Jakarta Sans and Literata.
- `editor.css`: the look of the note editor, for the classes `@vjournal/editor`
  draws with.
- `components.css`: what both apps draw with the same markup: cards of rows
  (`.card`, `.row-link`), `.section` labels, `.empty`, chips, and the search
  filters (`.filters`, `.chip.pick`).
- `icons.svg`: the icon set, one `<symbol id="i-name">` each.
- `logo.svg`.

`theme.css` is the four stylesheets together. Each app adds only its own layout
on top. When both apps show the same thing, give them the same markup and put
its styles here, so they can't drift apart.

- The native app imports the files (`native/ui/src/routes/+layout.svelte`,
  `Icons.svelte`); Vite bundles them.
- The web app has no build step when it runs, so `server/assets/web/build.mjs`
  writes them into `server/static/web/` and `server/templates/web/_icons.html`.
  Those copies are committed. After a change here, run
  `npm -w vjournal-web-assets run build` and commit the result; CI fails if they
  are out of date. Never edit the copies.
