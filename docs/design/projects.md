# Projects for notes (vTodo #609): what Collections already does, and what's left

Status: **signed off 2026-12-07**. Decisions are in §8. No feature code in this PR.
Date: 2026-12-07.

## TL;DR

Most of #609 has already shipped as **Collections**. PR #113 (merged 2026-12-03, commit
`2c559df`) implemented #609 from the mockups in the task's comment #827, and #114 fixed native
tag parity the same day. The task is still in `todo` only because the original "Projects" write-up
and its "Done when" were never updated to match the Collections decision.

My recommendation is **don't build a second "Project" object.** A one-per-note container stored
as `project:` in frontmatter would duplicate Collections. It would reintroduce folders in all but
name, which goes against the reasoning behind #362, and it would make two ways to group the same
note. Instead, rescope #609 to "Collections, finished" and close the remaining gaps:

1. An **Inbox** ("Not in a collection") view, plus a bulk **Add to collection** action. (M)
2. **Home page extras:** "+ New note" in each section, a Recent strip, and an optional template for
   each collection. (S–M)
3. A **Drop prefix** bulk rename, with a preview, so vFitness notes can actually lose their
   `vFitness - ` titles. Names stay unique per person. (S)
4. A **vTodo project link** on a collection, as a link chip. A live open-tasks card becomes its
   own task, because it needs cross-app auth that doesn't exist yet. (S, then L later)

Group sharing stays in #479.

---

## 1. What exists today

### Collections (PR #113, merged 2026-12-03)

