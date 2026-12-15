<script lang="ts">
  import type { Snippet } from 'svelte';
  import Icon from './Icon.svelte';
  import { allTagsSummary } from './collections.ts';
  import type { Collection, Entry, SearchHit } from './types.ts';

  interface Props {
    /** The page's messages (+page.svelte's `messages`), under the top bar
     * as on the web. */
    messages?: Snippet;
    entries: Entry[];
    hitsById: Map<string, SearchHit>;
    collections: Collection[];
    onback: () => void;
    onsearchtag: (tag: string) => void;
    onopencollection: (id: string) => void;
    onmakecollection: (tag: string) => void;
    onnewcollection: () => void;
  }

  let {
    messages,
    entries,
    hitsById,
    collections,
    onback,
    onsearchtag,
    onopencollection,
    onmakecollection,
    onnewcollection,
  }: Props = $props();

  const rows = $derived(allTagsSummary(entries, hitsById, collections));
</script>

<main class="main">
  <div class="topbar sticky">
    <button class="round" aria-label="Back" onclick={onback}>
      <Icon name="back" />
    </button>
    <span class="title">Tags</span>
    <span class="round ghost" aria-hidden="true"></span>
  </div>
  {@render messages?.()}

  <div
    class="page-head"
    style="display:flex;align-items:flex-end;justify-content:space-between;gap:12px;flex-wrap:wrap"
  >
    <div>
      <h1>Tags</h1>
      <p class="muted">
        Tags stay tags until you make one a collection. Nothing gets a page on
        its own.
      </p>
    </div>
    <button type="button" class="coll-btn-primary" onclick={onnewcollection}>
      <Icon name="plus" size="sm" />New collection
    </button>
  </div>

  {#if rows.length}
    <div class="card">
      {#each rows as row (row.key)}
        <div class="tag-list-row">
          <button
            type="button"
            class="tag-list-main"
            style="background:none;border:0;padding:0;text-align:left;cursor:pointer;font:inherit"
            onclick={() => onsearchtag(row.name)}
          >
            {#if row.collection}
              <span
                class="coll-dot"
                data-colour={row.collection.colour}
                aria-hidden="true"
              ></span>
            {/if}
            <span>#{row.name}</span>
          </button>
          <span class="tag-list-meta">
            {[
              row.notesCount
                ? `${row.notesCount} ${row.notesCount === 1 ? 'note' : 'notes'}`
                : '',
              row.filesCount
                ? `${row.filesCount} ${row.filesCount === 1 ? 'file' : 'files'}`
                : '',
              row.listsCount
                ? `${row.listsCount} ${row.listsCount === 1 ? 'list' : 'lists'}`
                : '',
            ]
              .filter(Boolean)
              .join(' · ')}
          </span>
          {#if row.collection}
            <button
              type="button"
              class="tag-list-cta"
              title={row.collection.name}
              onclick={() => onopencollection(row.collection!.id)}
            >
              <span
                class="coll-dot"
                data-colour={row.collection.colour}
                aria-hidden="true"
              ></span>
              <span class="tag-list-cta-name">{row.collection.name}</span>
            </button>
          {:else}
            <button
              type="button"
              class="tag-list-cta"
              onclick={() => onmakecollection(row.name)}
            >
              <Icon name="plus" size="sm" />Make a collection
            </button>
          {/if}
        </div>
      {/each}
    </div>
  {:else}
    <p class="empty">
      No tags yet. Notes with #tags, or tags in their frontmatter, show up here.
    </p>
  {/if}
</main>
