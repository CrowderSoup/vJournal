<script lang="ts">
  import { tick, type Snippet } from 'svelte';
  import Icon from './Icon.svelte';
  import { modal } from './modal.ts';
  import {
    buildCollectionView,
    entryTitle,
    matchesTag,
    overlapNotes,
  } from './collections.ts';
  import type { Collection, Entry, SearchHit } from './types.ts';

  interface Props {
    /** The page's messages (+page.svelte's `messages`), under the top bar
     * as on the web. */
    messages?: Snippet;
    collection: Collection;
    /** A section to scroll to on opening (a note's crumb). */
    focusSection?: string;
    allCollections: Collection[];
    entries: Entry[];
    hitsById: Map<string, SearchHit>;
    onback: () => void;
    onopen: (entry: Entry) => void;
    onnewnote: (tag: string) => void;
    onedit: (collection: Collection) => void;
    onshare: (collection: Collection) => void;
    /** Remove the collection page; the sheet has already asked. */
    ondelete: (collection: Collection) => void;
    /** Archive it (true) or bring it back (false). */
    onarchive: (collection: Collection, archived: boolean) => void;
    /** Take these out of the collection (vTodo #609). */
    onremove: (entries: Entry[]) => void;
    busy: boolean;
  }

  let {
    messages,
    collection,
    focusSection = '',
    allCollections,
    entries,
    hitsById,
    onback,
    onopen,
    onnewnote,
    onedit,
    onshare,
    ondelete,
    onarchive,
    onremove,
    busy,
  }: Props = $props();

  // Select: every note, list and file with a checkbox, to take out in bulk,
  // as the web's /c/<id>/select.
  let selecting = $state(false);
  let picked = $state<Record<string, boolean>>({});

  let alsoId = $state<string | null>(null);
  let overlapMode = $state<'both' | 'only'>('both');
  let expandedSections = $state<Record<string, boolean>>({});
  let showMenu = $state(false);
  // Remove collection… opens its explanation in the sheet first, as the
  // web's <details class="confirm">.
  let confirmRemove = $state(false);

  $effect(() => {
    // Reset overlap selection when switching collections.
    void collection.id;
    alsoId = null;
    overlapMode = 'both';
    expandedSections = {};
    showMenu = false;
    confirmRemove = false;
    selecting = false;
    picked = {};
  });

  $effect(() => {
    // Opened at a section (a note's crumb): scroll to it once it's drawn.
    const key = focusSection;
    void collection.id;
    if (!key) return;
    void tick().then(() =>
      document
        .getElementById(`section-${key}`)
        ?.scrollIntoView({ block: 'start' }),
    );
  });

  const view = $derived(
    buildCollectionView(collection, allCollections, entries, hitsById),
  );
  // Each with the web's /c/<id>/select line under its title.
  const pickable = $derived([
    ...view.notes.map((n) => ({
      entry: n.entry,
      title: n.displayTitle,
      meta: [
        n.entry.modified_at ? `Edited ${formatDate(n.entry.modified_at)}` : '',
        ...n.tags.map((t) => `#${t}`),
      ]
        .filter(Boolean)
        .join(' · '),
    })),
    ...view.lists.map((l) => ({
      entry: l.entry,
      title: l.title,
      meta: `${l.done} of ${l.total} done`,
    })),
    ...view.files.map((f) => {
      const matched = f.tags.find((t) => matchesTag(t, collection.tag_key));
      return {
        entry: f.entry,
        title: f.name,
        meta: matched ? `Tagged #${matched}` : '',
      };
    }),
  ]);
  const chosen = $derived(pickable.filter((p) => picked[p.entry.id]));
  const isOwner = $derived(collection.role === 'owner');
  const hasRail = $derived(view.files.length > 0 || view.lists.length > 0);
  const activeOverlap = $derived(
    alsoId
      ? (view.overlaps.find((o) => o.collection.id === alsoId) ?? null)
      : null,
  );
  const filteredNotes = $derived(
    activeOverlap
      ? overlapNotes(
          view,
          activeOverlap.collection,
          entries,
          hitsById,
          overlapMode,
        )
      : [],
  );

  function formatDate(ms?: number): string {
    if (!ms) return '';
    const d = new Date(ms);
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  }
</script>

