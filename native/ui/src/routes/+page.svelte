<script lang="ts">
  import { onMount } from 'svelte';
  import Editor from '#lib/Editor.svelte';
  import ListView from '#lib/ListView.svelte';
  import Tree from '#lib/Tree.svelte';
  import { buildTree } from '#lib/tree.ts';
  import { ftsQuery } from '#lib/list.ts';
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
    type EmbeddedInfo,
    type LoginStep,
  } from '#lib/backend.ts';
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
  let connected = $state(false);
  let connecting = $state(false);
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
  // Phones show one pane at a time: the note list, or the open note.
  let browsing = $state(true);
  let entries = $state<Entry[]>([]);
  let status = $state<Status>({
    cursor: 0,
    files: 0,
    queued: 0,
    conflicts: 0,
    metadata_only: 0,
  });
  let conflicts = $state<Conflict[]>([]);
  let note = $state<Note | null>(null);
  let buffer = $state('');
  let drafts = $state<Record<string, { note: Note; buffer: string }>>({});
  let error = $state('');
  let saving = $state(false);
  let loading = $state(false);
  let syncState = $state('idle');
  let remoteChanged = $state(false);
  let filter = $state('');
  let conflictOnly = $state(false);
  let mode = $state<'source' | 'list'>('source');
  let backlinks = $state<Entry[]>([]);
  let switcher = $state(false);
  let query = $state('');
  let hits = $state<Entry[]>([]);
  let highlighted = $state(0);
  // Opened from the switcher: keep the keyboard flowing into the editor.
  let focusEditor = $state(false);
  let settings = $state(false);
  let picks = $state('');
  let allFolders = $state(true);
  let session = 0;
  let opening = 0;
  let cancel: () => void = () => {};
  let refreshTimer: ReturnType<typeof setTimeout> | undefined;
  const dirty = $derived(note !== null && buffer !== note.content);
  const dirtyCount = $derived(Object.keys(drafts).length);
  const current = $derived(entries.find((entry) => entry.path === note?.path));
  const title = $derived(
    current?.title ||
      note?.path
        .split('/')
        .at(-1)
        ?.replace(/\.(md|list)$/, '') ||
      'Your next thought',
  );
  const tree = $derived(
    buildTree(
      entries.filter(
        (entry) =>
          (!conflictOnly || entry.path.startsWith('Conflicts/')) &&
          (!filter ||
            (entry.title + ' ' + entry.path)
              .toLowerCase()
              .includes(filter.toLowerCase())),
      ),
    ),
  );
  function describe(cause: unknown) {
    return cause instanceof Error ? cause.message : String(cause);
  }
  async function rpc<T>(call: Parameters<typeof request<T>>[1]) {
    return await request<T>(connectedVault, call);
  }
  async function refresh() {
    const own = session;
    const [nextStatus, nextEntries, nextConflicts] = await Promise.all([
      rpc<Status>({ method: 'status' }),
      rpc<Entry[]>({ method: 'files' }),
      rpc<Conflict[]>({ method: 'conflicts' }),
    ]);
    if (own !== session) return;
    status = nextStatus;
    entries = nextEntries;
    conflicts = nextConflicts;
  }
  async function getBacklinks(path: string) {
    const own = session;
    const targets = [
      path,
      path.replace(/\.md$/, ''),
      path.split('/').at(-1)!.replace(/\.md$/, ''),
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
    if (note) {
      if (content === note.content) delete drafts[note.path];
      else drafts[note.path] = { note, buffer: content };
    }
  }
  async function open(entry: Entry, focus = false) {
    if (entry.kind === 'attachment') return;
    focusEditor = focus;
    browsing = false;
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
      remoteChanged = Boolean(draft);
      backlinks = [];
      await refresh();
      await getBacklinks(entry.path);
    } catch (cause) {
      if (own === session && operation === opening) error = describe(cause);
    } finally {
      if (operation === opening) loading = false;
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
      await open(entry);
    }
  }
  async function save() {
    if (!note || note.readonly || !dirty || saving) return;
    const own = session;
    const path = note.path;
    const content = buffer;
    const hash = note.hash;
    saving = true;
    error = '';
    try {
      const saved = await rpc<Note>({
        method: 'write_note',
        params: { path, content, if_hash: hash },
      });
      if (own !== session) return;
      if (note?.path === path) {
        note = saved;
        remoteChanged = false;
        if (buffer === content) delete drafts[path];
        else drafts[path] = { note: saved, buffer };
      } else if (drafts[path]) {
        if (drafts[path].buffer === content) delete drafts[path];
        else drafts[path] = { note: saved, buffer: drafts[path].buffer };
      }
      await refresh();
    } catch (cause) {
      if (own === session)
        error = describe(cause) + ' — your buffer is still here.';
    } finally {
      if (own === session) saving = false;
    }
  }
  async function sync() {
    error = '';
    try {
      await rpc({ method: 'sync_now' });
      if (syncState !== 'syncing') syncState = 'queued';
      await refresh();
    } catch (cause) {
      error = describe(cause);
    }
  }
  async function reloadClean(path: string) {
    if (note?.path !== path) return;
    if (dirty) {
      remoteChanged = true;
      return;
    }
    const own = session;
    const previous = note.hash;
    try {
      const latest = await rpc<Note>({ method: 'read_note', params: { path } });
      if (
        own === session &&
        note?.path === path &&
        !dirty &&
        note.hash === previous
      ) {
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
    if (message.type === 'sync_status') syncState = message.state;
    if (message.type === 'file_changed' || message.type === 'conflict')
      void reloadClean(message.path);
    if (refreshTimer) clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => {
      void refresh()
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
    const own = ++session;
    opening++;
    cancel();
    if (refreshTimer) clearTimeout(refreshTimer);
    connecting = true;
    connected = false;
    error = '';
    note = null;
    buffer = '';
    drafts = {};
    entries = [];
    backlinks = [];
    conflicts = [];
    status = { cursor: 0, files: 0, queued: 0, conflicts: 0, metadata_only: 0 };
    saving = false;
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
      connected = true;
      const policy = await rpc<string[] | null>({ method: 'get_folders' });
      allFolders = policy === null;
      picks = (policy ?? []).join('\n');
      if (demo && entries[0]) await open(entries[0]);
    } catch (cause) {
      if (own === session) error = describe(cause);
    } finally {
      if (own === session) connecting = false;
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
      settings = false;
      syncState = 'queued';
      await refresh();
    } catch (cause) {
      error = describe(cause);
    }
  }
  function shortcut(event: KeyboardEvent) {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      switcher = !switcher;
      query = '';
    }
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
      event.preventDefault();
      void save();
    }
    if (event.key === 'Escape') {
      switcher = false;
      settings = false;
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
  function modal(node: HTMLDialogElement) {
    node.showModal();
    return {
      destroy() {
        node.close();
      },
    };
  }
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
    const active = switcher;
    const own = session;
    if (!active) return;
    if (!text.trim()) {
      hits = entries
        .filter((entry) => entry.kind !== 'attachment')
        .slice(0, 30);
      return;
    }
    const timer = setTimeout(() => {
      void rpc<SearchHit[]>({
        method: 'search',
        params: { query: ftsQuery(text) },
      })
        .then((results) => {
          if (own === session && query === text) {
            const ids = new Set(results.map((hit) => hit.id));
            hits = entries
              .filter(
                (entry) =>
                  entry.kind !== 'attachment' &&
                  (ids.has(entry.id) ||
                    (entry.title + ' ' + entry.path)
                      .toLowerCase()
                      .includes(text.toLowerCase())),
              )
              .slice(0, 30);
          }
        })
        .catch((cause) => {
          error = describe(cause);
        });
    }, 120);
    return () => clearTimeout(timer);
  });
  const pause = (ms: number) => new Promise((done) => setTimeout(done, ms));
  async function connectEmbedded() {
    // The first sync after sign-in downloads every note, and calls wait behind
    // it, so keep trying while the engine runs instead of failing.
    starting = 'Starting sync…';
    for (let attempt = 0; attempt < 120 && !connected; attempt++) {
      const info = await embeddedInfo();
      if (!info) break;
      embedded = info;
      if (!info.running && attempt > 0) {
        error = info.problem ?? 'The sync engine stopped.';
        break;
      }
      vault = info.vault;
      await connect();
      if (connected) break;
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
    const unlisten = onQuitRequested((unsaved) => {
      const notes =
        unsaved === 1 ? '1 unsaved note' : `${unsaved} unsaved notes`;
      if (confirm(`Quit vJournal? ${notes} will be lost.`)) quitApp();
    });
    return () => {
      void unlisten.then((stop) => stop());
      session++;
      opening++;
      cancel();
      if (refreshTimer) clearTimeout(refreshTimer);
    };
  });
