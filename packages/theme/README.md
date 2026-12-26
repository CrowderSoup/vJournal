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
- `page.css` and `page.ts`: the page of an open note, list or file: its bar, its
  ⋯ menu, the writing surface and the Undo after a delete. The markup is at the
  top of `page.css`.
- `icons.svg`: the icon set, one `<symbol id="i-name">` each.
- `logo.svg`.
- `frame.css`: the frame around both apps (vSuite Frame Design). A sidebar
  pinned beside the page from 900px; below that, the floating `.bottombar`
  with the same sidebar as a sheet from the bottom (Browse). Every class is
  `frame-`, so adding it changes nothing until an app uses the markup at the
  top of the file.

`tokens.css` is light by default and dark when the device asks, unless the
page says `<html data-theme="light">`; `data-theme="dark"` is always dark. An
app offers Auto / Light / Dark by setting no attribute, or one of the two.
vTodo uses the same tokens, so its own colours (marigold) live here too.

`npm -w @vjournal/theme test` checks what CSS can't: the two dark blocks
match, and `frame.css` only uses `frame-` classes and defined variables.

`theme.css` is all the stylesheets together. Each app adds only its own layout
on top. When both apps show the same thing, give them the same markup and put
its styles here, so they can't drift apart.

- The native app imports the files (`native/ui/src/routes/+layout.svelte`,
  `Icons.svelte`); Vite bundles them.
- The web app has no build step when it runs, so `server/assets/web/build.mjs`
  writes them into `server/static/web/` and `server/templates/web/_icons.html`.
  Those copies are committed. After a change here, run
  `npm -w vjournal-web-assets run build` and commit the result; CI fails if they
  are out of date. Never edit the copies.
