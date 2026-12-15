<script lang="ts">
  // The Inbox (vTodo #609): your notes and lists that aren't in a collection
  // yet, to file in bulk. The web's /inbox/ has the same markup
  // (server/templates/web/inbox.html) and rules (collections.ts).
  import type { Snippet } from 'svelte';
  import Icon from './Icon.svelte';
  import { cleanSection, entryTitle } from './collections.ts';
  import type { Collection, Entry, SearchHit } from './types.ts';

  interface Props {
    /** The page's messages (+page.svelte's `messages`), under the top bar
     * as on the web. */
    messages?: Snippet;
    items: Entry[];
    hitsById: Map<string, SearchHit>;
    collections: Collection[];
    busy: boolean;
    onback: () => void;
    onopen: (entry: Entry) => void;
    onfile: (entries: Entry[], collection: Collection, section: string) => void;
    onnewcollection: () => void;
  }

  let {
    messages,
    items,
    hitsById,
    collections,
    busy,
    onback,
    onopen,
    onfile,
    onnewcollection,
  }: Props = $props();

  let picked = $state<Record<string, boolean>>({});
  let collectionId = $state('');
  let section = $state('');
  let problem = $state('');

  const chosen = $derived(items.filter((e) => picked[e.id]));
  const allPicked = $derived(
    items.length > 0 && chosen.length === items.length,
  );
  const target = $derived(
    collections.find((c) => c.id === collectionId) ?? collections[0] ?? null,
  );

  $effect(() => {
    if (!collections.some((c) => c.id === collectionId))
      collectionId = collections[0]?.id ?? '';
  });

  $effect(() => {
    // Forget picks for rows that left the Inbox (filed, deleted).
    const ids = new Set(items.map((e) => e.id));
    for (const id of Object.keys(picked)) if (!ids.has(id)) delete picked[id];
  });

  function toggleAll() {
    const next = !allPicked;
    picked = Object.fromEntries(items.map((e) => [e.id, next]));
  }

  function file(event: SubmitEvent) {
    event.preventDefault();
    problem = '';
    const sec = cleanSection(section);
    if (sec === null) {
      problem = 'A section is one word: letters, numbers, - or _.';
      return;
    }
    if (!target || !chosen.length) return;
    onfile(chosen, target, sec);
    section = '';
  }

  function edited(ms?: number): string {
    if (!ms) return '';
    return new Date(ms).toLocaleDateString(undefined, {
      month: 'short',
      day: 'numeric',
    });
  }
</script>

<main class="main">
  <div class="topbar sticky">
    <button class="round" aria-label="Back" onclick={onback}>
      <Icon name="back" />
    </button>
    <span class="title">Inbox</span>
    <span class="round ghost" aria-hidden="true"></span>
  </div>
  {@render messages?.()}
  <p class="muted" style="margin:4px 0 12px">
    Notes and lists that aren't in a collection yet. Daily notes, Dreams,
    templates, agent memories and notes on list items stay out of here.
  </p>
  {#if items.length}
    <form onsubmit={file}>
      <div class="section">
        <div class="row" style="justify-content:space-between;margin:0 0 8px">
          <span class="label">To file · {items.length}</span>
          <label class="pick-all"
            ><input
              type="checkbox"
              checked={allPicked}
              indeterminate={chosen.length > 0 && !allPicked}
              onchange={toggleAll}
            /> Select all</label
          >
        </div>
        <div class="card">
          {#each items as item (item.id)}
            {@const tags = hitsById.get(item.id)?.tags ?? []}
            <label class="row-link pick-row">
              <input
                type="checkbox"
                bind:checked={picked[item.id]}
                aria-label="Select {entryTitle(item)}"
              />
              <span class="badge" class:list={item.kind === 'list'}
                ><Icon
                  name={item.kind === 'list' ? 'list' : 'note'}
                  size="sm"
                /></span
              >
              <span class="text"
                ><span class="title">{entryTitle(item)}</span><span class="meta"
                  >{item.modified_at
                    ? `Edited ${edited(item.modified_at)}`
                    : item.kind === 'list'
                      ? 'List'
                      : 'Note'}{#each tags as t (t)}
                    · #{t}{/each}</span
                ></span
              >
              <button
                type="button"
                class="round small ghost"
                aria-label="Open {entryTitle(item)}"
                onclick={(event) => {
                  event.preventDefault();
                  onopen(item);
                }}><Icon name="chevron" size="sm" /></button
              >
            </label>
          {/each}
        </div>
      </div>
      {#if collections.length}
        <div class="bulk-bar">
          <span class="bulk-count"
            >{chosen.length
              ? `${chosen.length} picked`
              : 'Pick notes and lists'}</span
          >
          <select bind:value={collectionId} aria-label="Collection">
            {#each collections as c (c.id)}<option value={c.id}>{c.name}</option
              >{/each}
          </select>
          <input
            type="text"
            bind:value={section}
            placeholder="Section (optional)"
            aria-label="Section (optional)"
            autocomplete="off"
          />
          <button class="btn" type="submit" disabled={!chosen.length || busy}
            >Add to collection</button
          >
        </div>
        {#if problem}<p class="error" role="alert">{problem}</p>{/if}
      {:else}
        <p class="empty">
          You don't have a collection yet.
          <button type="button" class="btn quiet" onclick={onnewcollection}
            >Make one</button
          > to file these.
        </p>
      {/if}
    </form>
  {:else}
    <p class="empty">Nothing to file. Everything is in a collection.</p>
  {/if}
</main>