The design lives in comment #827 on #609 (mockups 1–5). Aaron decided three things there: the
name is "Collections", collections are made explicitly (tags don't get pages automatically), and
adding a tag that would share a note brings up a warning first.

**Model:** `server/apps/files/models.py` `Collection` (migration `0018_collections`):

| field | notes |
|---|---|
| `owner` | per person; unique `(owner, tag_key)` |
| `tag`, `tag_key` | the tag being promoted, e.g. `vfitness` |
| `name` | display name, e.g. "vFitness" |
| `colour` | teal / copper / plum / moss / slate |
| `description` | up to 1000 chars |
| `overview_note` | pinned note at the top of the home page |
| `hide_prefix` | e.g. `vFitness - `, stripped from titles in the collection's views only |
| `is_archived` | leaves the sidebar |

**Membership comes from tags**, not from a stored row (`server/apps/files/collections.py`). A file
belongs to a collection when the collection's owner owns it and it has `#tag` or any `#tag/...`
tag. An attachment also belongs when a live note in the collection embeds it. Lists can now carry
stored tags (`Tag.stored`) the same way attachments do, so the list grammar didn't change. One
file can be in several collections.

**Home page** (web `server/templates/web/collection.html`, native `CollectionView.svelte`):

- An overview card showing the excerpt of the pinned note.
- Sections built from the first level of nested tags (`#vfitness/spec` becomes "Spec"), largest
  first, with "Show all N" expanders. Notes without a sub-tag go under "unsectioned".
- A Files and Lists rail, with list progress (done/total) and the note an attachment is embedded
  in.
- "Also in" overlap chips, with *In both* / *X only* filtering.
- Breadcrumbs on notes, lists and files (`● vFitness › Spec`).
- The `/tags/` page has a "Make a collection" button. In the web app (only there, not native), it
  suggests a `hide_prefix` when two or more notes share a `<name> - ` style prefix.
- The sidebar has a Collections section with colour dots and item counts.

**Sharing:** a `Share` can point at a collection, and recipients get every file in it, including
embedded attachments. When someone adds a tag that would pull a file into a shared collection,
they get a "This will share…" confirmation in the web and native apps. Sharing goes to a single
person; groups wait on #479.

**Sync and native:** `/api/collections[/<id>[/shares[/<username>]]]` is documented in
`server/docs/API-CONTRACT.md`. `vj-model`, `vj-api`, `vj-sync`, `vj-ipc` and `vj-daemon` all
carry collections. Collections are server metadata. They aren't directories in the local vault.

**MCP:** `list_collections`, `get_collection`, `create_collection`, `update_collection`,
`delete_collection`, `share_collection` and `unshare_collection`. These tools take a `collection`
argument:

- `create_note(collection=, section=)` adds `#tag` or `#tag/section` to the frontmatter.
- `create_list(collection=)`.
- `search(collection=)`.

`tag_file` now works on lists as well.

**Left out of #113 on purpose:** the linked vTodo project and its tasks card ("deferred until vTodo
API/auth integration exists"), and group sharing (#479).

### Why there are "no folders for your own things" (#362)

The reasoning comes from Aaron's daily note for 2026-11-10 (section "vjournal") and tasks
#359–#363:

> Radical thought: folders should only be used for shares. Otherwise, no one browses their notes
> by folder. I search or list them by tag or links or whatever but never by folder.

That led to the decisions that came after it:

- Obsidian is no longer a constraint (#359).
- Names are unique per owner, so a note is found by name and `[[links]]` resolve without paths
  (#360).
- Notes, Lists and Shared became *views* derived from the file, not places (#361).
- Storage was flattened and folder paths became nested tags (#362, `flatten_folders`).
- Item notes point to their list through frontmatter instead of a folder (#363).

The native vault is `Notes/`, `Lists/` and `Shared/<owner>/…`. `Notes/` and `Lists/` refuse
subfolders (`syncapi.py`: "Notes/ has no folders; folders are for sharing").

**#609 doesn't argue against that reasoning.** Avery doesn't need folders for browsing. They need
*a home page* for a body of work, and Collections already provides one while keeping storage flat.

## 2. Gap analysis: #609's proposal compared with Collections

| #609 item | Today | Gap |
|---|---|---|
| (1) First-class container: name, colour, description, archive | ✅ `Collection` | Not "at most one per note". Aaron chose overlapping collections in #827 (see Q4). |
| (1) Inbox / Unfiled view | ❌ | **Gap.** No view lists what isn't in any collection, and there's no bulk "file these". |
| (2) Sections from nested tags | ✅ | Only the first level. `#vfitness/spec/api` shows under "Spec". That's fine. |
| (3) Home page: overview, sections, lists, files | ✅ | — |
| (3) Recent changes | ◐ | Notes are sorted by `updated_at` inside sections, but there's no "Recently changed" strip. |
| (3) Backlinks across the project | ❌ | Small gap. Recommend skipping it for now (see §4.2). |
| (4) Link to a vTodo project and its open tasks | ❌ | **Gap.** Deferred in #113. There's no cross-app API. (The task cites `note_for_item`, but that function is about vJournal *list item* notes and has nothing to do with vTodo.) |
| (5) Names unique per project | ❌, display only | `hide_prefix` hides the prefix but doesn't rename anything. "Renamed without their prefixes" (Done when) isn't possible as a single step. **Recommend a bulk rename, not per-project uniqueness** (Q3). |
| (6) Per-project templates | ❌ | **Small gap.** Templates are notes tagged `#template` (`daily.templates`). A collection can't choose one yet. |
| (7) Share a whole project | ✅ per person | Groups → #479. |
| Storage: `project:` frontmatter, rows for attachments and lists | ✅ through tags | Nothing new is needed: notes keep tags in their text, attachments and lists use stored `Tag` rows. |
| MCP `list_projects` and `project` args | ✅ `list_collections` and `collection` args | `move_note(project=)` has no equivalent. "Moving" a note into a collection means retagging it, and notes can't be retagged through a tool except by rewriting their text. **Gap:** `add_to_collection`. |
| Native vault: directory or frontmatter? | Frontmatter/tags, no directories | — |

## 3. Recommendations on the open questions

**Q1. Does this reverse #362?** No, as long as Collections stays the answer. #362's point was that
nobody browses by folder and structure belongs in tags and views. A Collection is a view over
tags. It adds no path, no directory in the vault and no second namespace. A real `Project`
container (one per note, `project:` frontmatter, unique names per project) *would* bring back
folders in all but name. A note's identity would depend on its container again, which would
break the #360 rule that `[[Name]]` is enough.

**Q2. Flat projects plus tag sections, or nested folders?** Keep the flat collections with tag
sections that have shipped. Don't add nested folders, for the reasons in Q1. If someone needs a
second level later, show `#tag/a/b` as sub-groups inside section "A". That change is display-only.

**Q3. Names unique per project?** No. Keep names unique per person (#360).

- Per-project uniqueness would make `[[Spec]]` ambiguous.
- It would collide in the flat native `Notes/` directory.
- It would bring back the paths #362 removed.

The real need is "don't make me read `vFitness - ` everywhere". `hide_prefix` already handles
that inside the collection. **Drop prefix** (§4.3) handles it everywhere else by actually renaming
the notes, with a preview of any collisions. Collisions get the usual ` 2` treatment, and
renaming has to rewrite `[[links]]` itself, because `editing.move_note` only re-resolves the
link index and doesn't change link text (corrected 2026-12-07; see §4.3).

**Q4. One project per note, or several?** Several. Aaron already decided this in #827 ("like
overlapping circles in a Venn diagram"), and the overlap UI depends on it. vTodo's one-per-task
rule fits tasks, which have one owner and one status. A note can honestly belong to "vFitness"
and "CPU" at the same time.

**Q5. Same object as a vTodo project, or two objects that link?** Two objects, with an optional
link.

- vTodo projects live inside a workspace and are scoped to its members. vJournal collections
  belong to one person and are shared one person at a time.
- The membership rules differ: a vTodo task's project is a foreign key, while a vJournal
  collection's members come from tags.
- No account-level object store exists for both apps to share. #466 (billing) is account-level,
  but nothing else is.
- Making them one object would tie both apps' release cycles to one migration.

A link (`vtodo_project_url`) costs almost nothing and covers "go from the notes to the tasks". A
live tasks card is a separate, bigger job (§4.4).

**Q6. Where do daily notes go?** Nowhere automatically. A daily note becomes part of a collection
only if someone tags it, which is already true today. The Inbox **leaves out** daily notes (named
`YYYY-MM-DD` or `type: daily`), `Dreams YYYY-MM-DD`, templates (`#template`), agent memories
(`#agent-memory`) and item notes (frontmatter `list:`). Otherwise the Inbox would be mostly
diary entries and would be useless as a to-file queue. (Confirmed in §8.)

## 4. Design for the remaining gaps

### 4.1 Inbox ("Not in a collection") and Add to collection

**Meaning:** the viewer's own live notes, lists and attachments that belong to none of their own
collections, minus the exclusions in Q6. An attachment embedded in a note that is in a collection
counts as filed. If the viewer has no collections, the Inbox stays hidden, because otherwise it
would list every note they have.

**Server:**

- Add `collections.unfiled(user) -> list[File]` to `collections.py`. It reuses
  `_file_ids_for_collection` for each owned collection, then takes the set difference against the
  owner's live files and drops the exclusions.
- At current vault sizes (a few thousand files), that's a few queries. If it gets slow, it can be
  rewritten as a single `NOT EXISTS` over `Tag` with an OR of `key = k OR key LIKE 'k/%'`.
- Add `collections.add_to_collection(user, file, collection, section=None)`:
  - Notes: `tags.retag(text, add=[tag or tag/section])` as one new revision, using the same path
    as `create_note(collection=)`.
  - Lists and attachments: a stored tag through `apps.files.tags`.
- `add_to_collection` goes through `newly_shared_collections`, so the share warning applies to it.
- Add the matching `remove_from_collection`, which strips `#tag` and every `#tag/*` tag (notes:
  `retag(remove=...)`).

**Web:**

- A sidebar entry, "Not in a collection (N)", above the Collections list.
- An inbox page that reuses the note-row partial. Each row gets a checkbox, and a bulk "Add to
  collection ▾" bar opens a collection picker with an optional section input.
- The same picker appears on the note, list and file pages, next to the breadcrumb.
- Without JS, the page falls back to a form POST, as the existing share-confirm flow does.

**Native:**

- `unfiled` is computed locally from the index. `vj-index` already has tags and embed links after
  #114, so this is a port of the same function.
- The UI is a new view in `+page.svelte` with the same picker.
- `add_to_collection` for a note becomes a local text edit, and sync carries it. Stored tags go
  through the existing `PATCH /api/files/<id>/tags`.
- The wire format doesn't change.

**MCP:**

- `search(collection="none")`, or a dedicated `list_unfiled()`. The dedicated tool is easier for
  agents to discover. **Recommend `list_unfiled`.**
- `add_to_collection(file, collection, section=None)`.
- `remove_from_collection(file, collection)`.
- Update the server instructions: "to file a note in a collection, use add_to_collection".

### 4.2 Home page extras

- **"+ New note" in each section.** The link is `new?tag=<tag>/<section>`, in the web app
  (`collection.html`) and in `CollectionView.svelte`. Today only the header button exists, and it
  prefills just the top tag.
- **Recent strip.** The five most recently changed items across notes, lists and files, shown
  under the overview card. The data is already in `CollectionContents`, so this is template-only.
- **Template per collection.** Add `Collection.template_note` (FK to a note tagged `#template`,
  nullable, `SET_NULL`).
  - "New note" in a collection, and `create_note(collection=...)` without an explicit `template`,
    start from that template.
  - Edit it in the collection form, through `update_collection(template=)` on MCP, and in the
    `/api/collections` PATCH.
  - This needs a sync contract change and a native model and UI field.
- **Backlinks across the collection: skip.** Each note's side panel (#477) already shows its
  backlinks. A collection-wide "Linked from outside" list is noisy and costly to compute, so it
  should wait until someone asks for it.

### 4.3 Drop prefix (the vFitness rename)

- Add a "Drop '<hide_prefix>' from names…" action in the collection's settings (owner only).
- It shows a preview table (`old name → new name`) and flags names that are already taken, which
  would become `X 2`.
- Applying it renames each note **and rewrites every `[[old name]]` link and embed to it**, in
  the owner's notes and list items, in the same transaction. A plain rename
  (`editing.move_note`) doesn't rewrite link text, so this is new code
  (`apps/files/renaming.py`, PR #118). It then checks that every link still finds what it
  found before, and refuses, changing nothing, if one doesn't. Taken names, and names that
  would shadow a list, are skipped rather than numbered. It clears `hide_prefix` once no
  note in the collection has the prefix.
- MCP: `update_collection(..., drop_prefix=True, dry_run=True|False)` returns the same preview.
- Server only. Native picks up the renames as moves through normal sync, which is already handled
  since #362's flatten.

### 4.4 Linking a vTodo project

**Now (S):**

- Add `Collection.vtodo_project_url` (a URL, validated against `settings.VTODO_URL`'s host).
- The home page shows a chip, "● vFitness in vTodo ↗".
- Edit it in the collection form, through `update_collection(vtodo_project=)` on MCP, and in the
  API.
- It isn't synced to native as anything more than a string field.

**Later (L, file as its own task, needs both repos):**

- A "Tasks" card showing the open tasks.
- vJournal's server would call vTodo's API on behalf of the viewer. That needs either a
  service-to-service token plus a mapping from Pocket ID subjects, or an OAuth grant from vJournal
  to vTodo for each user.
- vTodo would also need a reverse "Notes" link on its project page.
- This touches vTodo's auth, and other agents are working there now. It shouldn't block #609.

## 5. Data model and storage summary

| | Change |
|---|---|
| `Collection` | Add `template_note` (FK File, null, SET_NULL) and `vtodo_project_url` (URLField, blank). Migration `0019`. |
| Membership | No change. Notes: tags in the text. Lists and attachments: stored `Tag` rows. |
| List grammar | **No change** (lists already use stored tags). No new `listfmt` fixtures. |
| Native vault | **No directories.** Collections stay server metadata synced over `/api/collections`. |
| Wire | Two new optional fields on the `Collection` JSON, and new MCP tools. Server and `vj` change in the same PR. Contract test. |

## 6. Migrating Avery's vFitness notes

There are 19 notes, each named `vFitness - <thing>`, tagged `#vfitness` plus `#vfitness/{spec,
code, record, ops, state}`.

1. **Today, with no code:** Avery clicks "Make a collection" on `#vfitness`. The `vFitness - `
   prefix gets suggested, and the five sections appear right away. An agent can do the same with
   `create_collection(tag="vfitness", name="vFitness", hide_prefix="vFitness - ")`. I can't see
   Avery's vault, so I don't know whether they've already done this. **Ask Avery.**
2. **After §4.3:** run Drop prefix with a preview, check for collisions with Avery's other notes
   (`Spec`, `Ops`, `State` are likely to clash), then apply. Links to the renamed notes are rewritten (#118).
3. **After §4.4:** paste the vTodo vFitness project URL (Personal workspace).
4. Optional: pick the overview note, for example an existing "vFitness - Overview" or "Spec"
   note.

## 7. Phased plan

| Phase | Scope | Repos | Size |
|---|---|---|---|
| 0 | Retitle and rescope #609 (new "Done when", below). Avery tries Collections on vFitness and gives feedback. | vTodo task only | XS |
| 1 | Inbox and Add/Remove to collection: server service, web page, sidebar, bulk picker; native view and local `unfiled`; MCP `list_unfiled`, `add_to_collection`, `remove_from_collection`; instructions text. Tests: service, web, MCP, native vitest. | vJournal (server, native, ui) | M |
| 2 | Drop prefix with preview (web and MCP). | vJournal server | S |
| 3 | Home extras: section "+ New note", Recent strip, `template_note`. Migration and contract change (server and `vj` together). | vJournal (server, native) | S–M |
| 4 | `vtodo_project_url` chip. Can share a migration with phase 3. | vJournal | S |
| Later | Live vTodo tasks card and reverse link; cross-app auth. | vJournal and vTodo | L, own task |
| Elsewhere | Group sharing of collections. | #479 | L |

Phases 3 and 4 can go into one PR with one migration. Phases 1 and 2 are independent of each
other.

**Proposed new "Done when" for #609:**

- Avery's vFitness notes are in a vFitness collection, with sections and no `vFitness - `
  prefixes in their names.
- An Inbox lists what isn't in any collection, and items can be filed from it in bulk on web,
  native and MCP.
- A collection can link its vTodo project.

Everything else from the original proposal is either already shipped, belongs to #479, or is a new
follow-up task.

## 8. Decided (Aaron, 2026-12-07)

1. **Rescope:** #609 becomes "finish Collections". There is **no** separate `Project` object and
   no `project:` frontmatter. The task is retitled "vJournal: finish Collections (Inbox, filing,
   drop-prefix rename, vTodo link)".
2. **Inbox:** called **"Inbox"**, to match vTodo. It shows **notes and lists only**, not
   attachments, and leaves out daily notes, Dreams, `#template`, `#agent-memory` and list item
   notes. This replaces the "notes, lists and attachments" meaning in §4.1.
3. **Names** stay unique per person. Prefixes are removed with the **Drop prefix** rename and its
   preview (§4.3). Links to renamed notes must be updated, or the rename must refuse safely.
4. **vTodo:** a link chip only for now (§4.4). The live tasks card is filed as **vTodo #717**.
5. **Per-collection templates wait.** The "+ New note" button in each section (§4.2) goes ahead.
6. **MCP:** a dedicated `list_unfiled()` tool, plus `add_to_collection` and
   `remove_from_collection`.
7. **Avery:** ask for feedback after phases 1 and 2 ship.

Build order: phase 1 (Inbox and filing) and phase 2 (Drop prefix) first, then phases 3 and 4
(section "+ New note", Recent strip and the vTodo chip). `template_note` drops out of phase 3.
