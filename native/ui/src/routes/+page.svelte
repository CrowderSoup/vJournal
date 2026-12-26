<script lang="ts">
  import { onMount, tick, untrack } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import logo from '@vjournal/theme/logo.svg';
  import { swipeSheetsClosed } from '@vjournal/theme/sheet.ts';
  import { UNDO_MS } from '@vjournal/theme/page.ts';
  import Editor from '#lib/Editor.svelte';
  import Icon from '#lib/Icon.svelte';
  import { serialRunner } from '#lib/serial.ts';
  import ListView from '#lib/ListView.svelte';
  import Tree from '#lib/Tree.svelte';
  import CollectionView from '#lib/CollectionView.svelte';
  import CollectionModal from '#lib/CollectionModal.svelte';
  import ShareWarningModal from '#lib/ShareWarningModal.svelte';
  import TagsView from '#lib/TagsView.svelte';
  import InboxView from '#lib/InboxView.svelte';
  import NoteBar from '#lib/NoteBar.svelte';
  import ActionMenu from '#lib/ActionMenu.svelte';
  import { backStack } from '#lib/back.ts';
  import { undoable } from '#lib/undo.ts';
  import { modal } from '#lib/modal.ts';
  import {
    cleanSection,
    collectionItemCount,
    collectionTagsOn,
    collectionsForFile,
    entryTitle,
    extractNoteTags,
    filingTag,
    newlySharedCollections,
    unfiledEntries,
  } from '#lib/collections.ts';
  import {
    isHidden,
    recentMore,
    recentTree,
    tabOf,
    tabTree,
    type Tab,
  } from '#lib/tabs.ts';
  import {
    THEME_CHOICES,
    applyTheme,
    keepTheme,
    readTheme,
    type ThemeChoice,
  } from '#lib/theme.ts';
  import { ftsQuery, newListText } from '#lib/list.ts';
  import ShareModal from '#lib/ShareModal.svelte';
  import { LinkResolver } from '#lib/links.ts';
  import {
    applyOp,
    itemNoteName,
    itemNoteText,
    noteSnippet,
    parse as parseList,
    serialize as serializeList,
    type Item,
    type NoteInfo,
  } from '@vjournal/list';
  import { noteHost } from '#lib/host.ts';
  import { opensWithTitle } from '#lib/title.ts';
  import { linkContexts, linksOut, properties } from '#lib/panel.ts';
  import {
    CHANGES,
    KINDS,
    NO_FILTERS,
    SORTS,
    changedMid,
    kindIcon,
    metaLine,
    results as searchResults,
    snippetParts,
    tagChoices,
    type Filters,
  } from '#lib/search.ts';
  import {
    TODAY,
    move as movePin,
    tiles as pinTiles,
    todayPath,
    toggle as togglePin,
    type Tile,
  } from '#lib/pins.ts';
  import {
    badge,
    reported,
    requested,
    type Connection,
    type SyncState,
  } from '#lib/sync.ts';
  import {
    embeddedInfo,
    embeddedLogin,
    embeddedSetFolder,
    native,
    onQuitRequested,
    quitApp,
    setUnsaved,
    request,
    subscribe,
    addAttachment,
    openExternal,
    vaultImageUrl,
    type EmbeddedInfo,
    type LoginStep,
  } from '#lib/backend.ts';
  import type { Collection, FileShares, FileTags } from '#lib/types.ts';
  import type {
    Entry,
    Note,
    Status,
    Conflict,
    SearchHit,
    DaemonEvent,
  } from '#lib/types.ts';
  let vault = $state('');
  let connectedVault = $state('');
  let connection = $state<Connection>('offline');
  let demo = $state(true);
  // The engine inside the app: phones always, computers when chosen.
  let embedded = $state<EmbeddedInfo | null>(null);
  let signingIn = $state(false);
  let server = $state('https://vjournal.crowdersoup.com');
  let deviceName = $state('phone');
  // Computers: the folder to sync, so other editors see the files.
  let folder = $state('');
  let login = $state<LoginStep | null>(null);
  let starting = $state('');
  // The sidebar as the Browse sheet, on a window too narrow to keep it
  // beside the page (packages/theme/frame.css: html.frame-browse-open).
  let drawer = $state(false);
  // The account menu at the sidebar's foot, and the theme it sets.
  let account = $state(false);
  let theme = $state<ThemeChoice>('system');
  let entries = $state<Entry[]>([]);
  let status = $state<Status>({
    cursor: 0,
    files: 0,
    queued: 0,
    conflicts: 0,
    metadata_only: 0,
  });
  let conflicts = $state<Conflict[]>([]);
  // The home screen's pins (#lib/pins.ts), kept by the server.
  let homePins = $state<string[]>([]);
  // Collections synced from the server, plus full-vault search hits for counts/tags.
  let collections = $state<Collection[]>([]);
  let allHits = $state<SearchHit[]>([]);
  const hitsById = $derived(new Map(allHits.map((h) => [h.id, h])));
  const activeCollections = $derived(collections.filter((c) => !c.is_archived));
  let activeCollectionId = $state<string | null>(null);
  const activeCollection = $derived(
    activeCollectionId
      ? (collections.find((c) => c.id === activeCollectionId) ?? null)
      : null,
  );
  let showTags = $state(false);
  // The Inbox (vTodo #609): what isn't in one of your collections yet.
  let showInbox = $state(false);
  let filingBusy = $state(false);
  let filingSheet = $state(false);
  // Said inside the filing sheet: the page's own messages are behind it.
  let filingProblem = $state('');
  let filingCollectionId = $state('');
  let filingSection = $state('');
  const ownCollections = $derived(
    activeCollections.filter((c) => c.role === 'owner'),
  );
  // The Inbox shows once you have an active collection of your own, as on
  // the web (context_processors.inbox).
  const hasOwnCollection = $derived(ownCollections.length > 0);
  const inboxItems = $derived(unfiledEntries(collections, entries, hitsById));
  let collectionModal = $state<{
    mode: 'create' | 'edit' | 'share';
    tag?: string;
    collection?: Collection | null;
  } | null>(null);
  let collectionModalBusy = $state(false);
  let collectionModalError = $state('');
  // New, from the bar: a note or a list, by name.
  let creating = $state<'note' | 'list' | null>(null);
  let newName = $state('');
  let newTag = $state('');
  let shareWarning = $state<{
    itemTitle: string;
    itemKind: string;
    collections: Collection[];
    onconfirm: () => void;
    oncancel: () => void;
  } | null>(null);
  const confirmedShareSaves = new Set<string>();
  let listTags = $state<string[]>([]);
  let listTagDraft = $state('');
  // Conflict copies sit beside your other notes and lists; the daemon's
  // list says which they are.
  const conflictPaths = $derived(new Set(conflicts.map((c) => c.path)));
  let note = $state<Note | null>(null);
  let buffer = $state('');
  let drafts = $state<Record<string, { note: Note; buffer: string }>>({});
  let error = $state('');
  let saving = $state(false);
  let loading = $state(false);
  let syncState = $state<SyncState>('idle');
  let remoteChanged = $state(false);
  // The text this app last sent the daemon for each path. The daemon says a
  // file changed after every save, ours included, and again once a sync has
  // sent it: that echo isn't someone else's edit.
  const written: Record<string, string> = {};
  let sidebarQuery = $state('');
  // Which kind Show more and the Notes and Lists places open.
  let tab = $state<Tab>('notes');
  // Show more: the whole tab, newest edit first, in the main pane.
  let browse = $state<Tab | 'all' | null>(null);
  let conflictOnly = $state(false);
  let mode = $state<'source' | 'list'>('source');
  let backlinks = $state<Entry[]>([]);
  // The note's side panel: closed until asked for. Notes like it come from
  // the server, once per note, when the panel opens.
  let panel = $state(false);
  // The open note's menu (its ⋯), and a list's box for adding a tag.
  let menu = $state(false);
  let menuButton = $state<HTMLButtonElement>();
  let tagging = $state(false);
  let similar = $state<{ id: string; path: string; title: string }[]>([]);
  let similarFor = '';
  // Its own value: `note` is new with every save.
  const openAt = $derived(note?.path);
  const current = $derived(entries.find((entry) => entry.path === note?.path));
  // A list's frontmatter only says it's a list, and its notes are on their
  // items: neither is worth a block in its panel.
  const props = $derived(
    note && current?.kind !== 'list' ? properties(note.content) : [],
  );
  const outgoing = $derived(
    note && current?.kind !== 'list'
      ? linksOut(
          note.content,
          note.path,
          entries.map((e) => e.path),
        )
          .map((path) => entries.find((e) => e.path === path))
          .filter((e): e is Entry => !!e)
      : [],
  );
  $effect(() => {
    const path = openAt;
    if (!panel || !path || similarFor === path) return;
    similarFor = path;
    similar = [];
    // The server compares notes with notes.
    if (!path.endsWith('.md')) return;
    rpc<{ id: string; path: string; title: string }[]>({
      method: 'related',
      params: { path },
    })
      .then((found) => {
        if (note?.path === path) similar = found;
      })
      .catch(() => {
        if (note?.path === path) similarFor = ''; // offline: next time
      });
  });
  // The lines that link here, under each note that does, once the panel is
  // open. Only from notes on this computer: it's not worth a download.
  let contexts = $state.raw<Record<string, string[]>>({});
  $effect(() => {
    const target = openAt;
    if (!panel || !target) return;
    const from = backlinks.filter((e) => e.local).slice(0, 50);
    const resolver = untrack(
      () => new LinkResolver(entries.map((e) => e.path)),
    );
    void Promise.all(
      from.map(async (e): Promise<[string, string[]]> => {
        const { content } = await rpc<Note>({
          method: 'read_note',
          params: { path: e.path },
        }).catch(() => ({ content: '' }));
        return [e.id, linkContexts(content, e.path, target, resolver)];
      }),
    ).then((found) => {
      if (note?.path === target) contexts = Object.fromEntries(found);
    });
  });
  // Who your list is shared with: for its Share sheet and its panel.
  let shares = $state.raw<(FileShares & { path: string }) | null>(null);
  let sharing = $state(false);
  let shareBusy = $state(false);
  let shareProblem = $state('');
  async function askShares(
    call:
      | { method: 'file_shares' }
      | { method: 'share_file'; username: string; role: string }
      | { method: 'unshare_file'; username: string },
  ) {
    const path = note?.path;
    if (!path) return false;
    const { method, ...rest } = call;
    shareBusy = true;
    shareProblem = '';
    try {
      const now = await rpc<FileShares>({
        method,
        params: { path, ...rest },
      } as Parameters<typeof request>[1]);
      if (note?.path === path) shares = { ...now, path };
      return true;
    } catch (cause) {
      if (note?.path === path) shareProblem = describe(cause);
      return false;
    } finally {
      shareBusy = false;
    }
  }
  $effect(() => {
    if (!panel || current?.kind !== 'list' || current.role !== 'owner') return;
    const path = current.path;
    untrack(() => {
      if (shares?.path !== path) void askShares({ method: 'file_shares' });
    });
  });
  function openShare() {
    menu = false;
    if (shares?.path !== note?.path) shares = null;
    sharing = true;
    void askShares({ method: 'file_shares' });
  }
  // Rename…, from the menu: a note's file name, or a list's title, as on
  // the web.
  let renaming = $state(false);
  let renameTo = $state('');
  let renameProblem = $state('');
  let renameBusy = $state(false);
  function openRename() {
    menu = false;
    renameProblem = '';
    renameTo =
      current?.kind === 'list'
        ? title
        : (note?.path.split('/').at(-1) ?? '').replace(/\.md$/, '');
    renaming = true;
  }
  async function renameOpen(event: SubmitEvent) {
    event.preventDefault();
    const entry = current;
    const name = renameTo.trim();
    if (!note || !entry || !name || renameBusy) return;
    if (entry.kind === 'list') {
      try {
        const doc = parseList(buffer, { missingIds: 'leave' });
        applyOp(doc, { op: 'set_title', title: name });
        edit(serializeList(doc));
        renaming = false;
      } catch (cause) {
        renameProblem = describe(cause);
      }
      return;
    }
    renameBusy = true;
    try {
      // What's typed is saved first, under the name it was typed in.
      if (saveTimer) clearTimeout(saveTimer);
      await save();
      if (note?.path !== entry.path) return;
      if (drafts[entry.path]) {
        renameProblem = "It has changes that aren't saved yet. Try again.";
        return;
      }
      await deletion.flush(); // it may have had this name
      const renamed = await rpc<Note>({
        method: 'rename_note',
        params: { path: entry.path, name },
      });
      syncState = requested(syncState);
      renaming = false;
      follow(entry.path, renamed.path);
      await refresh(true);
    } catch (cause) {
      renameProblem = describe(cause);
    } finally {
      renameBusy = false;
    }
  }
  /** A note has another name now, here or from a sync: stay with it, and
   * with what's typed in it. */
  function follow(old: string, path: string) {
    if (old === path) return;
    entries = entries.map((e) => (e.path === old ? { ...e, path } : e));
    const draft = drafts[old];
    if (draft) {
      drafts[path] = { ...draft, note: { ...draft.note, path } };
      delete drafts[old];
    }
    delete failed[old];
    if (written[old] !== undefined) written[path] = written[old];
    delete written[old];
    if (note?.path === old) note = { ...note, path };
  }
  function openPath(path: string) {
    const entry = entries.find((e) => e.path === path);
    if (entry) void open(entry);
  }
  // An image or a PDF, open on its own screen, and its tags.
  let file = $state<Entry | null>(null);
  let fileTags = $state<FileTags>({ tags: [], from_notes: [] });
  let fileLinks = $state<Entry[]>([]);
  let tagDraft = $state('');
  let switcher = $state(false);
  // The home screen's own search box; it searches in place.
  let homeSearch = $state<HTMLInputElement>();
  let query = $state('');
  // What the daemon's index found for the query (everything, for none).
  let found = $state<SearchHit[]>([]);
  let filters = $state<Filters>({ ...NO_FILTERS });
  // The Notes and Lists places: pages of their own, as on the web.
  const place = $derived(
    !query.trim() && (browse === 'notes' || browse === 'lists') ? browse : null,
  );
  // The results view: something typed in the home box, or Show more.
  const viewing = $derived(
    !note && !place && (!!query.trim() || browse !== null),
  );
  const PLACE_PAGE = 100; // the web's NOTES_PAGE
  let placeSearch = $state('');
  let placePage = $state(1);
  const placeRows = $derived(
    place
      ? entries
          .filter(
            (e) =>
              !isHidden(e) &&
              (place === 'lists') === (e.kind === 'list') &&
              (place === 'lists' || e.role === 'owner' || e.revision === 0),
          )
          .sort((a, b) => (b.modified_at ?? 0) - (a.modified_at ?? 0))
      : [],
  );
  const rows = $derived(
    switcher || viewing
      ? searchResults(
          entries,
          found,
          query,
          switcher ? NO_FILTERS : filters,
          Date.now(),
        )
      : [],
  );
  // The switcher keeps to a short list; the results view shows them all.
  const hits = $derived(
    rows.slice(0, switcher ? 30 : rows.length).map((row) => row.entry),
  );
  const tagsFound = $derived(tagChoices(found));
  let highlighted = $state(0);
  // Opened from the switcher: keep the keyboard flowing into the editor.
  let focusEditor = $state(false);
  let settings = $state(false);
  let settingsTab = $state<'general' | 'sync'>('general');
  let foldersSaved = $state(false);
  let picks = $state('');
  let allFolders = $state(true);
  let session = 0;
  let opening = 0;
  let cancel: () => void = () => {};
  let refreshTimer: ReturnType<typeof setTimeout> | undefined;
  const dirty = $derived(note !== null && buffer !== note.content);
  const dirtyCount = $derived(Object.keys(drafts).length);
  // A list's are at its top, where they can be taken off.
  const noteTags = $derived(
    note && current?.kind !== 'list' ? [...extractNoteTags(buffer)] : [],
  );
  // Until its first sync a new note has no owner on record: it's yours.
  const mine = $derived(
    !!current && (current.role === 'owner' || current.revision === 0),
  );
  const noteCrumbs = $derived(
    collectionsForFile(
      collections,
      current,
      current?.kind === 'list' ? listTags : extractNoteTags(buffer),
    ),
  );
  // The Collections crumbs and sheet file the open file, or else the open
  // note or list, as the web's _filing does on all three pages.
  const filingEntry = $derived(file ?? current);
  const filingCrumbs = $derived(
    file ? collectionsForFile(collections, file, fileTags.tags) : noteCrumbs,
  );
  // Add to collection offers only the ones it isn't in yet.
  const filingChoices = $derived(
    ownCollections.filter(
      (c) => !filingCrumbs.some((cc) => cc.collection.id === c.id),
    ),
  );
  const title = $derived(
    current?.title ||
      note?.path
        .split('/')
        .at(-1)
        ?.replace(/\.(md|list)$/, '') ||
      'Your next thought',
  );
  /** Where Back from the open note or file goes, by name. */
  const backLabel = $derived(
    showInbox
      ? 'Inbox'
      : activeCollection
        ? activeCollection.name
        : showTags
          ? 'Tags'
          : query.trim()
            ? 'Search'
            : browse && filters.tag
              ? `#${filters.tag}`
              : browse === 'notes'
                ? 'Notes'
                : browse === 'lists'
                  ? 'Lists'
                  : browse === 'shared'
                    ? 'Shared'
                    : browse === 'all'
                      ? 'Search'
                      : 'Home',
  );
  const conflictTree = $derived({
    label: '',
    path: '',
    children: [],
    files: entries.filter((entry) => conflictPaths.has(entry.path)),
  });
  // The sidebar's sections: Recent (yours, notes and lists together) and
  // Shared (a tree by person). Pinned is the home screen's pins.
  const recent = $derived(recentTree(entries));
  const recentHasMore = $derived(recentMore(entries));
  const sharedTree = $derived(tabTree(entries, 'shared'));
  /** The rest of this tab, as the empty search does: newest edit first. */
  function showMore() {
    flushSave();
    settings = false;
    account = false;
    file = null;
    browse = tab;
    placePage = 1;
    placeSearch = '';
    filters = {
      ...NO_FILTERS,
      kind: tab === 'notes' ? 'notes' : tab === 'lists' ? 'lists' : '',
      shared: tab === 'shared',
    };
    query = '';
    switcher = false;
    conflictOnly = false;
    opening++;
    note = null;
    buffer = '';
    backlinks = [];
    loading = false;
    drawer = false;
  }
  const folderOf = (path: string) => path.split('/').slice(0, -1);
  const homeTiles = $derived(pinTiles(homePins, entries, new Date()));
  const sidebarPins = $derived(
    homeTiles.filter((tile) => tile.kind !== 'today'),
  );
  const pinned = $derived(current ? homePins.includes(current.id) : false);
  const syncInfo = $derived(
    badge(
      syncState,
      status.queued,
      demo,
      embedded?.running && embedded.vault === connectedVault
        ? embedded.paused
        : null,
    ),
  );
  /** Back to the home screen. Unsaved text stays in its draft. */
  function home() {
    flushSave();
    settings = false;
    account = false;
    file = null;
    browse = null;
    activeCollectionId = null;
    showTags = false;
    showInbox = false;
    filters = { ...NO_FILTERS };
    query = '';
    opening++;
    note = null;
    buffer = '';
    backlinks = [];
    loading = false;
    drawer = false;
  }
  // Where a collection's Back goes: what was showing when it was opened,
  // as the web's Back goes back in history.
  let collectionBack: () => void = home;
  // The section a note's crumb opened its collection at (`#tag/<key>`),
  // as the web's crumbs link to /c/<id>/#section-<key>.
  let collectionSection = $state('');
  function openCollection(id: string, section = '') {
    collectionSection = section;
    const fromFile = file;
    const fromNote = note ? current : undefined;
    collectionBack = showTags
      ? openTags
      : showInbox
        ? openInbox
        : fromFile
          ? () => void openFile(fromFile)
          : fromNote
            ? () => void open(fromNote)
            : home;
    flushSave();
    settings = false;
    account = false;
    file = null;
    browse = null;
    showTags = false;
    showInbox = false;
    opening++;
    note = null;
    buffer = '';
    backlinks = [];
    loading = false;
    drawer = false;
    activeCollectionId = id;
  }
  function openInbox() {
    flushSave();
    settings = false;
    account = false;
    file = null;
    browse = null;
    activeCollectionId = null;
    showTags = false;
    opening++;
    note = null;
    buffer = '';
    backlinks = [];
    loading = false;
    drawer = false;
    showInbox = true;
  }
  /** Put notes, lists and files in a collection (or a section of it), as
   * the server's add_to_collection: a note's tag goes in its text (the
   * daemon's retag_note, offline), a list's or file's is stored (file_tags,
   * online). Asks first when that shares them through a shared collection. */
  async function fileInto(
    items: Entry[],
    coll: Collection,
    section: string,
    confirmed = false,
  ) {
    const plan = items
      .map((entry) => {
        const tags = hitsById.get(entry.id)?.tags ?? [];
        return { entry, tags, tag: filingTag(coll, tags, section) };
      })
      .filter((p): p is typeof p & { tag: string } => p.tag !== null);
    if (!plan.length) return;
    if (!confirmed) {
      const triggered = new Map<string, Collection>();
      for (const p of plan)
        for (const c of newlySharedCollections(collections, p.tags, [
          ...p.tags,
          p.tag,
        ]))
          triggered.set(c.id, c);
      if (triggered.size) {
        shareWarning = {
          itemTitle:
            plan.length === 1
              ? plan[0].entry.title ||
                plan[0].entry.path
                  .split('/')
                  .at(-1)!
                  .replace(/\.(md|list)$/, '')
              : `${plan.length} items`,
          itemKind: plan.length === 1 ? plan[0].entry.kind : 'selection',
          collections: [...triggered.values()],
          oncancel: () => {
            shareWarning = null;
          },
          onconfirm: () => {
            shareWarning = null;
            void fileInto(items, coll, section, true);
          },
        };
        return;
      }
    }
    await applyFiling(
      plan.map((p) => ({ entry: p.entry, add: [p.tag], remove: [] })),
    );
  }
  /** Take notes, lists and files out of a collection: its tag and every
   * section tag. A file that's in only because a note embeds it stays. */
  async function takeOut(items: Entry[], coll: Collection) {
    const plan: { entry: Entry; add: string[]; remove: string[] }[] = [];
    const stuck: string[] = [];
    for (const entry of items) {
      let tags = hitsById.get(entry.id)?.tags ?? [];
      if (entry.kind === 'attachment') {
        // Its search tags include those from the notes that embed it; only
        // its own can come off.
        try {
          tags = (
            await rpc<FileTags>({
              method: 'file_tags',
              params: { path: entry.path },
            })
          ).tags;
        } catch (cause) {
          error = describe(cause);
          return;
        }
      }
      const remove = collectionTagsOn(coll, tags);
      if (remove.length) plan.push({ entry, add: [], remove });
      else if (entry.kind === 'attachment')
        stuck.push(entry.path.split('/').at(-1)!);
    }
    await applyFiling(plan);
    if (stuck.length)
      error = `${stuck.join(', ')}: in ${coll.name} because a note in it embeds ${stuck.length === 1 ? 'it' : 'them'}. Take ${stuck.length === 1 ? 'it' : 'them'} out of that note instead.`;
  }
  async function applyFiling(
    plan: { entry: Entry; add: string[]; remove: string[] }[],
  ) {
    if (!plan.length) return;
    filingBusy = true;
    const problems: string[] = [];
    try {
      for (const { entry, add, remove } of plan) {
        const name = entry.title || entry.path.split('/').at(-1)!;
        try {
          if (entry.kind === 'note') {
            if (note?.path === entry.path) {
              // Save what's typed first, waiting for a save already running.
              if (saveTimer) clearTimeout(saveTimer);
              await save();
            }
            if (drafts[entry.path]) {
              problems.push(`${name} has unsaved changes`);
              continue;
            }
            const before = note?.path === entry.path ? note.hash : null;
            const saved = await rpc<Note>({
              method: 'retag_note',
              params: { path: entry.path, add, remove },
            });
            // Typed meanwhile: keep the typing. Its save is from the old
            // hash, so the daemon refuses it as a conflict, never overwrites.
            if (
              note?.path === entry.path &&
              note.hash === before &&
              !drafts[entry.path]
            ) {
              note = saved;
              buffer = saved.content;
            }
          } else {
            const res = await rpc<FileTags>({
              method: 'file_tags',
              params: { path: entry.path, add, remove },
            });
            if (note?.path === entry.path) listTags = res.tags;
            if (file?.id === entry.id) fileTags = res;
          }
        } catch (cause) {
          problems.push(`${name}: ${describe(cause)}`);
        }
      }
      await refresh(true);
    } finally {
      filingBusy = false;
    }
    if (problems.length) error = problems.join('; ');
  }
  function openFiling() {
    menu = false;
    filingSection = '';
    filingCollectionId = filingChoices[0]?.id ?? '';
    filingProblem = '';
    filingSheet = true;
  }
  function openTags() {
    flushSave();
    showInbox = false;
    settings = false;
    account = false;
    file = null;
    browse = null;
    activeCollectionId = null;
    opening++;
    note = null;
    buffer = '';
    backlinks = [];
    loading = false;
    drawer = false;
    showTags = true;
  }
  function openSettings(nextTab: 'general' | 'sync' = 'general') {
    flushSave();
    account = false;
    file = null;
    browse = null;
    activeCollectionId = null;
    showTags = false;
    showInbox = false;
    opening++;
    note = null;
    buffer = '';
    backlinks = [];
    loading = false;
    drawer = false;
    settingsTab = nextTab;
    foldersSaved = false;
    settings = true;
  }
  /** Back from a note or a file: to the results or the home screen it was
   * opened from, which opening it left as they were. */
  function closeNote() {
    flushSave();
    file = null;
    opening++;
    note = null;
    buffer = '';
    backlinks = [];
    loading = false;
    drawer = false;
    panel = false;
    menu = false;
    // The list it was opened from, where you left it.
    void tick().then(() => scrollTo(0, leftAt));
  }
  let leftAt = 0;
  // Deleting is one tap and an Undo, not a question. The daemon is told once
  // the Undo has gone, with the exact version that was open: changed since
  // (another device), the note is kept.
  type Gone = { entry: Entry; name: string; hash: string; vault: string };
  let deleted = $state.raw<Gone | null>(null);
  // Gone from the screen, not yet from the daemon's list.
  const leaving = new Set<string>();
  const deletion = undoable<Gone>(UNDO_MS, async (gone) => {
    if (deleted === gone) deleted = null;
    try {
      await request(gone.vault, {
        method: 'delete_note',
        params: { path: gone.entry.path, if_hash: gone.hash },
      });
    } catch (cause) {
      const why = describe(cause);
      error = /\b409\b/.test(why)
        ? `“${gone.name}” changed somewhere else, so it was kept.`
        : `“${gone.name}” wasn't deleted: ${why}`;
    }
    leaving.delete(gone.entry.id);
    if (gone.vault === connectedVault) await refresh(true).catch(() => {});
  });
  async function deleteOpen() {
    menu = false;
    const entry = current;
    if (!note || !entry || !mine) return;
    const name = title;
    // What's typed is saved first, so what comes back is all of it.
    if (saveTimer) clearTimeout(saveTimer);
    await save();
    if (note?.path !== entry.path) return;
    if (drafts[entry.path]) {
      error = `“${name}” has changes that aren't saved yet, so it wasn't deleted.`;
      return;
    }
    const gone = { entry, name, hash: note.hash, vault: connectedVault };
    leaving.add(entry.id);
    entries = entries.filter((e) => e.id !== entry.id);
    closeNote();
    deletion.schedule(gone);
    deleted = gone;
  }
  async function undoDelete() {
    const gone = deletion.undo();
    deleted = null;
    if (!gone) return;
    leaving.delete(gone.entry.id);
    try {
      await refresh(true);
      const entry = entries.find((e) => e.id === gone.entry.id);
      if (entry) await open(entry);
    } catch (cause) {
      error = describe(cause);
    }
  }
  // The open note's editor, and whether its find box is showing.
  let editor = $state<ReturnType<typeof Editor>>();
  let finding = $state(false);
  // Android's Back closes what's open, a layer at a time (#lib/back.ts).
  const depth = $derived(
    (settings ||
    showInbox ||
    showTags ||
    activeCollection ||
    browse ||
    query.trim()
      ? 1
      : 0) +
      (note || file || loading ? 1 : 0) +
      (finding ? 1 : 0) +
      (menu ||
      panel ||
      drawer ||
      account ||
      switcher ||
      creating ||
      filingSheet ||
      renaming ||
      sharing ||
      collectionModal ||
      shareWarning
        ? 1
        : 0),
  );
  function closeTop() {
    const itemSheet = document.querySelector<HTMLDialogElement>(
      'dialog.item-sheet[open]',
    );
    if (itemSheet) itemSheet.close();
    else if (shareWarning) shareWarning.oncancel();
    else if (collectionModal) collectionModal = null;
    else if (creating) creating = null;
    else if (filingSheet) filingSheet = false;
    else if (renaming) renaming = false;
    else if (sharing) sharing = false;
    else if (switcher) switcher = false;
    else if (menu) menu = false;
    else if (account) account = false;
    else if (drawer) drawer = false;
    else if (panel) panel = false;
    else if (finding) editor?.endFind();
    else if (note || file || loading) closeNote();
    else if (settings) settings = false;
    else if (activeCollection) collectionBack();
    else home();
  }
  const back = backStack({
    depth: () => depth,
    close: closeTop,
    push: (n) =>
      void goto('', { state: { layer: n }, shallow: true, reset: false }),
    go: (by) => history.go(by),
  });
  $effect(() => {
    void depth;
    untrack(back.settle);
  });
  $effect(() => {
    const at = (page.state as { layer?: number }).layer ?? 0;
    untrack(() => back.arrived(at));
  });
  /** The bar's Notes and Lists: every one, newest edit first, as the web's
   * Notes and Lists pages. */
  function browseTab(next: Tab) {
    activeCollectionId = null;
    showTags = false;
    showInbox = false;
    tab = next;
    showMore();
  }
  /** The web's Search page: what matches, or for nothing typed everything,
   * newest edit first. */
  function searchFor(text: string) {
    home();
    browse = 'all';
    query = text;
    sidebarQuery = '';
  }
  /** Today: today's daily note, made the first time it's opened. */
  function openToday() {
    const path = todayPath(new Date());
    const made = entries.find((entry) => entry.path === path);
    void openTile({
      key: TODAY,
      kind: 'today',
      title: "Today's note",
      entry: made,
    });
  }
  function chooseTheme(next: ThemeChoice) {
    theme = next;
    keepTheme(localStorage, next);
    applyTheme(
      document.documentElement,
      document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]'),
      next,
      matchMedia('(prefers-color-scheme: dark)').matches,
    );
  }
  // The Browse sheet is html.frame-browse-open (packages/theme/frame.css).
  $effect(() => {
    document.documentElement.classList.toggle('frame-browse-open', drawer);
  });
  async function createNew(event: SubmitEvent) {
    event.preventDefault();
    const kind = creating;
    // Names are flat: a slash would be a folder.
    const name = newName.replace(/[/\\]/g, ' ').trim();
    if (!kind || !name) return;
    const path = kind === 'list' ? `Lists/${name}.list` : `Notes/${name}.md`;
    if (entries.some((entry) => entry.path === path)) {
      error = `You already have a ${kind} called ${name}.`;
      return;
    }
    error = '';
    try {
      await deletion.flush(); // it may have had this name
      const initialContent =
        kind === 'list'
          ? newListText(name)
          : newTag
            ? `---\ntags:\n  - ${newTag}\n---\n`
            : '';
      await rpc<Note>({
        method: 'write_note',
        params: {
          path,
          content: initialContent,
          if_hash: null,
        },
      });
      if (kind === 'list' && newTag) {
        await rpc<FileTags>({
          method: 'file_tags',
          params: { path, add: [newTag], remove: [] },
        }).catch(() => {});
      }
      creating = null;
      newName = '';
      newTag = '';
      syncState = requested(syncState);
      await refresh();
      const made = entries.find((entry) => entry.path === path);
      if (made) await open(made, true);
    } catch (cause) {
      error = describe(cause);
    }
  }
  /** Search: in the home screen's box when it is showing, else the switcher. */
  function find() {
    drawer = false;
    if (!note && homeSearch) homeSearch.focus();
    else {
      query = '';
      switcher = true;
    }
  }
  function describe(cause: unknown) {
    return cause instanceof Error ? cause.message : String(cause);
  }
  async function rpc<T>(call: Parameters<typeof request<T>>[1]) {
    return await request<T>(connectedVault, call);
  }
  // Whether the file list may be out of date: a file_changed, conflict or
  // lagged event came since it was read. Most syncs change no file (a
  // nudge, the pins), and an imported vault's list is thousands of entries
  // to send over IPC and draw again.
  let filesStale = true;
  async function refresh(files = true) {
    const own = session;
    const readFiles = files || filesStale;
    filesStale = false;
    const [
      nextStatus,
      nextEntries,
      nextConflicts,
      nextPins,
      nextCollections,
      nextHits,
    ] = await Promise.all([
      rpc<Status>({ method: 'status' }),
      readFiles ? rpc<Entry[]>({ method: 'files' }) : null,
      rpc<Conflict[]>({ method: 'conflicts' }),
      // A daemon from before pins: show today's note, as a new account does.
      rpc<string[]>({ method: 'get_home_pins' }).catch(() => [TODAY]),
      rpc<Collection[]>({ method: 'get_collections' }).catch(() => []),
      readFiles
        ? rpc<SearchHit[]>({ method: 'search', params: { query: '' } }).catch(
            () => [],
          )
        : null,
    ]).catch((cause) => {
      if (readFiles) filesStale = true;
      throw cause;
    });
    if (own !== session) return;
    status = nextStatus;
    if (nextEntries) {
      const open = current;
      const now = open && nextEntries.find((entry) => entry.id === open.id);
      if (open && now && now.path !== open.path) follow(open.path, now.path);
      entries = nextEntries.filter((entry) => !leaving.has(entry.id));
    }
    conflicts = nextConflicts;
    homePins = nextPins;
    collections = nextCollections;
    if (nextHits) allHits = nextHits;
  }
  async function getBacklinks(path: string) {
    const own = session;
    const targets = [
      path,
      path.replace(/\.(md|list)$/, ''),
      path.split('/').at(-1)!,
      path
        .split('/')
        .at(-1)!
        .replace(/\.(md|list)$/, ''),
    ];
    const ids = new Set(
      (
        await Promise.all(
          [...new Set(targets)].map((target) =>
            rpc<string[]>({ method: 'backlinks', params: { target } }),
          ),
        )
      ).flat(),
    );
    if (own === session && note?.path === path)
      backlinks = entries.filter(
        (entry) => ids.has(entry.id) && entry.path !== path,
      );
  }
  function edit(content: string) {
    buffer = content;
    if (!note) return;
    if (content === note.content) delete drafts[note.path];
    else drafts[note.path] = { note, buffer: content };
    if (note.readonly) return;
    delete failed[note.path];
    scheduleSave(mode === 'list' ? 0 : 700);
  }
  /** Links and images in the open note, from this computer's vault. */
  function hostFor(path: string) {
    return noteHost({
      source: path,
      paths: () => entries.map((entry) => entry.path),
      imageSrc: (image) => vaultImageUrl(connectedVault, image),
      openPath: (target) => {
        const entry = entries.find((e) => e.path === target);
        if (entry) void open(entry);
      },
      search: (text) => {
        home();
        query = text;
      },
      showTag,
      openExternal,
      attach: (name, blob) => addAttachment(connectedVault, name, blob),
    });
  }
  /** The note an item of the list at `listPath` links to, if it's here. */
  function itemNoteEntry(listPath: string, item: Item) {
    if (!item.note) return null;
    const path = new LinkResolver(entries.map((e) => e.path)).resolve(
      item.note,
      listPath,
    );
    const entry = path ? entries.find((e) => e.path === path) : undefined;
    return entry?.kind === 'note' ? entry : null;
  }
  /** What shows under an item with a note: the note's first words. */
  async function itemNoteInfo(
    listPath: string,
    item: Item,
  ): Promise<NoteInfo | null> {
    const entry = itemNoteEntry(listPath, item);
    if (!entry) return null;
    const draft = drafts[entry.path];
    const text =
      draft?.buffer ??
      (
        await rpc<Note>({
          method: 'read_note',
          params: { path: entry.path },
        })
      ).content;
    return { snippet: noteSnippet(text) };
  }
  /** An item's note, made first if it has none, as the web's "Add a note":
   * named after the item, naming the list in its frontmatter. */
  async function openItemNote(
    listPath: string,
    item: Item,
    link: (name: string) => void,
  ) {
    const existing = itemNoteEntry(listPath, item);
    if (existing) return void (await open(existing));
    await deletion.flush();
    const listName = listPath
      .split('/')
      .at(-1)!
      .replace(/\.list$/, '');
    // How the note's list: line names the list: its name, unless a note of
    // that name would be found first (item_notes.list_link_name).
    const listLink = entries.some(
      (e) =>
        e.kind === 'note' &&
        e.path.split('/').at(-1)!.toLowerCase() ===
          `${listName.toLowerCase()}.md`,
    )
      ? `${listName}.list`
      : listName;
    // Names are unique per person: the first free one, as the server's.
    const taken = new Set(
      entries.map((e) => e.path.split('/').at(-1)!.toLowerCase()),
    );
    const base = itemNoteName(item.text);
    let name = base;
    for (let n = 2; taken.has(`${name.toLowerCase()}.md`); n++)
      name = `${base} ${n}`;
    const path = `Notes/${name}.md`;
    await rpc<Note>({
      method: 'write_note',
      params: { path, content: itemNoteText(listLink), if_hash: null },
    });
    link(name);
    syncState = requested(syncState);
    await refresh();
    const made = entries.find((entry) => entry.path === path);
    if (made) await open(made, true);
  }
  /** Every note, file and list with a tag, as the web's ?tag= search. */
  function showTag(tag: string) {
    home();
    browse = 'all';
    filters = { ...NO_FILTERS, tag };
  }
  /** An image or a PDF: its preview, its tags, and the notes it's in. */
  async function openFile(entry: Entry) {
    flushSave();
    if (!note && !file) leftAt = scrollY;
    settings = false;
    account = false;
    drawer = false;
    switcher = false;
    note = null;
    buffer = '';
    file = entry;
    tagDraft = '';
    fileLinks = [];
    fileTags = { tags: [], from_notes: [] };
    const own = session;
    try {
      const [tags, ids] = await Promise.all([
        rpc<FileTags>({ method: 'file_tags', params: { path: entry.path } }),
        Promise.all(
          [entry.path, entry.path.split('/').at(-1)!].map((target) =>
            rpc<string[]>({ method: 'backlinks', params: { target } }),
          ),
        ),
      ]);
      if (own !== session || file?.id !== entry.id) return;
      fileTags = tags;
      const linking = new Set(ids.flat());
      fileLinks = entries.filter((e) => linking.has(e.id));
    } catch (cause) {
      error = describe(cause);
    }
  }
  async function retag(add: string[], remove: string[], confirmed = false) {
    if (!file || (!add.length && !remove.length)) return;
    if (!confirmed && add.length && file.role === 'owner') {
      const triggered = newlySharedCollections(collections, fileTags.tags, [
        ...fileTags.tags,
        ...add,
      ]);
      if (triggered.length) {
        const targetName = file.path.split('/').at(-1) ?? file.path;
        shareWarning = {
          itemTitle: targetName,
          itemKind: 'file',
          collections: triggered,
          oncancel: () => {
            shareWarning = null;
          },
          onconfirm: () => {
            shareWarning = null;
            void retag(add, remove, true);
          },
        };
        return;
      }
    }
    try {
      fileTags = await rpc<FileTags>({
        method: 'file_tags',
        params: { path: file.path, add, remove },
      });
      tagDraft = '';
      await refresh(true);
    } catch (cause) {
      error = describe(cause);
    }
  }
  async function retagList(add: string[], remove: string[], confirmed = false) {
    if (!note || current?.kind !== 'list' || (!add.length && !remove.length))
      return;
    if (!confirmed && add.length && current.role === 'owner') {
      const triggered = newlySharedCollections(collections, listTags, [
        ...listTags,
        ...add,
      ]);
      if (triggered.length) {
        shareWarning = {
          itemTitle: title,
          itemKind: 'list',
          collections: triggered,
          oncancel: () => {
            shareWarning = null;
          },
          onconfirm: () => {
            shareWarning = null;
            void retagList(add, remove, true);
          },
        };
        return;
      }
    }
    try {
      const res = await rpc<FileTags>({
        method: 'file_tags',
        params: { path: note.path, add, remove },
      });
      listTags = res.tags;
      listTagDraft = '';
      tagging = false;
      await refresh(true);
    } catch (cause) {
      error = describe(cause);
    }
  }
  async function saveCollectionModal(payload: {
    tag: string;
    name: string;
    colour: string;
    description: string;
    overview_note_id: string | null;
    hide_prefix: string;
  }) {
    if (!collectionModal) return;
    collectionModalBusy = true;
    collectionModalError = '';
    try {
      if (collectionModal.mode === 'create') {
        const created = await rpc<Collection>({
          method: 'create_collection',
          params: payload,
        });
        collections = [...collections, created];
        collectionModal = null;
        openCollection(created.id);
      } else if (
        collectionModal.mode === 'edit' &&
        collectionModal.collection
      ) {
        const updated = await rpc<Collection>({
          method: 'update_collection',
          params: {
            id: collectionModal.collection.id,
            name: payload.name,
            colour: payload.colour,
            description: payload.description,
            overview_note_id: payload.overview_note_id,
            hide_prefix: payload.hide_prefix,
          },
        });
        collections = collections.map((c) =>
          c.id === updated.id ? updated : c,
        );
        collectionModal = null;
      }
    } catch (cause) {
      collectionModalError = describe(cause);
    } finally {
      collectionModalBusy = false;
    }
  }
  async function shareCollectionModal(username: string, role: string) {
    if (!collectionModal?.collection) return false;
    collectionModalBusy = true;
    collectionModalError = '';
    try {
      const updated = await rpc<Collection>({
        method: 'share_collection',
        params: { id: collectionModal.collection.id, username, role },
      });
      collections = collections.map((c) => (c.id === updated.id ? updated : c));
      collectionModal = { ...collectionModal, collection: updated };
      return true;
    } catch (cause) {
      collectionModalError = describe(cause);
      return false;
    } finally {
      collectionModalBusy = false;
    }
  }
  async function unshareCollectionModal(username: string) {
    if (!collectionModal?.collection) return;
    collectionModalBusy = true;
    collectionModalError = '';
    try {
      const updated = await rpc<Collection>({
        method: 'unshare_collection',
        params: { id: collectionModal.collection.id, username },
      });
      collections = collections.map((c) => (c.id === updated.id ? updated : c));
      collectionModal = { ...collectionModal, collection: updated };
    } catch (cause) {
      collectionModalError = describe(cause);
    } finally {
      collectionModalBusy = false;
    }
  }
  /** The collection's sheet has asked first, as the web's does. */
  async function deleteCollectionAction(coll: Collection) {
    try {
      await rpc({ method: 'delete_collection', params: { id: coll.id } });
      collections = collections.filter((c) => c.id !== coll.id);
      if (activeCollectionId === coll.id) {
        activeCollectionId = null;
        showTags = true;
        showInbox = false;
      }
    } catch (cause) {
      error = describe(cause);
    }
  }
  /** Archive a collection, or bring it back. Archiving goes to Tags, where
   * archived collections still are, as on the web. */
  async function archiveCollectionAction(coll: Collection, archived: boolean) {
    try {
      const updated = await rpc<Collection>({
        method: 'update_collection',
        params: { id: coll.id, is_archived: archived },
      });
      collections = collections.map((c) => (c.id === updated.id ? updated : c));
      if (archived && activeCollectionId === coll.id) openTags();
    } catch (cause) {
      error = describe(cause);
    }
  }
  async function open(entry: Entry, focus = false) {
    if (entry.kind === 'attachment') return void openFile(entry);
    flushSave();
    if (!note && !file) leftAt = scrollY;
    const from = note?.path;
    menu = false;
    tagging = false;
    renaming = false;
    sharing = false;
    settings = false;
    account = false;
    file = null;
    focusEditor = focus;
    drawer = false;
    if (!conflictPaths.has(entry.path)) tab = tabOf(entry);
    const own = session;
    const operation = ++opening;
    loading = true;
    error = '';
    switcher = false;
    try {
      const draft = drafts[entry.path];
      const next =
        draft?.note ??
        (await rpc<Note>({
          method: 'read_note',
          params: { path: entry.path },
        }));
      if (own !== session || operation !== opening) return;
      note = next;
      buffer = draft?.buffer ?? next.content;
      mode = entry.kind === 'list' ? 'list' : 'source';
      listTags = [];
      listTagDraft = '';
      if (entry.kind === 'list') {
        rpc<FileTags>({ method: 'file_tags', params: { path: entry.path } })
          .then((res) => {
            if (own === session && note?.path === entry.path)
              listTags = res.tags;
          })
          .catch(() => {});
      }
      remoteChanged = Boolean(draft);
      backlinks = [];
      if (from !== entry.path) {
        await tick();
        scrollTo(0, 0);
      }
      await refresh();
      await getBacklinks(entry.path);
    } catch (cause) {
      if (own === session && operation === opening) error = describe(cause);
    } finally {
      if (operation === opening) loading = false;
    }
  }
  /** A home tile: today's note is made, empty, the first time it's opened. */
  async function openTile(tile: Tile) {
    if (tile.entry) return await open(tile.entry);
    const path = todayPath(new Date());
    error = '';
    try {
      await deletion.flush();
      await rpc<Note>({
        method: 'write_note',
        params: { path, content: '', if_hash: null },
      });
      await refresh();
      const made = entries.find((entry) => entry.path === path);
      if (made) await open(made, true);
    } catch (cause) {
      error = describe(cause);
    }
  }
  async function setPins(next: string[]) {
    error = '';
    try {
      homePins = await rpc<string[]>({
        method: 'set_home_pins',
        params: { pins: next },
      });
      syncState = requested(syncState);
    } catch (cause) {
      error = describe(cause);
    }
  }
  async function reload() {
    if (!note) return;
    if (
      dirty &&
      !confirm('Discard this unsaved buffer and re-read the daemon version?')
    )
      return;
    const entry = entries.find((value) => value.path === note?.path);
    if (entry) {
      delete drafts[entry.path];
      delete failed[entry.path];
      await open(entry);
    }
  }
  // Notes and lists save themselves: a list change straight away, typing
  // after a pause, and everything when the note is left or the app hidden.
  // Unsaved text lives in drafts until the daemon has it, written one at a
  // time from the hash it was opened at, so nothing is overwritten unseen:
  // a stale hash is the daemon's conflict, and the text stays here.
  let saveTimer: ReturnType<typeof setTimeout> | undefined;
  // Paths whose last save failed, and why; edited again, they try again.
  let failed = $state<Record<string, string>>({});
  const saveProblem = $derived(note ? (failed[note.path] ?? '') : '');
  const failedElsewhere = $derived(
    Object.keys(failed).filter((path) => path !== note?.path).length,
  );
  function scheduleSave(delay: number) {
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(() => void save(), delay);
  }
  /** Save what's unsaved now: leaving a note, Ctrl+S, the app going away. */
  function flushSave() {
    if (saveTimer) clearTimeout(saveTimer);
    if (Object.keys(drafts).length) void save();
  }
  function retrySave() {
    failed = {};
    void save();
  }
  async function writeDraft(path: string) {
    const draft = drafts[path];
    if (!draft || draft.note.readonly) return;
    const own = session;
    const content = draft.buffer;
    const entry = entries.find((e) => e.path === path);
    if (entry?.role === 'owner' && entry.kind === 'note') {
      const oldTags = extractNoteTags(draft.note.content);
      const newTags = extractNoteTags(content);
      const triggered = newlySharedCollections(collections, oldTags, newTags);
      const confirmKey = `${path}::${triggered.map((c) => c.id).join(',')}`;
      if (triggered.length && !confirmedShareSaves.has(confirmKey)) {
        const itemTitle =
          entry.title || path.split('/').at(-1)!.replace(/\.md$/, '');
        shareWarning = {
          itemTitle,
          itemKind: 'note',
          collections: triggered,
          oncancel: () => {
            shareWarning = null;
            if (note?.path === path) buffer = draft.note.content;
            delete drafts[path];
          },
          onconfirm: () => {
            shareWarning = null;
            confirmedShareSaves.add(confirmKey);
            void save();
          },
        };
        return;
      }
    }
    written[path] = content;
    try {
      const saved = await rpc<Note>({
        method: 'write_note',
        params: { path, content, if_hash: draft.note.hash },
      });
      if (own !== session) return;
      const latest = drafts[path];
      if (!latest || latest.buffer === content) delete drafts[path];
      else drafts[path] = { note: saved, buffer: latest.buffer };
      if (note?.path === path) {
        note = saved;
        remoteChanged = false;
      }
      delete failed[path];
    } catch (cause) {
      if (own !== session) return;
      failed[path] = describe(cause);
    }
  }
  // One round of saves at a time; `await save()` waits for a round already
  // running and the one after it, for what was typed meanwhile.
  const saver = serialRunner(async () => {
    // The open note first, then whatever was left behind.
    const paths = [
      ...new Set([note?.path ?? '', ...Object.keys(drafts)]),
    ].filter((path) => drafts[path] && !(path in failed));
    for (const path of paths) await writeDraft(path);
  });
  /** The daemon says the file changed, and that refreshes the rest. */
  function save(): Promise<void> {
    saving = true;
    return saver.run().finally(() => {
      if (!saver.busy) saving = false;
    });
  }
  async function sync() {
    error = '';
    try {
      await rpc({ method: 'sync_now' });
      syncState = requested(syncState);
      await refresh();
    } catch (cause) {
      error = describe(cause);
    }
  }
  async function reloadClean(path: string) {
    if (note?.path !== path) return;
    const own = session;
    const previous = note.hash;
    try {
      const latest = await rpc<Note>({ method: 'read_note', params: { path } });
      if (own !== session || note?.path !== path) return;
      // Nothing new, or our own save coming back: quicker edits than saves
      // mean the text here is already ahead of it.
      if (latest.hash === note.hash || latest.content === written[path]) return;
      if (!dirty && note.hash === previous) {
        note = latest;
        buffer = latest.content;
        remoteChanged = false;
      } else if (note?.path === path) remoteChanged = true;
    } catch (cause) {
      if (own === session) {
        remoteChanged = true;
        error = describe(cause);
      }
    }
  }
  function event(message: DaemonEvent) {
    if (message.type === 'sync_status') {
      syncState = reported(syncState, message.state);
      // Why it paused lives with the embedded engine; ask it, through the
      // app, not the network. A sync from another daemon has no answer.
      if (
        syncState === 'paused' &&
        embedded &&
        embedded.vault === connectedVault
      )
        void embeddedInfo().then((info) => {
          if (info) embedded = info;
        });
    }
    if (message.type === 'file_changed' || message.type === 'conflict') {
      filesStale = true;
      void reloadClean(message.path);
    }
    if (message.type === 'lagged') filesStale = true;
    // Syncing and queued change no file or count: only a sync ending does.
    if (
      message.type === 'sync_status' &&
      message.state !== 'idle' &&
      message.state !== 'paused'
    )
      return;
    if (refreshTimer) clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => {
      void refresh(false)
        .then(() => (note ? getBacklinks(note.path) : undefined))
        .catch((cause) => {
          error = describe(cause);
        });
    }, 120);
  }
  async function connect() {
    if (
      dirtyCount &&
      !confirm('Changing vaults clears unsaved buffers. Continue?')
    )
      return;
    void deletion.flush();
    const own = ++session;
    opening++;
    cancel();
    if (refreshTimer) clearTimeout(refreshTimer);
    connection = 'connecting';
    error = '';
    note = null;
    buffer = '';
    drafts = {};
    entries = [];
    backlinks = [];
    conflicts = [];
    status = { cursor: 0, files: 0, queued: 0, conflicts: 0, metadata_only: 0 };
    saving = false;
    saver.reset();
    syncState = 'idle';
    connectedVault = vault.trim();
    try {
      await refresh();
      if (own !== session) return;
      const subscription = await subscribe(connectedVault, (message) => {
        if (own === session) event(message);
      });
      if (own !== session) {
        subscription();
        return;
      }
      cancel = subscription;
      connection = 'online';
      const policy = await rpc<string[] | null>({ method: 'get_folders' });
      allFolders = policy === null;
      picks = (policy ?? []).join('\n');
      if (demo && entries[0] && innerWidth >= 1000) await open(entries[0]);
    } catch (cause) {
      if (own === session) error = describe(cause);
    } finally {
      if (own === session && connection === 'connecting')
        connection = 'offline';
    }
  }
  async function applyFolders() {
    error = '';
    try {
      await rpc({
        method: 'set_folders',
        params: {
          folders: allFolders
            ? null
            : picks
                .split('\n')
                .map((line) => line.trim())
                .filter(Boolean),
        },
      });
      foldersSaved = true;
      syncState = requested(syncState);
      await refresh();
    } catch (cause) {
      error = describe(cause);
    }
  }
  function closeAccountOnOutsideClick(event: MouseEvent) {
    if (!account) return;
    const target = event.target as Element | null;
    if (!target?.closest('.frame-account-menu')) account = false;
  }
  function shortcut(event: KeyboardEvent) {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      if (switcher) switcher = false;
      else find();
    }
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
      event.preventDefault();
      flushSave();
    }
    if (event.key === 'Escape') {
      if (account) {
        account = false;
        return;
      }
      if (panel && !switcher) panel = false;
      if (!note && !switcher) query = '';
      switcher = false;
      drawer = false;
    }
  }
  function paletteKey(event: KeyboardEvent) {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!hits.length) return;
      const step = event.key === 'ArrowDown' ? 1 : -1;
      highlighted = (highlighted + step + hits.length) % hits.length;
    } else if (event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      const hit = hits[highlighted];
      if (hit) void open(hit, true);
    }
  }
  $effect(() => {
    // New results start from the top match.
    void hits;
    highlighted = 0;
  });
  // The tray's Quit asks here first while notes are unsaved.
  $effect(() => setUnsaved(dirtyCount));
  function beforeUnload(event: BeforeUnloadEvent) {
    if (dirtyCount) {
      event.preventDefault();
      event.returnValue = '';
    }
  }
  $effect(() => {
    const text = query;
    // The switcher, or the home screen's results view. Nothing typed asks
    // for every file, so the view can list and filter them.
    const active = switcher || viewing;
    const own = session;
    void entries; // a sync or a save changes what's found
    if (!active) return;
    const timer = setTimeout(
      () => {
        void rpc<SearchHit[]>({
          method: 'search',
          params: { query: text.trim() ? ftsQuery(text) : '' },
        })
          .then((results) => {
            if (own === session && query === text) found = results;
          })
          .catch((cause) => {
            error = describe(cause);
          });
      },
      text.trim() ? 120 : 0,
    );
    return () => clearTimeout(timer);
  });
  // A function, so a check after an await re-reads it.
  const online = () => connection === 'online';
  const pause = (ms: number) => new Promise((done) => setTimeout(done, ms));
  async function connectEmbedded() {
    // The first sync after sign-in downloads every note, and calls wait behind
    // it, so keep trying while the engine runs instead of failing.
    starting = 'Starting sync…';
    for (let attempt = 0; attempt < 120 && !online(); attempt++) {
      const info = await embeddedInfo();
      if (!info) break;
      embedded = info;
      if (!info.running && attempt > 0) {
        error = info.problem ?? 'The sync engine stopped.';
        break;
      }
      vault = info.vault;
      await connect();
      if (online()) break;
      error = '';
      starting = 'Downloading your notes…';
      await pause(2000);
    }
    starting = '';
  }
  async function signIn() {
    error = '';
    login = null;
    try {
      if (!embedded?.mobile) {
        embedded = await embeddedSetFolder(folder);
        folder = embedded.vault;
        // Already signed in there, by this app or `vj login`.
        if (embedded.signed_in) return void connectEmbedded();
      }
      await embeddedLogin(server, deviceName, (step) => {
        login = step;
        if (step.step === 'done') void connectEmbedded();
        if (step.step === 'failed') error = step.message;
      });
    } catch (cause) {
      error = describe(cause);
    }
  }
  onMount(() => {
    // Light, Dark or Auto, as chosen in the account menu.
    const device = matchMedia('(prefers-color-scheme: dark)');
    const metas = () =>
      document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]');
    theme = readTheme(localStorage);
    applyTheme(document.documentElement, metas(), theme, device.matches);
    device.addEventListener('change', () =>
      applyTheme(document.documentElement, metas(), theme, device.matches),
    );
    demo = !native();
    if (demo) void connect();
    else
      void embeddedInfo().then((info) => {
        embedded = info;
        signingIn = !!info;
        folder = info?.vault ?? '';
        if (info && !info.mobile) deviceName = 'computer';
        if (info?.signed_in) void connectEmbedded();
      });
    // A phone can stop a hidden app at any time: save before it does.
    const hidden = () => {
      if (document.visibilityState !== 'hidden') return;
      flushSave();
      void deletion.flush();
    };
    document.addEventListener('visibilitychange', hidden);
    window.addEventListener('pagehide', flushSave);
    const unlisten = onQuitRequested((unsaved) => {
      const notes =
        unsaved === 1 ? '1 unsaved note' : `${unsaved} unsaved notes`;
      if (confirm(`Quit vJournal? ${notes} will be lost.`)) quitApp();
    });
    // Swipe a sheet down to close it: the dialogs that rise from the bottom
    // (not Find a note, which drops from the top), and Browse.
    const stopSwipe = swipeSheetsClosed([
      {
        find: (target) =>
          target.closest<HTMLElement>('dialog.sheet[open]:not(.top)'),
        // As Escape does: each dialog's oncancel closes it.
        close: (sheet) => sheet.dispatchEvent(new Event('cancel')),
      },
      {
        find: (target) =>
          drawer ? target.closest<HTMLElement>('.frame-sidebar') : null,
        close: () => (drawer = false),
      },
    ]);
    return () => {
      stopSwipe();
      void unlisten.then((stop) => stop());
      document.removeEventListener('visibilitychange', hidden);
      window.removeEventListener('pagehide', flushSave);
      if (saveTimer) clearTimeout(saveTimer);
      session++;
      opening++;
      cancel();
      if (refreshTimer) clearTimeout(refreshTimer);
    };
  });
