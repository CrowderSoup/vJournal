# @vjournal/list

A list on screen, the same in the web app and the native app, and the list
format it edits. Both apps mount it, so a list can't look or act differently
between them:

- the web app bundles it into `server/static/web/list.js`
  (`server/assets/web/src/list.js`);
- the native app mounts it in `native/ui/src/lib/ListView.svelte`.

## What's here

- `src/format.ts`: a port of the server's `apps/files/listfmt.py` (parse,
  serialize, `applyOp`), with the server's error messages. The server is the
  source of truth: change `listfmt.py` first. The tests run against fixtures
  the server computes (`server/scripts/list_fixtures.py`): the grammar's in
  `native/crates/vj-model/tests/`, the edits' in `fixtures/`.
- `src/view.ts`: `mountList(element, doc, host, options)`. Only the box ticks
  an item. Tapping the text changes it in place. Pressing and holding drags it,
  within its section or into another. ⋯ opens a sheet with the item's note,
  Move up/down, its section and Remove. "Add a section" is under the items;
  tapping a section's name renames it, and its ⋯ renames, moves or removes it.
  A section stays when it's empty. The add box (pasting a list adds one
  item per line), + on a section and Clear checked are here too.
- `src/notes.ts`: naming and making an item's note, and its snippet, as
  `apps/files/item_notes.py` does, for an app that makes them itself.

## The host

The view changes its own copy of the list straight away, then hands the change
to the host. The host only says how it's kept:

- `apply(ops, next)`: `ops` as the server's `apply_op` takes them, and `next`,
  the whole list after them. The web posts the ops; native saves
  `serialize(next)`. Throw or reject with a message and the view puts the list
  back.
- `noteInfo(item)`: what shows under an item with a note.
- `openNote(item, link)`: open the item's note, or make one. Native calls
  `link(name)` so the view records the link; the server records its own.

`view.update(doc)` passes in the host's newer list (someone else's edit, the
file read again). It's held while the person is editing, dragging or has the
sheet open, then drawn.

Items the native app adds have no `^id` until the server gives them one. With
`localIds: true` the view gives them a temporary one so they can be changed
like any other. The web app (`localIds: false`) waits for the server's.

The styles are in `@vjournal/theme` (`components.css`, under `.list-view`,
`.add-form` and `dialog.sheet`).
