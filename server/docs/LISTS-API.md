# Lists API

For agents: sub-accounts made on **Agents and API** (`/agents/`), each with its
own token. vHub's kitchen screen is one; a script or a Claude session can be
another. An agent reads and edits the lists its person can, but it's never an
owner, so it can't share, move, delete or restore anything. Its edits are
revisions in its own name.

Every call sends `Authorization: Bearer vjt_…`. Answers are JSON with
`Cache-Control: private, no-store`. Errors are
`{"error": {"code": "...", "message": "..."}}`:

| Status | code | When |
|---|---|---|
| 400 | `invalid_request` | bad JSON, `ops` not a list of objects, an unknown or malformed op |
| 401 | `unauthorized` | missing, unknown or revoked token; the agent or its person is deactivated |
| 403 | `forbidden` | the list is shared read-only |
| 404 | `not_found` | no such list, or one you can't open (the same answer for both) |
| 404 | `item_not_found` | an op names an item id the list doesn't have |
| 409 | `conflict` | `base_revision` is behind; `error.revision` is the current one |
| 413 | `too_large` | body over 256 KB |

## `GET /api/v1/lists`

The lists you can open: your person's own, then those shared with them.

```json
{"lists": [{"id": "21e3…", "path": "Grocery List.list", "kind": "list", "role": "edit", "owner": "crowdersoup", "revision": 41},
           {"id": "85e5…", "path": "Shared/AveryQuinn/Costco.list", "kind": "list", "role": "edit", "owner": "AveryQuinn", "revision": 12}]}
```

`role` is `edit` or `read` (an agent never gets `owner`).

## `GET /api/v1/lists/{id}`

```json
{"id": "85e5…", "path": "Shared/AveryQuinn/Costco.list", "title": "Costco", "revision": 12, "can_edit": true,
 "items": [{"id": "k3m9qa", "text": "Paper towels", "checked": false, "section": null, "note": null}]}
```

## `POST /api/v1/lists/{id}/ops`

```json
{"ops": [{"op": "uncheck", "id": "k3m9qa"}, {"op": "add", "text": "Coffee beans"}], "base_revision": 12}
```

All the ops apply or none do. `base_revision` is optional: send it to be told
(409) if someone else edited the list since you read it. The ops are
`listfmt.apply_op`'s, the same the web list view sends: `add` (`text`,
`section`?), `check`, `uncheck`, `rename` (`id`, `text`), `move`, `remove`,
`clear_checked`, `set_title`, `set_note`, `add_section` (`section`),
`rename_section` (`section`, `name`), `move_section` (`section`, `position`
among the sections) and `remove_section` (`section`; its items stay, in no
section). At most 200 at once. A section stays when its last item goes, and
`sections` in the answer names them all, in order.

The answer is the list as `GET` returns it, plus `changed` (false when the
edits changed nothing, e.g. checking a checked item: no revision is made) and
`results` (one per op; `add` gives the new item's `id`).

Open pages and phones see the change at once, as with any edit.