</script>

<svelte:head
  ><title>vJournal — a place for your thoughts</title><meta
    name="description"
    content="Local-first notes. Ordinary files. A calmer workspace."
  /></svelte:head
>
<svelte:window onkeydown={shortcut} onbeforeunload={beforeUnload} />
<div class="app">
  <header class="top">
    <div class="brand">
      <span class="mark">v<span>j</span></span><strong>vJournal</strong><span
        class="edition">LOCAL FIRST</span
      >
    </div>
    <div class="top-actions">
      {#if demo}<span class="demo">BROWSER DEMO · MEMORY ONLY</span>{/if}<button
        class="switch"
        onclick={() => {
          switcher = true;
          query = '';
        }}
        disabled={!connected}>Find a thought <kbd>⌘ K / Ctrl K</kbd></button
      ><span class="avatar">vj</span>
    </div>
  </header>
  {#if error}<div class="alert" role="alert">
      <span>{error}</span><button
        aria-label="Dismiss error"
        onclick={() => (error = '')}>×</button
      >
    </div>{/if}
  {#if !connected && (signingIn || starting)}
    <main class="welcome">
      <span class="eyebrow">YOUR FILES. YOUR SPACE.</span>
      <h1>A place for your thoughts.</h1>
      {#if starting}
        <p class="starting">{starting}</p>
      {:else if login?.step === 'code'}
        <p>
          Approve this device on vJournal. The page should have opened; if not,
          go to <strong>{login.verification_uri}</strong>, signed in, and enter:
        </p>
        <p class="user-code">{login.user_code}</p>
        <small>Waiting for approval…</small>
      {:else}
        <p>
          Sign in to sync your notes to this {embedded?.mobile
            ? 'phone'
            : 'computer'}. Your password and tokens never enter this window.{#if !embedded?.mobile}
            Syncing carries on from the tray when the window is closed. A folder
            already set up with <code>vj login</code> opens without signing in.{/if}
        </p>
        <form
          onsubmit={(event) => {
            event.preventDefault();
            void signIn();
          }}
        >
          <label for="server">vJournal address</label><input
            id="server"
            bind:value={server}
            inputmode="url"
            autocapitalize="off"
            required
          /><label for="device">Name this device</label><input
            id="device"
            bind:value={deviceName}
            maxlength="100"
            required
          />{#if !embedded?.mobile}<label for="folder">Folder to sync</label
            ><input
              id="folder"
              bind:value={folder}
              autocapitalize="off"
              spellcheck="false"
              required
            />{/if}<button class="primary">Sign in</button>
        </form>
        {#if !embedded?.mobile}<button
            class="quiet"
            onclick={() => (signingIn = false)}
            >Use a running daemon instead</button
          >{/if}
      {/if}
    </main>
  {:else if !connected}
    <main class="welcome">
      <span class="eyebrow">YOUR FILES. YOUR SPACE.</span>
      <h1>A place for your thoughts.</h1>
      <p>
        Connect to a running vJournal daemon. No account credentials enter this
        window.
      </p>
      <form
        onsubmit={(event) => {
          event.preventDefault();
          void connect();
        }}
      >
        <label for="vault">Vault directory on this computer</label><input
          id="vault"
          bind:value={vault}
          placeholder="/Users/you/Journal"
          required={!demo}
        /><button class="primary" disabled={connecting}
          >{connecting
            ? 'Connecting…'
            : demo
              ? 'Open demo vault'
              : 'Connect to daemon'}</button
        >
      </form>
      <code
        >vj --vault /path/to/Journal --server http://127.0.0.1:8788 sync
        --daemon</code
      ><small
        >Start the mock server first for a disposable test. See README.md.</small
      >
      {#if embedded}<button
          class="quiet"
          onclick={() => {
            if (embedded?.signed_in) void connectEmbedded();
            else signingIn = true;
          }}
          >{embedded.signed_in
            ? 'Open the vault synced inside this app'
            : 'Or sign in here, without a daemon'}</button
        >{/if}
    </main>
  {:else}
    <div class="workspace" class:browsing>
      <aside class="sidebar">
        <div class="vault-name">
          <span
            >◈ &nbsp; {demo
              ? 'The everyday vault'
              : connectedVault.split(/[\\/]/).at(-1) || 'Your vault'}</span
          ><button
            title="Sync folder choices"
            aria-label="Sync folder choices"
            onclick={() => (settings = true)}>⚙</button
          >
        </div>
        <label class="filter"
          ><span>⌕</span><input
            bind:value={filter}
            aria-label="Filter files"
            placeholder="Filter your files…"
          /></label
        >
        <div class="navtabs">
          <button
            class:active={!conflictOnly}
            onclick={() => (conflictOnly = false)}
            >All notes <span>{entries.length}</span></button
          ><button
            class:active={conflictOnly}
            onclick={() => (conflictOnly = true)}
            >Conflicts <span>{conflicts.length}</span></button
          >
        </div>
        <div class="tree">
          <Tree
            {tree}
            selected={note?.path ?? ''}
            onopen={(entry) => void open(entry)}
          />
        </div>
        <div class="sidebar-footer">
          <span class="dot" class:busy={syncState === 'syncing'}></span>
          <div>
            <strong>{syncState === 'idle' ? 'Daemon ready' : syncState}</strong
            ><small
              >{status.queued} queued · {status.metadata_only} cloud-only</small
            >
          </div>
          <button
            title="Reconnect to daemon"
            aria-label="Reconnect to daemon"
            onclick={() => void connect()}>↔</button
          ><button
            title="Queue sync now"
            aria-label="Queue sync now"
            onclick={() => void sync()}>↻</button
          >
        </div>
      </aside>
      <main class="document">
        <div class="document-toolbar">
          <button class="back" onclick={() => (browsing = true)}>← Notes</button
          ><span class="breadcrumb"
            >{note?.path || 'Choose a note'}{#if dirty}<span
                class="unsaved"
                title="Unsaved editor buffer"
              >
                ●</span
              >{/if}</span
          >
          <div>
            {#if current?.kind === 'list'}<button
                class:chosen={mode === 'list'}
                onclick={() => (mode = 'list')}>List</button
              ><button
                class:chosen={mode === 'source'}
                onclick={() => (mode = 'source')}>Markdown</button
              >{/if}<button
              onclick={() => void reload()}
              disabled={!note || loading}>Reload</button
            ><button
              class="save"
              onclick={() => void save()}
              disabled={!dirty || note?.readonly || saving}
              >{saving
                ? 'Saving…'
                : dirty
                  ? 'Save changes'
                  : 'Saved locally'}</button
            >
          </div>
        </div>
        {#if remoteChanged}<div class="notice">
            The daemon changed this note, or this is a retained draft. Your
            buffer is preserved; saving uses its original hash.
          </div>{/if}
        {#if loading}<div class="loading" role="status">Opening note…</div>{/if}
        {#if note}<div class="document-heading">
            <span class="eyebrow"
              >{current?.kind === 'list'
                ? 'THE LITTLE THINGS'
                : note.readonly
                  ? 'SHARED · READ ONLY'
                  : 'A WORK IN PROGRESS'}</span
            >
            <h1>{title}</h1>
            <span class="note-meta"
              >{note.readonly
                ? 'Read-only shared note'
                : 'Plain text, safely on your device'} · {new TextEncoder()
                .encode(buffer)
                .length.toLocaleString()} bytes</span
            >
          </div>
          <div class="editor-area">
            {#key note.path}{#if mode === 'list'}<ListView
                  value={buffer}
                  readonly={note.readonly}
                  onchange={edit}
                />{:else}<Editor
                  value={buffer}
                  readonly={note.readonly}
                  autofocus={focusEditor}
                  {entries}
                  onchange={edit}
                  onsave={() => void save()}
                />{/if}{/key}
          </div>{:else}<div class="empty">
            <span>✺</span>
            <h2>Make room for a thought.</h2>
            <p>Choose a note from the tree, or find one with Cmd-K / Ctrl-K.</p>
            <small
              >Creation, rename and delete UI are future work; ordinary vault
              files already sync.</small
            >
          </div>{/if}
        <footer class="document-footer">
          <span
            >{dirtyCount
              ? `${dirtyCount} unsaved buffer${dirtyCount === 1 ? '' : 's'} · keep this window open`
              : 'All editor changes saved locally'}</span
          ><span>Cursor {status.cursor} · daemon owns sync</span>
        </footer>
      </main>
      <aside class="context">
        <div class="context-title">IN CONTEXT <span>↗</span></div>
        <h2>Backlinks</h2>
        <p class="context-hint">Thoughts that lead here.</p>
        {#if backlinks.length}{#each backlinks as link (link.id)}<button
              class="backlink"
              onclick={() => void open(link)}
              ><span>↖</span>
              <div>
                <strong>{link.title || link.path}</strong><small
                  >{link.path}</small
                >
              </div></button
            >{/each}{:else}<p class="muted">
            No indexed backlinks yet. Link a note with <code
              >[[double brackets]]</code
            >.
          </p>{/if}
        <div class="context-rule"></div>
        <h2>Quietly connected</h2>
        <p class="muted">
          This window edits through private local IPC. The Rust daemon is the
          only process that touches sync credentials.
        </p>
        <dl>
          <dt>Local index</dt>
          <dd>{status.files} files</dd>
          <dt>Cloud only</dt>
          <dd>{status.metadata_only}</dd>
          <dt>Conflicts</dt>
          <dd>{status.conflicts}</dd>
        </dl>
        {#if demo}<div class="demo-card">
            <strong>A safe place to try.</strong>
            <p>
              Demo edits stay in this page's memory. Refreshing clears them. No
              server, real files or credentials are used.
            </p>
          </div>{/if}
      </aside>
    </div>{/if}
</div>
{#if switcher && connected}<div class="overlay">
    <dialog
      class="palette"
      use:modal
      oncancel={() => (switcher = false)}
      aria-label="Switch note"
    >
      <div class="palette-head">
        <span>⌕</span><input
          bind:value={query}
          onkeydown={paletteKey}
          aria-label="Search notes"
          placeholder="Find a note by title, path or text…"
        /><button onclick={() => (switcher = false)}>Esc</button>
      </div>
      <div class="palette-results">
        {#each hits as hit, index (hit.id)}<button
            class:highlighted={index === highlighted}
            onclick={() => void open(hit, true)}
            onmouseenter={() => (highlighted = index)}
            ><span>{hit.kind === 'list' ? '☑' : '◧'}</span>
            <div>
              <strong>{hit.title || hit.path}</strong><small>{hit.path}</small>
            </div>
            {#if !hit.local}<small>↓ cloud</small>{/if}</button
          >{/each}{#if !hits.length}<p>No matching notes.</p>{/if}
      </div>
      <footer>
        Metadata-only notes are searchable by title. Opening downloads their
        content.
      </footer>
    </dialog>
  </div>{/if}
{#if settings}<div class="overlay">
    <dialog
      class="settings"
      use:modal
      oncancel={() => (settings = false)}
      aria-label="Folder choices"
    >
      <h2>Keep what matters close.</h2>
      <p>
        Choose folders to download automatically. Other files stay searchable by
        title. Changing these picks never silently deletes cached files.
      </p>
      <label
        ><input type="checkbox" bind:checked={allFolders} /> Sync every folder</label
      ><label for="picks"
        >Or one folder prefix per line (empty means metadata only)</label
      ><textarea
        id="picks"
        bind:value={picks}
        disabled={allFolders}
        rows="5"
        placeholder="Notes&#10;Lists"></textarea>
      <div class="settings-actions">
        <button onclick={() => (settings = false)}>Cancel</button><button
          class="primary"
          onclick={() => void applyFolders()}>Save folder choices</button
        >
      </div>
    </dialog>
  </div>{/if}

<style>
  :global(*) {
    box-sizing: border-box;
  }
  :global(body) {
    margin: 0;
    /* Clear the phone's status and navigation bars. */
    padding: env(safe-area-inset-top) env(safe-area-inset-right)
      env(safe-area-inset-bottom) env(safe-area-inset-left);
    box-sizing: border-box;
    background: #14251f;
    color: #e1e6dc;
    font-family:
      Inter,
      ui-sans-serif,
      -apple-system,
      BlinkMacSystemFont,
      'Segoe UI',
      sans-serif;
    font-size: 13px;
    -webkit-font-smoothing: antialiased;
  }
  :global(button),
  :global(input),
  :global(textarea) {
    font: inherit;
  }
  :global(button) {
    cursor: pointer;
  }
  :global(button:disabled) {
    opacity: 0.45;
    cursor: not-allowed;
  }
  :global(button:focus-visible),
  :global(input:focus-visible),
  :global(textarea:focus-visible),
  :global(summary:focus-visible) {
    outline: 2px solid #c4d3a4;
    outline-offset: 3px;
  }
  :global(input),
  :global(textarea) {
    color: inherit;
  }
  :global(button) {
    color: inherit;
  }
  .app {
    height: 100dvh;
    display: flex;
    flex-direction: column;
  }
  .top {
    height: 65px;
    flex-shrink: 0;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 25px;
    border-bottom: 1px solid #c0d2b816;
    background: #14251f;
  }
  .brand,
  .top-actions {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .brand strong {
    font-size: 18px;
    letter-spacing: -0.04em;
    font-weight: 550;
  }
  .mark {
    font-family: Georgia, serif;
    color: #d0de9b;
    font-size: 35px;
    line-height: 1;
    letter-spacing: -0.15em;
    padding-right: 5px;
  }
  .mark span {
    font-style: italic;
    font-size: 25px;
  }
  .edition {
    font-size: 9px;
    letter-spacing: 0.17em;
    color: #7e9586;
    border-left: 1px solid #7e958644;
    padding-left: 14px;
    margin-left: 5px;
  }
  .top-actions {
    gap: 16px;
  }
  .switch {
    display: flex;
    align-items: center;
    gap: 35px;
    background: #1c3026;
    border: 1px solid #9cad8d25;
    border-radius: 7px;
    padding: 8px 10px;
    font-size: 11px;
    color: #a9b7a7;
  }
  kbd {
    font: 10px inherit;
    color: #8b9c8c;
  }
  .avatar {
    height: 28px;
    width: 28px;
    display: grid;
    place-items: center;
    background: #bccc9922;
    border: 1px solid #bccc9944;
    border-radius: 50%;
    color: #c4d3a4;
    font-family: Georgia, serif;
  }
  .demo {
    font-size: 9px;
    letter-spacing: 0.12em;
    color: #b3c58e;
  }
  .alert {
    display: flex;
    gap: 20px;
    justify-content: space-between;
    padding: 10px 25px;
    background: #543e2b;
    color: #fae3bb;
    border-bottom: 1px solid #98733f;
    font-size: 12px;
  }
  .alert button {
    border: 0;
    background: none;
  }
  .workspace {
    display: grid;
    grid-template-columns: 245px minmax(300px, 1fr) 245px;
    min-height: 0;
    flex: 1;
  }
  .sidebar {
    display: flex;
    flex-direction: column;
    min-height: 0;
    border-right: 1px solid #c0d2b816;
    background: #14251f;
  }
  .vault-name {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 23px 20px 18px;
    color: #c9d4bb;
    font-size: 12px;
  }
  .vault-name button {
    background: none;
    border: 0;
    color: #8fa08e;
  }
  .filter {
    margin: 0 16px;
    display: flex;
    gap: 10px;
    border: 1px solid #c0d2b81a;
    border-radius: 7px;
    padding: 8px 10px;
    color: #84988a;
  }
  .filter input {
    min-width: 0;
    width: 100%;
    background: none;
    border: none;
    outline: none;
    font-size: 11px;
  }
  .navtabs {
    padding: 20px 16px 10px;
  }
  .navtabs button {
    display: flex;
    align-items: center;
    justify-content: space-between;
    border: 0;
    border-radius: 6px;
    background: none;
    width: 100%;
    text-align: left;
    padding: 9px 10px;
    color: #8fa28f;
    font-size: 11px;
  }
  .navtabs button.active {
    background: #c4d3a410;
    color: #d0ddb4;
  }
  .navtabs span {
    font-size: 10px;
    color: #7d927d;
  }
  .tree {
    flex: 1;
    overflow: auto;
    min-height: 0;
  }
  .sidebar-footer {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 17px 20px;
    border-top: 1px solid #c0d2b816;
  }
  .sidebar-footer strong {
    font-size: 10px;
    font-weight: 500;
    display: block;
    text-transform: capitalize;
    color: #b4c3a6;
  }
  .sidebar-footer small {
    font-size: 9px;
    display: block;
    color: #7f9687;
    margin-top: 4px;
  }
  .sidebar-footer button {
    background: none;
    border: 0;
    color: #9fb295;
    font-size: 22px;
    margin-left: auto;
  }
  .dot {
    width: 6px;
    height: 6px;
    background: #b4ce84;
    border-radius: 50%;
  }
  .dot.busy {
    animation: pulse 1s infinite;
  }
  @keyframes pulse {
    50% {
      opacity: 0.3;
    }
  }
  .document {
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    background: #192c24;
  }
  .document-toolbar {
    height: 55px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 0 24px;
    border-bottom: 1px solid #c0d2b813;
    flex-shrink: 0;
  }
  .breadcrumb {
    font:
      10px ui-monospace,
      monospace;
    color: #9caf9a;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .unsaved {
    color: #cfda9f;
  }
  .document-toolbar > div {
    display: flex;
    gap: 5px;
    flex-shrink: 0;
  }
  .document-toolbar button {
    font-size: 10px;
    background: none;
    border: 1px solid transparent;
    padding: 6px 8px;
    border-radius: 5px;
    color: #a6b69b;
  }
  .document-toolbar button.chosen {
    background: #ffffff0a;
  }
  .document-toolbar button.save {
    border-color: #c4d3a42a;
    color: #cbd7ac;
  }
  .document-heading {
    padding: 37px 40px 23px;
  }
  .eyebrow {
    font-size: 9px;
    letter-spacing: 0.17em;
    color: #aebd95;
  }
  h1 {
    font-family: Georgia, 'Times New Roman', serif;
    font-size: 36px;
    letter-spacing: -0.035em;
    font-weight: 400;
    line-height: 1.2;
    margin: 12px 0 13px;
    overflow-wrap: anywhere;
  }
  .note-meta {
    font-size: 10px;
    color: #829b88;
  }
  .editor-area {
    flex: 1;
    min-height: 0;
    overflow: hidden;
  }
  .document-footer {
    display: flex;
    justify-content: space-between;
    gap: 15px;
    padding: 10px 24px;
    border-top: 1px solid #c0d2b813;
    color: #7f9785;
    font-size: 9px;
  }
  .context {
    padding: 25px 22px;
    background: #14251f;
    border-left: 1px solid #c0d2b816;
    overflow: auto;
  }
  .context-title {
    display: flex;
    justify-content: space-between;
    font-size: 9px;
    letter-spacing: 0.13em;
    color: #8fa58d;
    margin-bottom: 32px;
  }
  .context h2 {
    font-size: 12px;
    color: #c2cfb4;
    font-weight: 500;
    margin: 0 0 8px;
  }
  .context-hint {
    font-size: 10px;
    color: #78917c;
    margin: 0 0 20px;
  }
  .muted {
    font-size: 11px;
    line-height: 1.9;
    color: #8da28c;
  }
  .muted code {
    color: #b0bf9a;
    font-size: 10px;
  }
  .backlink {
    display: flex;
    gap: 10px;
    text-align: left;
    padding: 13px 0;
    background: none;
    border: 0;
    border-bottom: 1px solid #c0d2b813;
    width: 100%;
    color: #b1c297;
  }
  .backlink span {
    color: #829a7a;
  }
  .backlink strong {
    font-size: 11px;
    font-weight: 500;
    display: block;
  }
  .backlink small {
    display: block;
    font: 9px monospace;
    color: #718a76;
    margin-top: 6px;
    overflow-wrap: anywhere;
  }
  .context-rule {
    border-top: 1px solid #c0d2b816;
    margin: 28px 0;
  }
  dl {
    display: grid;
    grid-template-columns: 1fr auto;
    font-size: 10px;
    color: #809a81;
    gap: 13px;
    margin-top: 25px;
  }
  dd {
    margin: 0;
    color: #b3c69f;
  }
  .demo-card {
    border: 1px solid #a7bc7c27;
    background: #a7bc7c07;
    border-radius: 8px;
    padding: 14px;
    margin-top: 35px;
  }
  .demo-card strong {
    font-family: Georgia, serif;
    font-size: 15px;
    font-weight: 400;
    color: #c6d4ab;
  }
  .demo-card p {
    font-size: 10px;
    line-height: 1.9;
    color: #8fa37f;
    margin-bottom: 0;
  }
  .empty {
    margin: auto;
    padding: 40px;
    text-align: center;
    color: #99ae92;
  }
  .empty > span {
    font-size: 45px;
    color: #c1cf9f;
  }
  .empty h2 {
    font-family: Georgia, serif;
    font-size: 27px;
    font-weight: 400;
  }
  .empty p {
    font-size: 12px;
    line-height: 1.8;
  }
  .empty small {
    font-size: 10px;
    color: #718c78;
  }
  .notice {
    padding: 10px 24px;
    background: #b7a86913;
    color: #c8c093;
    font-size: 11px;
  }
  .loading {
    padding: 8px 24px;
    font-size: 10px;
    color: #b8c79b;
  }
  .welcome {
    margin: auto;
    max-width: 610px;
    padding: 40px;
  }
  .welcome h1 {
    font-size: 48px;
  }
  .welcome p {
    color: #97ad97;
    line-height: 1.8;
  }
  .welcome form {
    margin: 32px 0;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .welcome label {
    font-size: 11px;
    color: #bbccac;
  }
  .welcome input,
  .settings textarea {
    background: #1d3328;
    border: 1px solid #b8cd9a44;
    border-radius: 7px;
    padding: 12px 14px;
  }
  .primary {
    border: 1px solid #c4d3a4;
    background: #c4d3a4;
    color: #1a2c21;
    border-radius: 6px;
    padding: 10px 16px;
    font-weight: 600;
  }
  .welcome code {
    display: block;
    overflow-wrap: anywhere;
    font-size: 10px;
    color: #b8cba0;
    line-height: 1.8;
  }
  .welcome small {
    display: block;
    color: #78927f;
    margin-top: 10px;
    font-size: 10px;
  }
  .welcome .user-code {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 34px;
    letter-spacing: 0.12em;
    color: #e5e8de;
    margin: 18px 0;
  }
  .welcome .starting {
    color: #c4d3a4;
  }
  .quiet {
    margin-top: 18px;
    background: none;
    border: 0;
    padding: 0;
    color: #97ad97;
    text-decoration: underline;
    font-size: 12px;
  }
  .overlay {
    position: fixed;
    inset: 0;
    background: #07150fc7;
    backdrop-filter: blur(4px);
    display: flex;
    align-items: flex-start;
    justify-content: center;
    padding: 15vh 20px;
    z-index: 20;
  }
  .palette,
  .settings {
    color: inherit;
    margin: 0 auto;
    top: 15vh;
    width: min(580px, 100%);
    background: #20362b;
    border: 1px solid #8ea57755;
    border-radius: 12px;
    box-shadow: 0 30px 100px #0009;
    overflow: hidden;
  }
  .palette {
    padding: 0;
  }
  dialog::backdrop {
    background: #07150fa0;
    backdrop-filter: blur(4px);
  }
  .palette-head {
    display: flex;
    align-items: center;
    padding: 17px 20px;
    gap: 13px;
    border-bottom: 1px solid #8ea57722;
  }
  .palette-head input {
    background: none;
    border: 0;
    outline: none;
    flex: 1;
    min-width: 0;
  }
  .palette-head > span {
    font-size: 22px;
    color: #acc393;
  }
  .palette-head button {
    background: none;
    border: 1px solid #8ea57733;
    border-radius: 4px;
    color: #9bb387;
    font-size: 10px;
    padding: 4px;
  }
  .palette-results {
    max-height: 42vh;
    overflow: auto;
    padding: 10px;
  }
  .palette-results button {
    width: 100%;
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 13px;
    background: none;
    border: 0;
    border-radius: 6px;
    text-align: left;
    color: #bacba6;
  }
  .palette-results button:hover,
  .palette-results button.highlighted {
    background: #b5c78d14;
  }
  .palette-results button > div {
    flex: 1;
  }
  .palette-results strong {
    font-size: 12px;
    display: block;
    font-weight: 500;
  }
  .palette-results small {
    font-size: 10px;
    color: #819d7c;
    display: block;
    margin-top: 4px;
  }
  .palette-results > p {
    padding: 12px;
    color: #92ab83;
  }
  .palette footer {
    padding: 13px 20px;
    border-top: 1px solid #8ea57722;
    color: #8da57e;
    font-size: 10px;
  }
  .settings {
    padding: 28px;
  }
  .settings h2 {
    font-family: Georgia, serif;
    font-size: 27px;
    font-weight: 400;
    margin: 0 0 15px;
  }
  .settings p {
    font-size: 12px;
    color: #a2b594;
    line-height: 1.8;
  }
  .settings label {
    display: flex;
    align-items: center;
    gap: 10px;
    color: #bdcfa8;
    font-size: 12px;
    margin: 18px 0 10px;
  }
  .settings textarea {
    width: 100%;
    resize: vertical;
    line-height: 1.8;
    font: 12px monospace;
  }
  .settings-actions {
    display: flex;
    justify-content: flex-end;
    gap: 12px;
    margin-top: 20px;
  }
  .settings-actions > button:not(.primary) {
    border: 0;
    background: none;
    color: #a3b595;
  }
  @media (max-width: 1120px) {
    .workspace {
      grid-template-columns: 220px minmax(300px, 1fr);
    }
    .context {
      display: none;
    }
    .edition {
      display: none;
    }
  }
  .back {
    display: none;
  }
  @media (max-width: 700px) {
    .workspace {
      grid-template-columns: minmax(0, 1fr);
    }
    .workspace.browsing .document,
    .workspace:not(.browsing) .sidebar {
      display: none;
    }
    .switch kbd,
    .document :global(.cm-editor .cm-gutters) {
      display: none;
    }
    .back {
      display: inline-block;
      background: none;
      border: 0;
      color: #c4d3a4;
      padding: 6px 10px 6px 0;
      font-size: 13px;
    }
    .top {
      padding: 0 14px;
    }
    .top-actions {
      gap: 8px;
    }
    .switch {
      gap: 8px;
    }
    .demo {
      display: none;
    }
    .avatar {
      display: none;
    }
    .document-toolbar {
      padding: 0 12px;
      flex-wrap: wrap;
      height: auto;
      min-height: 60px;
      padding-block: 7px;
    }
    .document-heading {
      padding: 25px 22px 18px;
    }
    h1 {
      font-size: 29px;
    }
    .sidebar-footer {
      padding: 14px 10px;
    }
    .document-footer {
      padding: 9px 12px;
      font-size: 8px;
      flex-wrap: wrap;
    }
    .vault-name {
      padding: 20px 10px;
    }
    .filter {
      margin: 0 8px;
    }
    .navtabs {
      padding: 16px 7px;
    }
    .brand strong {
      font-size: 16px;
    }
    .welcome h1 {
      font-size: 38px;
    }
  }
</style>