</script>

<svelte:head
  ><title>vJournal</title><meta
    name="description"
    content="Local-first notes. Ordinary files."
  /></svelte:head
>
<svelte:window
  onkeydown={shortcut}
  onclick={closeAccountOnOutsideClick}
  onbeforeunload={beforeUnload}
/>

{#snippet hills()}
  <svg
    class="hills"
    viewBox="0 0 390 300"
    preserveAspectRatio="none"
    aria-hidden="true"
  >
    <path
      class="h1"
      d="M0 120 C70 80 130 96 190 118 C250 140 320 104 390 88 L390 300 L0 300 Z"
    />
    <path
      class="h2"
      d="M0 170 C80 140 150 150 220 172 C290 194 340 160 390 150 L390 300 L0 300 Z"
    />
    <path
      class="h3"
      d="M0 222 C90 200 170 206 240 224 C300 240 350 222 390 214 L390 300 L0 300 Z"
    />
  </svg>
{/snippet}

{#snippet results()}
  {#if hits.length}<div class="card results">
      {#each hits as hit, index (hit.id)}<button
          class="row-link"
          class:highlighted={index === highlighted}
          onclick={() => void open(hit, true)}
          onmouseenter={() => (highlighted = index)}
          ><span class="badge {hit.kind === 'list' ? 'list' : ''}"
            ><Icon
              name={hit.kind === 'list' ? 'list' : 'note'}
              size="sm"
            /></span
          ><span class="text"
            ><span class="title">{hit.title || hit.path}</span><span
              class="meta">{hit.path}</span
            ></span
          >{#if !hit.local}<span class="end" title="Downloads when opened"
              ><Icon name="cloud" size="sm" /></span
            >{/if}</button
        >{/each}
    </div>{:else}<p class="empty">No matching notes.</p>{/if}
{/snippet}

{#snippet chips<T extends string>(
  label: string,
  choices: [T, string][],
  value: T,
  pick: (next: T) => void,
)}
  <div class="group" role="radiogroup" aria-label={label}>
    {#each choices as [choice, text] (choice)}<button
        class="chip pick"
        role="radio"
        aria-checked={value === choice}
        onclick={() => pick(choice)}>{text}</button
      >{/each}
  </div>
{/snippet}

{#snippet resultsView()}
  {@const typed = !!query.trim()}
  {@const narrowed =
    typed || !!filters.kind || !!filters.tag || !!filters.changed}
  <section class="section search-results" aria-label="Search results">
    <div class="filters">
      {@render chips(
        'Type',
        KINDS,
        filters.kind,
        (kind) => (filters.kind = kind),
      )}
      {#if tagsFound.length || filters.tag}<label
          class="chip pick select"
          class:on={!!filters.tag}
          ><span class="visually-hidden">Tag</span><select
            bind:value={filters.tag}
            ><option value="">Any tag</option
            >{#each filters.tag && !tagsFound.includes(filters.tag) ? [filters.tag, ...tagsFound] : tagsFound as tag (tag)}<option
                value={tag}>#{tag}</option
              >{/each}</select
          ><Icon name="chevron-down" size="sm" /></label
        >{/if}
      {@render chips(
        'Changed',
        CHANGES,
        filters.changed,
        (changed) => (filters.changed = changed),
      )}
      {#if typed}{@render chips(
          'Sort',
          SORTS,
          filters.sort,
          (sort) => (filters.sort = sort),
        )}{/if}
      {#if filters.shared}<button
          class="chip copper"
          aria-label="Search everywhere"
          onclick={() => (filters.shared = false)}
          >Shared <Icon name="close" size="sm" /></button
        >{/if}
    </div>
    {#if rows.length}
      <span class="label"
        >{narrowed || filters.shared
          ? `${rows.length} result${rows.length === 1 ? '' : 's'}`
          : 'Recently changed'}</span
      >
      <div class="card">
        {#each rows as row, index (row.entry.id)}<button
            class="row-link"
            class:highlighted={typed && index === highlighted}
            onclick={() => void open(row.entry)}
            ><span class="badge {row.entry.kind === 'list' ? 'list' : ''}"
              ><Icon name={kindIcon(row.entry)} size="sm" /></span
            ><span class="text"
              ><span class="title"
                >{row.entry.title || row.entry.path.split('/').at(-1)}</span
              ><span class="meta">{metaLine(row, Date.now())}</span
              >{#if row.snippet}<span class="snippet"
                  >{#each snippetParts(row.snippet) as part, i (i)}{#if part.mark}<mark
                        >{part.text}</mark
                      >{:else}{part.text}{/if}{/each}</span
                >{/if}</span
            >{#if !row.entry.local}<span
                class="end"
                title="Downloads when opened"
                ><Icon name="cloud" size="sm" /></span
              >{/if}</button
          >{/each}
      </div>
    {:else}<p class="empty">
        Nothing matches{typed ? ` “${query.trim()}”` : ''}. Try fewer words{narrowed
          ? ', or remove a filter'
          : ''}.
      </p>{/if}
  </section>
{/snippet}

{#snippet placeRow(entry: Entry, meta: string)}<button
    class="row-link"
    onclick={() => void open(entry)}
    ><span class="badge" class:list={entry.kind === 'list'}
      ><Icon name={kindIcon(entry)} size="sm" /></span
    ><span class="text"
      ><span class="title"
        >{entry.kind === 'attachment'
          ? entry.path.split('/').at(-1)
          : entryTitle(entry)}</span
      >{#if meta}<span class="meta">{meta}</span>{/if}</span
    >{#if !entry.local}<span class="end" title="Downloads when opened"
        ><Icon name="cloud" size="sm" /></span
      >{:else if entry.kind === 'list'}<span class="end"
        ><Icon name="chevron" size="sm" /></span
      >{/if}</button
  >{/snippet}

<!-- The web's Notes and Lists pages (templates/web/notes.html, lists.html). -->
{#snippet placePageView()}
  {@const lists = place === 'lists'}
  <main class="main">
    <div class="topbar">
      <h1 class="title tab">{lists ? 'Lists' : 'Notes'}</h1>
      <button
        class="round"
        aria-label={lists ? 'New list' : 'New note'}
        onclick={() => {
          newName = '';
          creating = lists ? 'list' : 'note';
        }}><Icon name="plus" /></button
      >
    </div>
    {@render messages()}
    {#if lists}
      {@const own = placeRows.filter(
        (e) => e.role === 'owner' || e.revision === 0,
      )}
      {@const theirs = placeRows.filter((e) => !own.includes(e))}
      {#if own.length}<div class="section" style="margin-top:4px">
          <div class="card">
            {#each own as entry (entry.id)}{@render placeRow(entry, '')}{/each}
          </div>
        </div>{:else if !theirs.length}<p class="empty">
          No lists yet. Start one: groceries, packing, chores.
        </p>{/if}
      {#if theirs.length}<div class="section">
          <span class="label">Shared with you</span>
          <div class="card">
            {#each theirs as entry (entry.id)}{@render placeRow(
                entry,
                `${entry.path.split('/')[1]}'s${entry.role === 'read' ? ' · read-only' : ''}`,
              )}{/each}
          </div>
        </div>{/if}
    {:else}
      <form
        class="searchbox compact"
        role="search"
        style="margin:4px 0 8px"
        onsubmit={(event) => {
          event.preventDefault();
          searchFor(placeSearch);
        }}
      >
        <Icon name="search" size="sm" /><input
          type="search"
          bind:value={placeSearch}
          placeholder="Search notes"
          aria-label="Search notes"
          autocomplete="off"
          enterkeyhint="search"
        />
      </form>
      <div class="row" style="flex-wrap:wrap;margin:0 0 6px">
        <button class="btn quiet" onclick={openToday}
          ><Icon name="calendar" />Today</button
        ><button class="btn quiet" onclick={openTags}
          ><Icon name="hash" />Tags</button
        >
      </div>
      {#if placeRows.length}<div class="section">
          <span class="label"
            >Recently changed{placeRows.length > PLACE_PAGE
              ? ` · ${placeRows.length}`
              : ''}</span
          >
          <div class="card">
            {#each placeRows.slice((placePage - 1) * PLACE_PAGE, placePage * PLACE_PAGE) as entry (entry.id)}{@render placeRow(
                entry,
                entry.modified_at
                  ? `Edited ${changedMid(entry.modified_at, Date.now())}`
                  : '',
              )}{/each}
          </div>
        </div>
        {#if placeRows.length > PLACE_PAGE}<div
            class="row"
            style="justify-content:space-between;margin-top:8px"
          >
            {#if placePage > 1}<button
                class="btn quiet"
                onclick={() => {
                  placePage--;
                  scrollTo(0, 0);
                }}>Newer</button
              >{:else}<span></span>{/if}
            {#if placePage * PLACE_PAGE < placeRows.length}<button
                class="btn quiet"
                onclick={() => {
                  placePage++;
                  scrollTo(0, 0);
                }}>Older</button
              >{/if}
          </div>{/if}
      {:else}<p class="empty">
          No notes yet. Start today's note or write something.
        </p>{/if}
    {/if}
  </main>
{/snippet}

{#snippet collectionCrumbs(withAdd = false)}
  {#if filingCrumbs.length || (withAdd && filingEntry?.role === 'owner' && ownCollections.length)}
    <nav class="coll-crumbs" aria-label="Collections">
      {#each filingCrumbs as cc (cc.collection.id)}
        <button
          type="button"
          class="coll-crumb"
          onclick={() => openCollection(cc.collection.id, cc.sectionKey)}
        >
          <span
            class="coll-dot"
            data-colour={cc.collection.colour}
            aria-hidden="true"
          ></span>
          <span>{cc.collection.name}</span>
          {#if cc.section}
            <span class="coll-crumb-sep">&rsaquo;</span>
            <span>{cc.section}</span>
          {/if}
        </button>
      {/each}
      {#if withAdd && filingEntry?.role === 'owner' && ownCollections.length}
        <button type="button" class="coll-crumb" onclick={openFiling}
          ><Icon name="plus" size="sm" /><span
            >{filingCrumbs.some((c) => c.collection.role === 'owner')
              ? 'Collections'
              : 'Add to collection'}</span
          ></button
        >
      {/if}
    </nav>
  {/if}
{/snippet}

{#snippet messages()}
  {#if error}<div class="messages" role="alert">
      <p class="error">
        <span>{error}</span><button
          aria-label="Dismiss"
          onclick={() => (error = '')}><Icon name="close" size="sm" /></button
        >
      </p>
    </div>{/if}
{/snippet}

{#if connection !== 'online'}
  <div class="scene">
    {@render hills()}
    <main class="solo">
      <div class="solo-card">
        <h1 class="wordmark"><img src={logo} alt="" />vJournal</h1>
        {@render messages()}
        {#if signingIn || starting}
          {#if starting}
            <div class="card solo-body">
              <p class="starting">
                <span class="live-dot busy"></span>{starting}
              </p>
              <p class="muted">
                The first sync downloads every note. It can take a minute.
              </p>
            </div>
          {:else if login?.step === 'code'}
            <div class="card solo-body">
              <p>
                Approve this {embedded?.mobile ? 'phone' : 'computer'} on vJournal.
                The page should have opened. If not, go to
                <strong>{login.verification_uri}</strong> and enter:
              </p>
              <p class="user-code">{login.user_code}</p>
              <p class="muted starting">
                <span class="live-dot busy"></span>Waiting for approval…
              </p>
            </div>
          {:else}
            <form
              class="card solo-body"
              onsubmit={(event) => {
                event.preventDefault();
                void signIn();
              }}
            >
              <p class="muted">
                Sign in to keep your notes on this {embedded?.mobile
                  ? 'phone'
                  : 'computer'}. Your password and tokens never enter this
                window.{#if !embedded?.mobile}
                  Syncing carries on from the tray when the window is closed.{/if}
              </p>
              <label class="field"
                ><span>vJournal address</span><input
                  type="url"
                  bind:value={server}
                  inputmode="url"
                  autocapitalize="off"
                  required
                /></label
              ><label class="field"
                ><span>Name this device</span><input
                  type="text"
                  bind:value={deviceName}
                  maxlength="100"
                  required
                /></label
              >{#if !embedded?.mobile}<label class="field"
                  ><span>Folder to sync</span><input
                    type="text"
                    bind:value={folder}
                    autocapitalize="off"
                    spellcheck="false"
                    required
                  /><small class="muted"
                    >A folder already set up with <code>vj login</code> opens without
                    signing in.</small
                  ></label
                >{/if}<button class="btn wide">Sign in</button>
            </form>
            {#if !embedded?.mobile}<button
                class="linkish"
                onclick={() => (signingIn = false)}
                >Use a running <code>vj sync --daemon</code> instead</button
              >{/if}
          {/if}
        {:else}
          <form
            class="card solo-body"
            onsubmit={(event) => {
              event.preventDefault();
              void connect();
            }}
          >
            <p class="muted">
              {demo
                ? 'A demo vault that lives in this page. Nothing is saved.'
                : 'Connect to a running vJournal daemon. No account credentials enter this window.'}
            </p>
            {#if !demo}<label class="field"
                ><span>Vault folder on this computer</span><input
                  type="text"
                  bind:value={vault}
                  placeholder="/home/you/vJournal"
                  required
                /></label
              >{/if}<button
              class="btn wide"
              disabled={connection === 'connecting'}
              >{connection === 'connecting'
                ? 'Connecting…'
                : demo
                  ? 'Open the demo vault'
                  : 'Connect'}</button
            >
            {#if !demo}<code class="hint"
                >vj --vault /path/to/vJournal sync --daemon</code
              >{/if}
          </form>
          {#if embedded}<button
              class="linkish"
              onclick={() => {
                if (embedded?.signed_in) void connectEmbedded();
                else signingIn = true;
              }}
              >{embedded.signed_in
                ? 'Open the vault synced by this app'
                : 'Sign in here instead'}</button
            >{/if}
        {/if}
      </div>
    </main>
  </div>
{:else}
  <div class="app panelled frame" class:has-bar={!note}>
    <!-- The sidebar (packages/theme/frame.css): beside the page from 900px,
         the Browse sheet below that. The web app has the same slots. -->
    <nav class="frame-sidebar" id="sidebar" aria-label="vJournal">
      <div class="frame-handle"></div>
      <div class="frame-brand">
        <button class="brand" onclick={home}
          ><img src={logo} alt="" />vJournal</button
        ><button
          class="round ghost frame-phone-only"
          aria-label="Close"
          onclick={() => (drawer = false)}><Icon name="close" /></button
        >
      </div>
      <div class="frame-sidebar-scroll">
        <form
          class="frame-search"
          role="search"
          onsubmit={(event) => {
            event.preventDefault();
            searchFor(sidebarQuery);
          }}
        >
          <Icon name="search" size="sm" /><input
            type="search"
            bind:value={sidebarQuery}
            aria-label="Search notes and lists"
            placeholder="Search notes and lists"
            autocomplete="off"
            enterkeyhint="search"
          />
        </form>
        <div class="frame-places">
          <button
            class="frame-link"
            aria-current={!note &&
            !file &&
            !conflictOnly &&
            !browse &&
            !settings &&
            !activeCollection &&
            !showTags &&
            !showInbox
              ? 'page'
              : undefined}
            onclick={() => {
              conflictOnly = false;
              home();
            }}
            ><Icon name="home" size="sm" /><span class="name">Home</span
            ></button
          >
          <button class="frame-link" onclick={openToday}
            ><Icon name="calendar" size="sm" /><span class="name">Today</span
            ></button
          >
          <button
            class="frame-link"
            aria-current={browse === 'notes' && !note && !settings
              ? 'page'
              : undefined}
            onclick={() => browseTab('notes')}
            ><Icon name="note" size="sm" /><span class="name">Notes</span
            ></button
          >
          <button
            class="frame-link"
            aria-current={browse === 'lists' && !note && !settings
              ? 'page'
              : undefined}
            onclick={() => browseTab('lists')}
            ><Icon name="list" size="sm" /><span class="name">Lists</span
            ></button
          >
          <button
            class="frame-link"
            aria-current={showTags && !note && !file && !settings
              ? 'page'
              : undefined}
            onclick={openTags}
            ><Icon name="hash" size="sm" /><span class="name">Tags</span
            ></button
          >
          {#if conflicts.length || conflictOnly}<button
              class="frame-link"
              aria-current={conflictOnly ? 'page' : undefined}
              onclick={() => (conflictOnly = !conflictOnly)}
              ><Icon name="alert" size="sm" tone="copper" /><span class="name"
                >Conflicts</span
              ><span class="frame-count">{conflicts.length}</span></button
            >{/if}
        </div>
        {#if !conflictOnly}
          <details class="frame-section" open>
            <summary>Collections</summary>
            {#if hasOwnCollection}
              <button
                class="frame-link"
                aria-current={showInbox && !note && !file && !settings
                  ? 'page'
                  : undefined}
                onclick={openInbox}
                ><Icon name="inbox" size="sm" /><span class="name">Inbox</span
                >{#if inboxItems.length}<span class="frame-count"
                    >{inboxItems.length}</span
                  >{/if}</button
              >
            {/if}
            {#each activeCollections as coll (coll.id)}
              {@const cnt = collectionItemCount(coll, entries, hitsById)}
              <button
                class="frame-link"
                aria-current={activeCollectionId === coll.id &&
                !note &&
                !file &&
                !settings
                  ? 'page'
                  : undefined}
                onclick={() => openCollection(coll.id)}
              >
                <span
                  class="frame-dot"
                  data-colour={coll.colour}
                  aria-hidden="true"
                ></span>
                <span class="name">{coll.name}</span>
                {#if coll.role !== 'owner'}<span class="frame-meta"
                    >{coll.owner}</span
                  >{/if}
                {#if cnt}<span class="frame-count">{cnt}</span>{/if}
              </button>
            {/each}
            <button
              class="frame-link frame-add"
              onclick={() => {
                collectionModalError = '';
                collectionModal = { mode: 'create', tag: '' };
                drawer = false;
              }}
              ><Icon name="plus" size="sm" /><span class="name"
                >New collection</span
              ></button
            >
          </details>
        {/if}
        {#if conflictOnly}
          <div class="frame-section">
            <span class="label">Conflict copies</span>
            <Tree
              tree={conflictTree}
              selected={note?.path ?? ''}
              expand
              onopen={(entry) => void open(entry)}
            />
          </div>
        {:else}
          {#if sidebarPins.length}<details class="frame-section" open>
              <summary>Pinned</summary>
              {#each sidebarPins as tile (tile.key)}<button
                  class="frame-link"
                  aria-current={note?.path === tile.entry?.path
                    ? 'page'
                    : undefined}
                  onclick={() => void openTile(tile)}
                  ><Icon
                    name={tile.kind}
                    size="sm"
                    tone={tile.kind === 'list' ? 'teal' : undefined}
                  /><span class="name">{tile.title}</span></button
                >{/each}
            </details>{/if}
          <details class="frame-section" open>
            <summary>Recent</summary>
            {#if !recent.files.length}<p class="muted empty-tab">
                Nothing yet.
              </p>{/if}
            <Tree
              tree={recent}
              selected={note?.path ?? ''}
              onopen={(entry) => void open(entry)}
            />
            {#if recentHasMore}<button
                class="frame-link frame-add"
                onclick={() => searchFor('')}>Show more</button
              >{/if}
            <button
              class="frame-link frame-add"
              onclick={() => {
                drawer = false;
                error = '';
                creating = 'list';
              }}
              ><Icon name="plus" size="sm" /><span class="name">New list</span
              ></button
            >
          </details>
          <details class="frame-section" open>
            <summary>Shared</summary>
            {#if !sharedTree.children.length && !sharedTree.files.length}<p
                class="muted empty-tab"
              >
                Nothing's shared with you yet.
              </p>{/if}
            <Tree
              tree={sharedTree}
              selected={note?.path ?? ''}
              onopen={(entry) => void open(entry)}
            />
          </details>
        {/if}
      </div>
      <div class="frame-account">
        <div class="frame-account-menu" class:frame-popover-open={account}>
          <div class="frame-popover" role="menu" aria-label="Sync and settings">
            <div class="frame-popover-head">
              <div class="frame-popover-name">
                {demo
                  ? 'Browser demo'
                  : connectedVault.split(/[\\/]/).at(-1) || 'Your vault'}
              </div>
              <div class="frame-popover-sub" title={syncInfo.detail}>
                <span class="live-dot {syncInfo.dot}"></span>
                <span
                  >{syncInfo.text} · {status.files}
                  {status.files === 1 ? 'note' : 'notes'}</span
                >
              </div>
            </div>
            <button
              type="button"
              class="frame-popover-item"
              role="menuitem"
              title={syncInfo.detail}
              onclick={() => {
                account = false;
                void sync();
              }}
            >
              <Icon name="refresh" size="sm" />
              <span>Sync now</span>
            </button>
            <button
              type="button"
              class="frame-popover-item"
              class:frame-popover-active={settings}
              role="menuitem"
              onclick={() => openSettings('general')}
            >
              <Icon name="settings" size="sm" />
              <span>Settings</span>
            </button>
            <div class="frame-theme-switch" role="group" aria-label="Theme">
              {#each THEME_CHOICES as choice (choice.id)}<button
                  type="button"
                  aria-pressed={theme === choice.id}
                  onclick={() => chooseTheme(choice.id)}
                >
                  <Icon
                    name={choice.id === 'system'
                      ? 'monitor'
                      : choice.id === 'light'
                        ? 'sun'
                        : 'moon'}
                    size="sm"
                  /><span>{choice.label}</span></button
                >{/each}
            </div>
          </div>
          <button
            type="button"
            class="frame-account-trigger"
            aria-label="Sync and settings"
            aria-haspopup="menu"
            aria-expanded={account}
            title={syncInfo.detail
              ? `${syncInfo.text}: ${syncInfo.detail}`
              : undefined}
            onclick={() => (account = !account)}
            ><span class="live-dot {syncInfo.dot}"></span><span
              class="frame-account-name"
              >{demo
                ? 'Browser demo'
                : connectedVault.split(/[\\/]/).at(-1) || 'Your vault'}</span
            ><Icon name="more-h" size="sm" /></button
          >
        </div>
      </div>
    </nav>
    <div
      class="frame-scrim"
      role="presentation"
      onclick={() => (drawer = false)}
    ></div>
    <div class="stage frame-main" class:writing={note && mode === 'source'}>
      {#if note}
        <NoteBar back={backLabel} {title} onback={closeNote}>
          {#if note.readonly}<span class="chip plain"
              ><Icon name="lock" size="sm" />Read-only</span
            >{:else if saveProblem}<button
              class="chip danger"
              title={saveProblem}
              onclick={retrySave}>Not saved · Retry</button
            >{:else}<span class="save-state" role="status"
              >{#if saving}<span class="save-slow">Saving…</span>{/if}</span
            >{/if}
          <button
            class="bar-button wide-only"
            aria-label="Links and details"
            title="Links and details"
            aria-controls="side-panel"
            aria-expanded={panel}
            onclick={() => (panel = !panel)}><Icon name="panel" /></button
          >
          <button
            class="bar-button"
            bind:this={menuButton}
            aria-label="More: pin, collections, delete"
            title="More"
            aria-haspopup="dialog"
            aria-expanded={menu}
            onclick={() => (menu = true)}><Icon name="more-h" /></button
          >
        </NoteBar>
        <main class="main note-page">
          {@render messages()}
          {#if saveProblem}<div class="notice" role="alert">
              <p>
                <strong>Couldn't save this yet.</strong>
                {saveProblem} Your text is still here.
              </p>
              <div>
                <button class="btn quiet" onclick={retrySave}>Try again</button>
              </div>
            </div>{/if}
          {#if remoteChanged}<div class="notice" role="status">
              <p>
                <strong>This note changed somewhere else.</strong> Your text is still
                here, and it saves from the version it started from, so nothing is
                overwritten without a conflict copy.
              </p>
              <div>
                <button class="btn quiet" onclick={() => void reload()}
                  >Load theirs instead</button
                >
              </div>
            </div>{/if}
          <header class="note-head">
            {@render collectionCrumbs()}
            <!-- The note opens with its title as a heading: don't show it twice. -->
            {#if !opensWithTitle(note.content, title)}<h1>{title}</h1>{/if}
            {#if listTags.length || (current && (!mine || conflictPaths.has(current.path)))}<div
                class="tags"
              >
                {#if current && !mine}<span class="chip plain"
                    ><Icon name="people" size="sm" />{note.path.split('/')[1]}'s {current?.kind ===
                    'list'
                      ? 'list'
                      : 'note'}</span
                  >{/if}
                {#if current && conflictPaths.has(current.path)}<span
                    class="chip danger">Conflict copy</span
                  >{/if}
                {#each listTags as t (t)}<span class="tag-form"
                    ><button
                      type="button"
                      class="tag"
                      onclick={() => showTag(t)}>#{t}</button
                    >{#if !note.readonly}<button
                        type="button"
                        class="tag-x"
                        aria-label="Remove #{t}"
                        onclick={() => void retagList([], [t])}
                        ><Icon name="close" size="sm" /></button
                      >{/if}</span
                  >{/each}
              </div>{/if}
            {#if tagging && current?.kind === 'list' && mode === 'list' && !note.readonly}
              <form
                class="row tag-add"
                onsubmit={(e) => {
                  e.preventDefault();
                  const added = listTagDraft
                    .split(/[\s,]+/)
                    .map((t) => t.replace(/^#/, ''))
                    .filter(Boolean);
                  if (added.length) void retagList(added, []);
                  else tagging = false;
                }}
              >
                <!-- svelte-ignore a11y_autofocus -->
                <input
                  type="text"
                  bind:value={listTagDraft}
                  placeholder="Add a tag, like trip"
                  aria-label="Add a tag"
                  autocomplete="off"
                  autocapitalize="none"
                  spellcheck="false"
                  enterkeyhint="done"
                  autofocus
                  onkeydown={(e) => {
                    if (e.key === 'Escape') tagging = false;
                  }}
                />
                <button class="btn" type="submit">Add</button>
              </form>
            {/if}
            {#if current?.kind === 'list' && mode === 'source'}<p
                class="as-markdown"
              >
                {note.readonly ? 'As Markdown' : 'Editing as Markdown'}
                <button class="chip" onclick={() => (mode = 'list')}
                  >Back to the list</button
                >
              </p>{/if}
          </header>
          {#if loading}<p class="muted" role="status">Opening…</p>{/if}
          {#key note.path}{#if mode === 'list'}<ListView
                value={buffer}
                readonly={note.readonly}
                onchange={edit}
                noteInfo={(item) => itemNoteInfo(note!.path, item)}
                openNote={(item, link) => openItemNote(note!.path, item, link)}
              />{:else}<Editor
                bind:this={editor}
                value={buffer}
                readonly={note.readonly}
                autofocus={focusEditor}
                {entries}
                host={hostFor(note.path)}
                onchange={edit}
                onsave={flushSave}
                onfind={(open) => (finding = open)}
              />{/if}{/key}
          <aside
            class="side-panel"
            class:open={panel}
            id="side-panel"
            aria-label="About this {current?.kind === 'list' ? 'list' : 'note'}"
          >
            <div class="side-panel-head">
              <h2>
                About this {current?.kind === 'list' ? 'list' : 'note'}
              </h2>
              <button
                class="round"
                aria-label="Close"
                onclick={() => (panel = false)}><Icon name="close" /></button
              >
            </div>
            <section class="side-block">
              <span class="label"
                >{backlinks.length
                  ? `Linked from ${backlinks.length} ${backlinks.length === 1 ? 'note' : 'notes'}`
                  : 'Linked from'}</span
              >
              {#if backlinks.length}<div class="card">
                  {#each backlinks as link (link.id)}<button
                      class="row-link backlink"
                      onclick={() => void open(link)}
                      ><span class="text"
                        ><span class="title">{link.title || link.path}</span
                        >{#each contexts[link.id] ?? [] as line, i (i)}<span
                            class="snippet">{line}</span
                          >{/each}</span
                      ></button
                    >{/each}
                </div>{:else}<p class="muted backlinks-empty">
                  No other notes link here.
                </p>{/if}
            </section>
            {#if outgoing.length}<section class="side-block">
                <span class="label">Links to</span>
                <div class="tags">
                  {#each outgoing as link (link.id)}<button
                      class="chip plain"
                      onclick={() => void open(link)}
                      >{link.title || link.path.split('/').at(-1)}</button
                    >{/each}
                </div>
              </section>{/if}
            {#if shares && shares.path === note.path && shares.people.length}<section
                class="side-block"
              >
                <span class="label">Shared with</span>
                <p style="margin:0 4px">{shares.people.join(', ')}</p>
              </section>{/if}
            {#if similar.length}<section class="side-block">
                <span class="label">Like this</span>
                <div class="card">
                  {#each similar as link (link.id)}<button
                      class="row-link"
                      onclick={() => openPath(link.path)}
                      ><span class="badge"><Icon name="note" size="sm" /></span
                      ><span class="text"
                        ><span class="title">{link.title}</span></span
                      ></button
                    >{/each}
                </div>
              </section>{/if}
            {#if noteTags.length}<section class="side-block">
                <span class="label">Tags</span>
                <div class="tags">
                  {#each noteTags as tag (tag)}<button
                      class="tag"
                      onclick={() => showTag(tag)}>#{tag}</button
                    >{/each}
                </div>
              </section>{/if}
            {#if props.length}<section class="side-block">
                <span class="label">Properties</span>
                <dl class="props card">
                  {#each props as [key, value] (key)}<dt>{key}</dt>
                    <dd>{value || '—'}</dd>{/each}
                </dl>
              </section>{/if}
          </aside>
          {#if failedElsewhere}<p class="muted unsaved-elsewhere">
              {failedElsewhere}
              {failedElsewhere === 1 ? 'other note' : 'other notes'} couldn't be saved
              yet.
              <button class="btn quiet" onclick={retrySave}>Try again</button>
            </p>{/if}
        </main>
        {#if menu}{@const kind = current?.kind === 'list' ? 'list' : 'note'}
          <ActionMenu
            label="More"
            anchor={menuButton}
            onclose={() => (menu = false)}
          >
            {#if kind !== 'list' || mode !== 'list'}<button
                class="frame-popover-item"
                onclick={async () => {
                  menu = false;
                  await tick();
                  editor?.find();
                }}
                ><Icon name="search" size="sm" />{note.readonly
                  ? 'Find…'
                  : 'Find and replace…'}</button
              >{/if}
            {#if current && !conflictPaths.has(current.path)}<button
                class="frame-popover-item"
                onclick={() => {
                  menu = false;
                  void setPins(togglePin(homePins, current!.id));
                }}
                ><Icon name="pin" size="sm" />{pinned
                  ? 'Unpin from home'
                  : 'Pin to home'}</button
              >{/if}
            {#if current?.role === 'owner' && ownCollections.length}<button
                class="frame-popover-item"
                onclick={openFiling}
                ><Icon name="folder" size="sm" />Collections…</button
              >{/if}
            {#if kind === 'list' && !note.readonly && mode === 'list'}<button
                class="frame-popover-item"
                onclick={() => {
                  menu = false;
                  tagging = true;
                  scrollTo(0, 0);
                }}><Icon name="hash" size="sm" />Add a tag…</button
              >{/if}
            {#if kind === 'list' ? !note.readonly && mode === 'list' : mine}<button
                class="frame-popover-item"
                onclick={openRename}
                ><Icon name="edit" size="sm" />Rename…</button
              >{/if}
            {#if kind === 'list' && mine}<button
                class="frame-popover-item"
                onclick={openShare}
                ><Icon name="share" size="sm" />Share…</button
              >{/if}
            {#if kind === 'list'}<button
                class="frame-popover-item"
                onclick={() => {
                  menu = false;
                  mode = mode === 'list' ? 'source' : 'list';
                }}
                ><Icon
                  name={mode === 'list' ? 'code' : 'list'}
                  size="sm"
                />{mode === 'list'
                  ? note.readonly
                    ? 'Show the Markdown'
                    : 'Edit as Markdown'
                  : 'Back to the list'}</button
              >{/if}
            <button
              class="frame-popover-item"
              onclick={() => {
                menu = false;
                panel = true;
              }}><Icon name="panel" size="sm" />Links and details</button
            >
            <div class="frame-popover-divider"></div>
            {#if mine}<button
                class="frame-popover-item menu-delete"
                onclick={() => void deleteOpen()}
                ><Icon name="trash" size="sm" />Delete {kind}</button
              >{:else}<p class="menu-foot">
                Only {note.path.split('/')[1]} can delete this {kind}.
              </p>{/if}
            <p class="menu-foot">
              {[
                note.readonly
                  ? 'Read-only'
                  : saveProblem
                    ? 'Not saved yet'
                    : dirty || saving
                      ? 'Saving…'
                      : 'Saved',
                current?.modified_at
                  ? `Edited ${changedMid(current.modified_at, Date.now())}`
                  : '',
              ]
                .filter(Boolean)
                .join(' · ')}
            </p>
          </ActionMenu>{/if}
      {:else if file}
        {@const name = file.path.split('/').at(-1) ?? file.path}
        {@const src =
          kindIcon(file) === 'image'
            ? vaultImageUrl(connectedVault, file.path)
            : null}
        {@const canTag = file.role === 'owner' || file.role === 'edit'}
        <NoteBar back={backLabel} title={name} onback={closeNote} />
        <main class="main">
          {@render messages()}
          <article class="paper file-page">
            <header class="note-head">
              {@render collectionCrumbs(true)}
              <h1>{name}</h1>
              {#if file.role === 'read'}<div class="tags">
                  <span class="chip plain">Shared with you · read-only</span>
                </div>{/if}
            </header>
            {#if src}<img class="file-preview" {src} alt={name} />{:else}<div
                class="file-icon"
              >
                <Icon name={kindIcon(file)} size="lg" /><span>{name}</span>
              </div>{/if}
          </article>
          <section class="section">
            <span class="label">Tags</span>
            <div class="card padded">
              {#if fileTags.tags.length || fileTags.from_notes.length}<div
                  class="tags"
                >
                  {#each fileTags.tags as tag (tag)}<span class="tag-form"
                      ><button class="tag" onclick={() => showTag(tag)}
                        >#{tag}</button
                      >{#if canTag}<button
                          class="tag-x"
                          aria-label="Remove #{tag}"
                          onclick={() => void retag([], [tag])}
                          ><Icon name="close" size="sm" /></button
                        >{/if}</span
                    >{/each}
                  {#each fileTags.from_notes as tag (tag)}<button
                      class="tag inherited"
                      title="From a note it's in"
                      onclick={() => showTag(tag)}>#{tag}</button
                    >{/each}
                </div>{/if}
              {#if fileTags.from_notes.length}<p class="muted">
                  Faded tags come from the notes it's in.
                </p>{/if}
              {#if canTag}<form
                  class="row"
                  onsubmit={(event) => {
                    event.preventDefault();
                    void retag(
                      tagDraft
                        .split(/[\s,]+/)
                        .map((t) => t.replace(/^#/, ''))
                        .filter(Boolean),
                      [],
                    );
                  }}
                >
                  <input
                    type="text"
                    bind:value={tagDraft}
                    placeholder="Add a tag, like trip"
                    aria-label="Add tags"
                    autocomplete="off"
                    autocapitalize="none"
                    spellcheck="false"
                  />
                  <button class="btn" type="submit" disabled={!tagDraft.trim()}
                    >Add</button
                  >
                </form>{:else if !fileTags.tags.length && !fileTags.from_notes.length}<p
                  class="muted"
                >
                  No tags.
                </p>{/if}
            </div>
          </section>
          <section class="section">
            <span class="label">In notes</span>
            {#if fileLinks.length}<div class="card">
                {#each fileLinks as link (link.id)}<button
                    class="row-link"
                    onclick={() => void open(link)}
                    ><span class="badge"><Icon name="note" size="sm" /></span
                    ><span class="text"
                      ><span class="title">{link.title || link.path}</span
                      ></span
                    ><Icon name="chevron" size="sm" /></button
                  >{/each}
              </div>{:else}<p class="muted backlinks-empty">
                Not in any note yet. Add it to one with ![[{name}]].
              </p>{/if}
          </section>
        </main>
      {:else if settings}
        <main class="main main-settings">
          {@render messages()}
          <div class="frame-settings">
            <header class="frame-settings-head">
              <div>
                <h1 class="frame-settings-title">Settings</h1>
                <p class="frame-settings-kicker">
                  Manage appearance, home shortcuts, and local vault sync.
                </p>
              </div>
              <button
                type="button"
                class="btn quiet sm"
                onclick={() => (settings = false)}>Done</button
              >
            </header>

            <div class="frame-settings-layout">
              <nav class="frame-settings-rail" aria-label="Settings sections">
                <button
                  type="button"
                  class="frame-settings-rail-link"
                  aria-current={settingsTab === 'general' ? 'page' : undefined}
                  onclick={() => (settingsTab = 'general')}
                  ><Icon name="user" size="sm" /><span>General</span></button
                >
                <button
                  type="button"
                  class="frame-settings-rail-link"
                  aria-current={settingsTab === 'sync' ? 'page' : undefined}
                  onclick={() => (settingsTab = 'sync')}
                  ><Icon name="cloud" size="sm" /><span>Sync</span></button
                >
              </nav>

              <div class="frame-settings-body">
                {#if settingsTab === 'general'}
                  <section class="frame-settings-section">
                    <div class="frame-settings-section-head">
                      <h2>Appearance</h2>
                      <p>Theme preference for this window.</p>
                    </div>
                    <div class="frame-settings-card">
                      <div class="frame-settings-row">
                        <div class="frame-settings-row-copy">
                          <div class="frame-settings-row-label">Theme</div>
                          <p class="frame-settings-row-desc">
                            Synced with the quick toggle in your sidebar account
                            menu.
                          </p>
                        </div>
                        <div class="frame-settings-row-control">
                          <div
                            class="frame-theme-switch frame-theme-inline"
                            role="group"
                            aria-label="Theme"
                          >
                            {#each THEME_CHOICES as choice (choice.id)}<button
                                type="button"
                                aria-pressed={theme === choice.id}
                                onclick={() => chooseTheme(choice.id)}
                              >
                                <Icon
                                  name={choice.id === 'system'
                                    ? 'monitor'
                                    : choice.id === 'light'
                                      ? 'sun'
                                      : 'moon'}
                                  size="sm"
                                /><span>{choice.label}</span></button
                              >{/each}
                          </div>
                        </div>
                      </div>
                    </div>
                  </section>

                  <section class="frame-settings-section">
                    <div class="frame-settings-section-head">
                      <h2>Home pins</h2>
                      <p>
                        Shortcuts shown on your Home screen in this order,
                        synced with the web app.
                      </p>
                    </div>
                    <div class="frame-settings-card">
                      <div class="frame-settings-row">
                        <div class="frame-settings-row-copy">
                          <div class="frame-settings-row-label">
                            Today's note
                          </div>
                          <p class="frame-settings-row-desc">
                            Show today's daily note as a shortcut on Home.
                          </p>
                        </div>
                        <div class="frame-settings-row-control">
                          <label class="check">
                            <input
                              type="checkbox"
                              checked={homePins.includes(TODAY)}
                              onchange={() =>
                                void setPins(
                                  homePins.includes(TODAY)
                                    ? togglePin(homePins, TODAY)
                                    : [TODAY, ...homePins],
                                )}
                            />
                            <span>Pinned</span>
                          </label>
                        </div>
                      </div>

                      {#if homeTiles.length}
                        {#each homeTiles as tile, i (tile.key)}
                          <div class="frame-settings-row">
                            <div class="frame-settings-row-copy">
                              <div class="frame-settings-row-label">
                                <Icon
                                  name={tile.kind === 'today'
                                    ? 'calendar'
                                    : tile.kind}
                                  size="sm"
                                />
                                <span>{tile.title}</span>
                              </div>
                            </div>
                            <div class="frame-settings-row-control">
                              <button
                                type="button"
                                class="btn quiet icon-sm"
                                aria-label="Move {tile.title} up"
                                title="Move up"
                                disabled={i === 0}
                                onclick={() =>
                                  void setPins(movePin(homePins, tile.key, -1))}
                                ><Icon name="up" size="sm" /></button
                              >
                              <button
                                type="button"
                                class="btn quiet icon-sm"
                                aria-label="Move {tile.title} down"
                                title="Move down"
                                disabled={i === homeTiles.length - 1}
                                onclick={() =>
                                  void setPins(movePin(homePins, tile.key, 1))}
                                ><Icon name="down" size="sm" /></button
                              >
                              <button
                                type="button"
                                class="btn danger icon-sm"
                                aria-label="Unpin {tile.title}"
                                title="Unpin"
                                onclick={() =>
                                  void setPins(togglePin(homePins, tile.key))}
                                ><Icon name="close" size="sm" /></button
                              >
                            </div>
                          </div>
                        {/each}
                      {:else}
                        <div class="frame-settings-row">
                          <div class="frame-settings-row-copy">
                            <p class="frame-settings-row-desc">
                              Nothing pinned. Open a note or a list and choose
                              Pin to home in its ⋯ menu.
                            </p>
                          </div>
                        </div>
                      {/if}
                    </div>
                  </section>
                {:else}
                  <div class="frame-settings-metrics">
                    <div class="frame-settings-metric">
                      <div class="frame-settings-metric-label">Status</div>
                      <div class="frame-settings-metric-value">
                        <span
                          class="live-dot {syncInfo.dot}"
                          style="display:inline-block;margin-right:6px;"
                        ></span>{syncInfo.text}
                      </div>
                      {#if syncInfo.detail}
                        <div class="frame-settings-metric-sub">
                          {syncInfo.detail}
                        </div>
                      {/if}
                    </div>
                    <div class="frame-settings-metric">
                      <div class="frame-settings-metric-label">Notes</div>
                      <div class="frame-settings-metric-value">
                        {status.files}
                      </div>
                      <div class="frame-settings-metric-sub">
                        {status.metadata_only} not downloaded
                      </div>
                    </div>
                    <div class="frame-settings-metric">
                      <div class="frame-settings-metric-label">
                        Queue / Conflicts
                      </div>
                      <div class="frame-settings-metric-value">
                        {status.queued} / {status.conflicts}
                      </div>
                      <div class="frame-settings-metric-sub">
                        {status.queued || status.conflicts
                          ? 'Needs attention'
                          : 'Everything clean'}
                      </div>
                    </div>
                  </div>

                  <section class="frame-settings-section">
                    <div class="frame-settings-section-head">
                      <h2>Local vault &amp; downloads</h2>
                      <p>
                        Choose which folders stay downloaded offline on this
                        device.
                      </p>
                    </div>
                    <div class="frame-settings-card">
                      <div class="frame-settings-row">
                        <div class="frame-settings-row-copy">
                          <div class="frame-settings-row-label">
                            Vault folder
                          </div>
                          <p class="frame-settings-row-desc">
                            {demo ? 'In this page only' : connectedVault}
                          </p>
                        </div>
                        <div class="frame-settings-row-control">
                          <button
                            type="button"
                            class="btn quiet sm"
                            onclick={() => void sync()}
                            ><Icon name="refresh" size="sm" />Sync now</button
                          >
                          <button
                            type="button"
                            class="btn quiet sm"
                            onclick={() => void connect()}>Reconnect</button
                          >
                        </div>
                      </div>

                      <div class="frame-settings-row">
                        <div class="frame-settings-row-copy">
                          <div class="frame-settings-row-label">
                            Download every folder
                          </div>
                          <p class="frame-settings-row-desc">
                            Uncheck to sync only specific folders. Other notes
                            remain searchable by title and download when opened.
                          </p>
                        </div>
                        <div class="frame-settings-row-control">
                          <label class="check">
                            <input
                              type="checkbox"
                              bind:checked={allFolders}
                              onchange={() => (foldersSaved = false)}
                            />
                            <span>Every folder</span>
                          </label>
                        </div>
                      </div>

                      {#if !allFolders}
                        <div class="frame-settings-row-stack">
                          <label class="field">
                            <span
                              >Only download these folders (one per line)</span
                            >
                            <textarea
                              class="input"
                              bind:value={picks}
                              oninput={() => (foldersSaved = false)}
                              rows="4"
                              placeholder="Daily&#10;Projects"></textarea>
                          </label>
                        </div>
                      {/if}

                      <div class="frame-settings-card-foot">
                        {#if foldersSaved}
                          <span
                            class="frame-settings-pill frame-settings-pill-success"
                            >Saved</span
                          >
                        {/if}
                        <button
                          type="button"
                          class="btn sm"
                          onclick={() => void applyFolders()}
                          >Save folder policy</button
                        >
                      </div>
                    </div>
                  </section>
                {/if}
              </div>
            </div>
          </div>
        </main>
      {:else if showInbox}
        <InboxView
          {messages}
          items={inboxItems}
          {hitsById}
          collections={ownCollections}
          busy={filingBusy}
          onback={home}
          onopen={(entry) => void open(entry)}
          onfile={(items, coll, section) => void fileInto(items, coll, section)}
          onnewcollection={() => {
            collectionModalError = '';
            collectionModal = { mode: 'create', tag: '' };
          }}
        />
      {:else if activeCollection}
        <CollectionView
          {messages}
          collection={activeCollection}
          focusSection={collectionSection}
          allCollections={collections}
          {entries}
          {hitsById}
          onback={() => collectionBack()}
          onopen={(entry) => void open(entry)}
          onnewnote={(tag) => {
            newTag = tag;
            newName = '';
            creating = 'note';
          }}
          onedit={(coll) => {
            collectionModalError = '';
            collectionModal = { mode: 'edit', collection: coll };
          }}
          onshare={(coll) => {
            collectionModalError = '';
            collectionModal = { mode: 'share', collection: coll };
          }}
          ondelete={(coll) => void deleteCollectionAction(coll)}
          onarchive={(coll, archived) =>
            void archiveCollectionAction(coll, archived)}
          busy={filingBusy}
          onremove={(items) => {
            if (activeCollection) void takeOut(items, activeCollection);
          }}
        />
      {:else if showTags}
        <TagsView
          {messages}
          {entries}
          {hitsById}
          {collections}
          onback={home}
          onsearchtag={(t) => showTag(t)}
          onopencollection={(id) => openCollection(id)}
          onmakecollection={(t) => {
            collectionModalError = '';
            collectionModal = { mode: 'create', tag: t };
          }}
          onnewcollection={() => {
            collectionModalError = '';
            collectionModal = { mode: 'create', tag: '' };
          }}
        />
      {:else}
        {#if place}{@render placePageView()}{:else}
          <div class="scene home-scene" class:searching={viewing}>
            {#if !viewing}{@render hills()}{/if}
            <main class="main home" class:searching={viewing}>
              <!-- No top bar, as on the web: the sidebar and its sync and
                 settings menu are Browse, in the bar. -->
              {@render messages()}
              <div class="hero">
                {#if !viewing}<h1 class="wordmark">
                    <img src={logo} alt="" />vJournal
                  </h1>{/if}
                <!-- Search is its own screen, as on the web: back, the box,
                   then filters and results. Only home shows the pins. The
                   box stays the same element, so typing keeps its focus. -->
                <div class="search-row">
                  {#if viewing}<button
                      class="round ghost"
                      aria-label="Back"
                      onclick={home}><Icon name="back" /></button
                    >{/if}
                  <label class="searchbox"
                    ><Icon name="search" /><input
                      type="search"
                      bind:this={homeSearch}
                      bind:value={query}
                      onkeydown={paletteKey}
                      aria-label="Search notes and lists"
                      placeholder="Search notes and lists"
                      autocomplete="off"
                      enterkeyhint="search"
                    /><kbd class="wide-only">Ctrl K</kbd></label
                  >
                </div>
                {#if !viewing}<nav class="shortcuts" aria-label="Shortcuts">
                    {#if !homePins.includes(TODAY)}<button onclick={openToday}
                        ><Icon name="calendar" /><span>Today's note</span
                        ></button
                      >{/if}
                    <button onclick={() => browseTab('notes')}
                      ><Icon name="note" /><span>Notes</span></button
                    >
                    <button onclick={() => browseTab('lists')}
                      ><Icon name="list" /><span>Lists</span></button
                    >
                    <button onclick={() => browseTab('shared')}
                      ><Icon name="people" /><span>Shared</span></button
                    >
                    <button onclick={openTags}
                      ><Icon name="hash" /><span>Tags</span></button
                    >
                  </nav>
                  <p class="muted status-line">
                    <span class="live-dot {syncInfo.dot}"></span>{syncInfo.text} ·
                    {status.files}
                    {status.files === 1 ? 'note' : 'notes'}{#if dirtyCount}
                      · {dirtyCount} unsaved{/if}
                  </p>
                  {#if syncInfo.detail}<p class="muted status-detail">
                      {syncInfo.detail}
                    </p>{/if}{/if}
              </div>
              {#if !viewing && homeTiles.length}<div class="quick">
                  {#each homeTiles as tile (tile.key)}<button
                      class="pill"
                      onclick={() => void openTile(tile)}
                      ><Icon
                        name={tile.kind === 'today' ? 'calendar' : tile.kind}
                      /><span class="name">{tile.title}</span></button
                    >{/each}
                </div>{/if}
              {#if viewing}{@render resultsView()}{/if}
            </main>
          </div>
        {/if}
        <nav class="bottombar narrow-only" aria-label="App">
          <button
            aria-current={!viewing && !place ? 'page' : undefined}
            onclick={home}
            ><Icon name="home" size="lg" /><span>Home</span></button
          ><button
            aria-current={browse === 'notes' && !query.trim()
              ? 'page'
              : undefined}
            onclick={() => browseTab('notes')}
            ><Icon name="note" size="lg" /><span>Notes</span></button
          ><button
            class="new"
            aria-label="New"
            onclick={() => {
              newName = '';
              creating = 'note';
            }}><Icon name="plus" size="lg" /></button
          ><button
            aria-current={browse === 'lists' && !query.trim()
              ? 'page'
              : undefined}
            onclick={() => browseTab('lists')}
            ><Icon name="list" size="lg" /><span>Lists</span></button
          ><button
            aria-controls="sidebar"
            aria-expanded={drawer}
            onclick={() => (drawer = true)}
            ><Icon name="grid" size="lg" /><span>Browse</span></button
          >
        </nav>
      {/if}
    </div>
  </div>
{/if}

{#if deleted}<div class="toast" role="status">
    <span>“{deleted.name}” deleted</span><button
      onclick={() => void undoDelete()}>Undo</button
    >
  </div>{/if}
{#if switcher && connection === 'online'}<dialog
    class="sheet top switcher"
    use:modal
    oncancel={() => (switcher = false)}
    onclick={(event) => {
      if (event.target === event.currentTarget) switcher = false;
    }}
    aria-label="Find a note"
  >
    <label class="searchbox"
      ><Icon name="search" /><input
        bind:value={query}
        onkeydown={paletteKey}
        aria-label="Search notes"
        placeholder="Find a note by title or text"
        autocomplete="off"
      /></label
    >
    {@render results()}
  </dialog>{/if}
{#if creating}<dialog
    class="sheet"
    use:modal
    oncancel={() => (creating = null)}
    onclick={(event) => {
      if (event.target === event.currentTarget) creating = null;
    }}
    aria-label="New"
  >
    <form class="stack new-sheet" onsubmit={createNew}>
      <p class="sheet-title">New</p>
      <div class="tabs" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={creating === 'note'}
          onclick={() => (creating = 'note')}
          ><Icon name="note" size="sm" />Note</button
        ><button
          type="button"
          role="tab"
          aria-selected={creating === 'list'}
          onclick={() => (creating = 'list')}
          ><Icon name="list" size="sm" />List</button
        >
      </div>
      <!-- svelte-ignore a11y_autofocus -->
      <input
        type="text"
        bind:value={newName}
        required
        maxlength="200"
        autofocus
        enterkeyhint="done"
        aria-label={creating === 'list' ? 'List name' : 'Note name'}
        placeholder={creating === 'list'
          ? 'Groceries, packing, chores…'
          : 'What is it about?'}
      />
      {@render messages()}
      <button class="btn" type="submit"
        >{creating === 'list' ? 'Start the list' : 'Start writing'}</button
      >
    </form>
  </dialog>{/if}
{#if renaming && note}<dialog
    class="sheet"
    use:modal
    oncancel={() => (renaming = false)}
    onclick={(event) => {
      if (event.target === event.currentTarget) renaming = false;
    }}
    aria-label="Rename"
  >
    <p class="sheet-title">Rename</p>
    <form class="row" onsubmit={renameOpen}>
      <!-- svelte-ignore a11y_autofocus -->
      <input
        type="text"
        bind:value={renameTo}
        required
        maxlength="200"
        autocomplete="off"
        aria-label="Name"
        spellcheck="false"
        enterkeyhint="done"
        autofocus
      />
      <button class="btn" type="submit" disabled={renameBusy}>Rename</button>
    </form>
    {#if renameProblem}<p class="error" role="alert">{renameProblem}</p>{/if}
    {#if current?.kind !== 'list'}<p class="muted" style="margin:0 4px">
        Links written with its old name won't find it.
      </p>{/if}
  </dialog>{/if}
{#if filingSheet && filingEntry}<dialog
    class="sheet"
    use:modal
    oncancel={() => (filingSheet = false)}
    onclick={(event) => {
      if (event.target === event.currentTarget) filingSheet = false;
    }}
    aria-label="Collections"
  >
    <p class="sheet-title">Collections</p>
    <div class="filing">
      {#each filingCrumbs.filter((c) => c.collection.role === 'owner') as cc (cc.collection.id)}
        <div class="filing-in">
          <span class="coll-crumb"
            ><span
              class="coll-dot"
              data-colour={cc.collection.colour}
              aria-hidden="true"
            ></span><span>{cc.collection.name}</span>{#if cc.section}<span
                class="coll-crumb-sep">&rsaquo;</span
              ><span>{cc.section}</span>{/if}</span
          >
          <button
            class="btn quiet"
            disabled={filingBusy}
            onclick={() => {
              const entry = filingEntry;
              filingSheet = false;
              if (entry) void takeOut([entry], cc.collection);
            }}>Take out</button
          >
        </div>
      {/each}
      {#if filingChoices.length}
        <form
          class="filing-add"
          onsubmit={(event) => {
            event.preventDefault();
            const coll = ownCollections.find(
              (c) => c.id === filingCollectionId,
            );
            const sec = cleanSection(filingSection);
            if (sec === null) {
              filingProblem =
                'A section is one word: letters, numbers, - or _.';
              return;
            }
            filingProblem = '';
            const entry = filingEntry;
            filingSheet = false;
            if (coll && entry) void fileInto([entry], coll, sec);
          }}
        >
          <select bind:value={filingCollectionId} aria-label="Collection">
            {#each filingChoices as c (c.id)}<option value={c.id}
                >{c.name}</option
              >{/each}
          </select>
          <input
            type="text"
            bind:value={filingSection}
            placeholder="Section (optional)"
            aria-label="Section (optional)"
            autocomplete="off"
          />
          <button class="btn" type="submit" disabled={filingBusy}>Add</button>
        </form>
        {#if filingProblem}<p class="error" role="alert">
            {filingProblem}
          </p>{/if}
      {:else}
        <p class="muted" style="margin:0">It's in all your collections.</p>
      {/if}
    </div>
  </dialog>{/if}
{#if collectionModal?.mode === 'share' && collectionModal.collection}
  <ShareModal
    name={collectionModal.collection.name}
    about="Every note, list and file tagged #{collectionModal.collection
      .tag} is shared with these people, including ones tagged later."
    shares={collectionModal.collection.shares}
    busy={collectionModalBusy}
    error={collectionModalError}
    onclose={() => (collectionModal = null)}
    onshare={shareCollectionModal}
    onunshare={(u) => void unshareCollectionModal(u)}
  />
{:else if collectionModal && collectionModal.mode !== 'share'}
  <CollectionModal
    mode={collectionModal.mode}
    initialTag={collectionModal.tag ?? ''}
    collection={collectionModal.collection ?? null}
    noteEntries={entries
      .filter(
        (e) =>
          e.kind === 'note' &&
          e.role === 'owner' &&
          !(e.path.split('/').at(-1) ?? '').startsWith('_'),
      )
      .sort((a, b) => (b.modified_at ?? 0) - (a.modified_at ?? 0))
      .slice(0, 200)}
    {entries}
    {hitsById}
    busy={collectionModalBusy}
    error={collectionModalError}
    onclose={() => (collectionModal = null)}
    onsave={(payload) => void saveCollectionModal(payload)}
  />
{/if}
{#if sharing && note}
  <ShareModal
    name={title}
    about="A list."
    shares={shares?.path === note.path ? shares.shares : null}
    busy={shareBusy}
    error={shareProblem}
    onclose={() => (sharing = false)}
    onshare={(username, role) =>
      askShares({ method: 'share_file', username, role })}
    onunshare={(username) =>
      void askShares({ method: 'unshare_file', username })}
  />
{/if}
{#if shareWarning}
  <ShareWarningModal
    itemTitle={shareWarning.itemTitle}
    itemKind={shareWarning.itemKind}
    collections={shareWarning.collections}
    oncancel={shareWarning.oncancel}
    onconfirm={shareWarning.onconfirm}
  />
{/if}

<style>
  .solo {
    position: relative;
    z-index: 1;
    min-height: 100dvh;
    display: grid;
    place-items: center;
    padding: calc(24px + env(safe-area-inset-top, 0px)) var(--gutter)
      calc(24px + env(safe-area-inset-bottom, 0px));
  }
  .solo-card {
    width: min(440px, 100%);
    display: grid;
    gap: 18px;
    justify-items: center;
  }
  .solo-body {
    width: 100%;
    display: grid;
    gap: 14px;
    padding: 22px;
    box-shadow: var(--shadow-md);
  }
  .solo-body p {
    margin: 0;
  }
  .solo-card .messages {
    width: 100%;
  }
  .starting {
    display: flex;
    align-items: center;
    gap: 10px;
    font-weight: 650;
  }
  .user-code {
    font: 800 2rem/1.1 var(--font-mono);
    letter-spacing: 0.12em;
    text-align: center;
    color: var(--teal);
  }
  .linkish {
    border: 0;
    background: none;
    padding: 4px;
    color: var(--teal);
    text-decoration: underline;
    font-weight: 600;
  }
  .hint {
    justify-self: center;
    font-size: 0.8rem;
  }
  .frame-section > .label {
    display: flex;
    justify-content: space-between;
  }
  .home-scene {
    position: relative;
  }
  .home {
    position: relative;
    z-index: 1;
    display: flex;
    flex-direction: column;
    min-height: 100dvh;
    max-width: calc(36rem + 2 * var(--gutter));
  }
  .hero {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 20px;
    justify-items: center;
    margin-top: clamp(40px, 16vh, 170px);
  }
  .search-row {
    display: flex;
    align-items: center;
    gap: 12px;
    width: 100%;
  }
  .search-row .searchbox {
    flex: 1;
    width: auto;
    min-width: 0;
  }
  /* Searching: the web's /search/ page, a plain column from the top. */
  .home-scene.searching {
    background: var(--paper);
  }
  .home.searching {
    max-width: calc(var(--content) + 2 * var(--gutter));
  }
  .home.searching .hero {
    margin-top: 0;
    gap: 0;
  }
  .home.searching .search-results {
    margin-top: 10px;
  }
  .status-line {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 0;
  }
  /* The engine's error under "Sync paused": one long line, so it wraps. */
  .status-detail {
    display: block;
    margin: 4px 0 0;
    font-size: 0.85em;
    overflow-wrap: anywhere;
  }
  .quick {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
    margin-top: auto;
    padding-top: 40px;
  }
  .quick .pill:last-child:nth-child(odd) {
    grid-column: 1 / -1;
    justify-self: center;
    padding: 0 28px;
  }
  .backlinks-empty,
  .unsaved-elsewhere {
    margin: 0 6px;
  }
  .unsaved-elsewhere {
    margin-top: 18px;
  }
  .switcher {
    align-content: start;
  }
  .hero .results,
  .hero .empty {
    justify-self: stretch;
  }
  .results {
    max-height: 60dvh;
    overflow-y: auto;
  }
  .props {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: 6px 14px;
    margin: 0;
    font-size: 0.92rem;
  }
  .props dt {
    color: var(--ink-soft);
  }
  .props dd {
    margin: 0;
    overflow-wrap: anywhere;
  }
</style>