<main class="main">
  <div class="topbar sticky">
    <button
      class="round"
      aria-label="Back"
      onclick={() => {
        if (selecting) selecting = false;
        else onback();
      }}
    >
      <Icon name="back" />
    </button>
    {#if selecting}
      <!-- Select is its own page on the web (/c/<id>/select): Back leaves it. -->
      <span class="title">Select in {collection.name}</span>
      <span class="round ghost" aria-hidden="true"></span>
    {:else if isOwner}
      <span class="title muted">{collection.name}</span>
      <button
        class="round"
        aria-label="Share {collection.name}"
        onclick={() => onshare(collection)}
      >
        <Icon name="share" />
      </button>
      <button
        class="round"
        aria-label="Collection options"
        onclick={() => {
          confirmRemove = false;
          showMenu = true;
        }}
      >
        <Icon name="more" />
      </button>
    {:else}
      <span class="title muted">{collection.name}</span>
      <span class="round ghost" aria-hidden="true"></span>
    {/if}
  </div>
  {@render messages?.()}

  {#if showMenu && isOwner}<dialog
      class="sheet"
      use:modal
      oncancel={() => (showMenu = false)}
      onclick={(event) => {
        if (event.target === event.currentTarget) showMenu = false;
      }}
      aria-label="Collection options"
    >
      <p class="sheet-title">{collection.name}</p>
      <div class="sheet-actions">
        <button
          class="btn quiet"
          onclick={() => {
            showMenu = false;
            onedit(collection);
          }}><Icon name="edit" />Edit collection</button
        >
        <button
          class="btn quiet"
          onclick={() => {
            showMenu = false;
            selecting = true;
            picked = {};
          }}><Icon name="check" />Select to take out…</button
        >
        <button
          class="btn quiet"
          onclick={() => {
            showMenu = false;
            onshare(collection);
          }}><Icon name="share" />Share…</button
        >
        <button
          class="btn quiet"
          onclick={() => {
            showMenu = false;
            onarchive(collection, !collection.is_archived);
          }}
          >{collection.is_archived
            ? 'Unarchive collection'
            : 'Archive collection'}</button
        >
        <button
          class="btn danger"
          aria-expanded={confirmRemove}
          onclick={() => (confirmRemove = !confirmRemove)}
          ><Icon name="trash" />Remove collection…</button
        >
        {#if confirmRemove}
          <p class="muted" style="margin:8px 4px">
            Removes this collection page and stops sharing it as a collection.
            Your notes, lists, files and #{collection.tag} tags stay untouched.
          </p>
          <button
            class="btn solid-danger"
            onclick={() => {
              showMenu = false;
              ondelete(collection);
            }}>Remove “{collection.name}”</button
          >
        {/if}
      </div>
    </dialog>{/if}

  <div class="coll-page">
    {#if !selecting}<header class="coll-head">
        <div class="coll-head-main">
          <div class="coll-eyebrow">
            <span
              class="coll-dot"
              data-colour={collection.colour}
              aria-hidden="true"
            ></span>
            <span>Collection</span>
            <span>·</span>
            <code>#{collection.tag}</code>
            <span>·</span>
            <span
              >{view.notes.length}
              {view.notes.length === 1 ? 'note' : 'notes'}</span
            >
            {#if view.files.length}
              <span>·</span>
              <span
                >{view.files.length}
                {view.files.length === 1 ? 'file' : 'files'}</span
              >
            {/if}
            {#if view.lists.length}
              <span>·</span>
              <span
                >{view.lists.length}
                {view.lists.length === 1 ? 'list' : 'lists'}</span
              >
            {/if}
            {#if !isOwner}
              <span>·</span>
              <span
                >{collection.owner}'s{collection.role === 'read'
                  ? ' (read-only)'
                  : ''}</span
              >
            {:else if collection.shares.length}
              <span>·</span>
              <span>Shared with {collection.shares.length}</span>
            {/if}
          </div>
          <h1>{collection.name}</h1>
          {#if collection.description}
            <p class="coll-desc">{collection.description}</p>
          {/if}
        </div>
        {#if isOwner}
          <div class="coll-actions">
            <button class="coll-btn-quiet" onclick={() => onshare(collection)}>
              <Icon name="share" size="sm" />Share
            </button>
            <button
              class="coll-btn-primary"
              onclick={() => onnewnote(collection.tag)}
            >
              <Icon name="plus" size="sm" />New note
            </button>
          </div>
        {/if}
      </header>{/if}

    {#if selecting && !pickable.length}
      <p class="empty">Nothing in {collection.name} yet.</p>
    {:else if selecting}
      <section class="section">
        <div class="row" style="justify-content:space-between;margin:0 0 8px">
          <span class="label">In {collection.name}</span>
          <label class="pick-all"
            ><input
              type="checkbox"
              checked={pickable.length > 0 && chosen.length === pickable.length}
              indeterminate={chosen.length > 0 &&
                chosen.length < pickable.length}
              onchange={(event) => {
                const on = event.currentTarget.checked;
                picked = Object.fromEntries(
                  pickable.map((p) => [p.entry.id, on]),
                );
              }}
            /> Select all</label
          >
        </div>
        <div class="card">
          {#each pickable as p (p.entry.id)}
            <label class="row-link pick-row">
              <input
                type="checkbox"
                bind:checked={picked[p.entry.id]}
                aria-label="Select {p.title}"
              />
              <span class="badge" class:list={p.entry.kind === 'list'}
                ><Icon
                  name={p.entry.kind === 'list'
                    ? 'list'
                    : p.entry.kind === 'attachment'
                      ? 'file'
                      : 'note'}
                  size="sm"
                /></span
              >
              <span class="text"
                ><span class="title">{p.title}</span>{#if p.meta}<span
                    class="meta">{p.meta}</span
                  >{/if}</span
              >
            </label>
          {/each}
        </div>
        <div class="bulk-bar">
          <span class="bulk-count"
            >{chosen.length
              ? `${chosen.length} picked`
              : 'Pick what to take out'}</span
          >
          <button
            class="btn quiet"
            type="button"
            onclick={() => (selecting = false)}>Cancel</button
          >
          <button
            class="btn danger"
            type="button"
            disabled={!chosen.length || busy}
            onclick={() => {
              onremove(chosen.map((p) => p.entry));
              selecting = false;
              picked = {};
            }}>Take out of {collection.name}</button
          >
        </div>
        <p class="muted" style="margin:8px 4px">
          Taking something out removes #{collection.tag} and its section tags from
          it. Nothing is deleted.
        </p>
      </section>
    {:else}
      {#if view.overlaps.length}
        <div class="coll-overlap-bar" aria-label="Overlapping collections">
          <span class="coll-overlap-label">Also in</span>
          {#each view.overlaps as ov (ov.collection.id)}
            <button
              type="button"
              class="coll-chip"
              class:active={alsoId === ov.collection.id}
              onclick={() => {
                if (alsoId === ov.collection.id) {
                  alsoId = null;
                } else {
                  alsoId = ov.collection.id;
                  overlapMode = 'both';
                }
              }}
            >
              <span
                class="coll-dot"
                data-colour={ov.collection.colour}
                aria-hidden="true"
              ></span>
              <span>{ov.collection.name}</span>
              <span class="coll-chip-count">{ov.bothCount}</span>
              {#if alsoId === ov.collection.id}<span aria-hidden="true">×</span
                >{/if}
            </button>
          {/each}
          {#if activeOverlap}
            <div class="coll-seg" role="group" aria-label="Overlap mode">
              <button
                type="button"
                class:active={overlapMode === 'both'}
                onclick={() => (overlapMode = 'both')}
              >
                In both
              </button>
              <button
                type="button"
                class:active={overlapMode === 'only'}
                onclick={() => (overlapMode = 'only')}
              >
                {collection.name} only
              </button>
            </div>
          {/if}
        </div>
      {/if}

      {#if activeOverlap}
        {@const other = activeOverlap.collection}
        <section class="coll-venn-card" aria-label="Collection overlap">
          <svg class="coll-venn-svg" viewBox="0 0 210 124" aria-hidden="true">
            <circle
              cx="72"
              cy="54"
              r="46"
              fill="var(--coll-{collection.colour}-soft)"
              fill-opacity="0.72"
              stroke="var(--coll-{collection.colour})"
              stroke-width="2"
            />
            <circle
              cx="136"
              cy="54"
              r="46"
              fill="var(--coll-{other.colour}-soft)"
              fill-opacity="0.68"
              stroke="var(--coll-{other.colour})"
              stroke-width="2"
            />
            <text
              x="48"
              y="59"
              text-anchor="middle"
              font-size="16"
              font-weight="750"
              fill="var(--ink)">{activeOverlap.thisOnlyCount}</text
            >
            <text
              x="104"
              y="60"
              text-anchor="middle"
              font-size="18"
              font-weight="800"
              fill="var(--ink)">{activeOverlap.bothCount}</text
            >
            <text
              x="160"
              y="59"
              text-anchor="middle"
              font-size="16"
              font-weight="750"
              fill="var(--ink)">{activeOverlap.otherOnlyCount}</text
            >
            <text
              x="68"
              y="116"
              text-anchor="middle"
              font-size="12"
              font-weight="600"
              fill="var(--ink-soft)">{collection.name}</text
            >
            <text
              x="140"
              y="116"
              text-anchor="middle"
              font-size="12"
              font-weight="600"
              fill="var(--ink-soft)">{other.name}</text
            >
          </svg>
          <div class="coll-venn-copy">
            {#if overlapMode === 'only'}
              <h2>
                {filteredNotes.length}
                {filteredNotes.length === 1 ? 'note' : 'notes'} in {collection.name}
                only
              </h2>
              <p>
                Showing notes in {collection.name} that aren't tagged #{other.tag}.
                Switch to “In both” to see the {activeOverlap.bothCount} shared
                {activeOverlap.bothCount === 1 ? 'item' : 'items'}.
              </p>
            {:else}
              <h2>
                {activeOverlap.bothCount}
                {activeOverlap.bothCount === 1 ? 'item' : 'items'} in both {collection.name}
                and {other.name}
              </h2>
              <p>
                Tap a collection under “Also in” to see where they overlap. “{collection.name}
                only” shows the {activeOverlap.thisOnlyCount} that aren't in {other.name}.
                A note joins a collection by having its tag, so one note can sit
                in as many as it needs.
              </p>
            {/if}
          </div>
        </section>

        <section class="coll-section">
          <div class="coll-section-label">
            {overlapMode === 'only'
              ? `In ${collection.name} only`
              : `In ${collection.name} and ${other.name}`}
            <span>·</span>
            <span class="count">{filteredNotes.length}</span>
          </div>
          {#if filteredNotes.length}
            <div class="card">
              {#each filteredNotes as n (n.entry.id)}
                <button class="row-link" onclick={() => onopen(n.entry)}>
                  <span class="badge"><Icon name="note" size="sm" /></span>
                  <span class="text">
                    <span class="title">{n.displayTitle}</span>
                    <span class="meta">
                      {#if n.entry.modified_at}Edited {formatDate(
                          n.entry.modified_at,
                        )}{/if}
                      {#each n.tags as t (t)}
                        · #{t}{/each}
                    </span>
                  </span>
                  <Icon name="chevron" size="sm" />
                </button>
              {/each}
            </div>
          {:else}
            <p class="empty">No matching notes in this slice.</p>
          {/if}
        </section>
      {:else}
        <div class="coll-grid" class:has-rail={hasRail}>
          <div class="coll-col">
            {#if view.overviewEntry}
              {@const ov = view.overviewEntry}
              <section class="coll-section">
                <div class="coll-section-label">Overview</div>
                <button
                  type="button"
                  class="coll-overview"
                  style="text-align:left;cursor:pointer;width:100%"
                  data-colour={collection.colour}
                  onclick={() => onopen(ov)}
                >
                  <span class="coll-overview-head">
                    <Icon name="pin" size="sm" />{entryTitle(ov)}
                  </span>
                </button>
              </section>
            {/if}

            {#each view.sections as sec (sec.key)}
              {@const shown = expandedSections[sec.key]
                ? sec.items
                : sec.items.slice(0, 4)}
              <section class="coll-section" id="section-{sec.key}">
                <div class="coll-section-label">
                  {sec.label} <span>·</span>
                  <span class="count">{sec.items.length}</span>
                </div>
                <div class="card">
                  {#each shown as n (n.entry.id)}
                    <button class="row-link" onclick={() => onopen(n.entry)}>
                      <span class="badge"><Icon name="note" size="sm" /></span>
                      <span class="text">
                        <span class="title">{n.displayTitle}</span>
                        {#if n.entry.modified_at}
                          <span class="meta"
                            >Edited {formatDate(n.entry.modified_at)}</span
                          >
                        {/if}
                      </span>
                      <Icon name="chevron" size="sm" />
                    </button>
                  {/each}
                  {#if !expandedSections[sec.key] && sec.items.length > 4}
                    <button
                      type="button"
                      class="coll-show-all"
                      onclick={() =>
                        (expandedSections = {
                          ...expandedSections,
                          [sec.key]: true,
                        })}
                    >
                      Show all {sec.items.length}
                    </button>
                  {/if}
                </div>
              </section>
            {/each}

            {#if view.unsectioned.length}
              {@const shown = expandedSections['__unsectioned']
                ? view.unsectioned
                : view.unsectioned.slice(0, 8)}
              <section class="coll-section">
                <div class="coll-section-label">
                  {view.sections.length ? 'General' : 'Notes'} <span>·</span>
                  <span class="count">{view.unsectioned.length}</span>
                </div>
                <div class="card">
                  {#each shown as n (n.entry.id)}
                    <button class="row-link" onclick={() => onopen(n.entry)}>
                      <span class="badge"><Icon name="note" size="sm" /></span>
                      <span class="text">
                        <span class="title">{n.displayTitle}</span>
                        {#if n.entry.modified_at}
                          <span class="meta"
                            >Edited {formatDate(n.entry.modified_at)}</span
                          >
                        {/if}
                      </span>
                      <Icon name="chevron" size="sm" />
                    </button>
                  {/each}
                  {#if !expandedSections['__unsectioned'] && view.unsectioned.length > 8}
                    <button
                      type="button"
                      class="coll-show-all"
                      onclick={() =>
                        (expandedSections = {
                          ...expandedSections,
                          __unsectioned: true,
                        })}
                    >
                      Show all {view.unsectioned.length}
                    </button>
                  {/if}
                </div>
              </section>
            {/if}

            {#if !view.overviewEntry && !view.sections.length && !view.unsectioned.length && !view.files.length && !view.lists.length}
              <p class="empty">
                Nothing in {collection.name} yet. Tag any note, list or file with
                <code>#{collection.tag}</code> (or nested tags like
                <code>#{collection.tag}/spec</code> for sections) and it will show
                up here.
              </p>
            {/if}
          </div>

          {#if hasRail}
            <aside class="coll-col" aria-label="Files and lists">
              {#if view.files.length}
                <section class="coll-section">
                  <div class="coll-section-label">
                    Files <span>·</span>
                    <span class="count">{view.files.length}</span>
                  </div>
                  <div class="card">
                    {#each view.files as f (f.entry.id)}
                      {@const matched = f.tags.find((t) =>
                        matchesTag(t, collection.tag_key),
                      )}
                      <button class="row-link" onclick={() => onopen(f.entry)}>
                        <span class="badge">
                          <Icon name={f.isImage ? 'image' : 'file'} size="sm" />
                        </span>
                        <span class="text">
                          <span class="title">{f.name}</span>
                          <span class="meta">
                            <!-- The tag that put it here, as the web's
                                 matched_tag; native has no embedded-only files. -->
                            {matched ? `Tagged #${matched}` : 'File'}
                          </span>
                        </span>
                      </button>
                    {/each}
                  </div>
                </section>
              {/if}

              {#if view.lists.length}
                <section class="coll-section">
                  <div class="coll-section-label">
                    Lists <span>·</span>
                    <span class="count">{view.lists.length}</span>
                  </div>
                  <div class="card">
                    {#each view.lists as lst (lst.entry.id)}
                      <button
                        class="row-link"
                        onclick={() => onopen(lst.entry)}
                      >
                        <span class="badge list">
                          <Icon name="list" size="sm" />
                        </span>
                        <span class="text">
                          <span class="title">{lst.title}</span>
                          <span class="meta"
                            >{lst.done} of {lst.total} done</span
                          >
                        </span>
                      </button>
                    {/each}
                  </div>
                </section>
              {/if}
            </aside>
          {/if}
        </div>
      {/if}
    {/if}
  </div>
</main>
