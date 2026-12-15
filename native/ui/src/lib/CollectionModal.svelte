<script lang="ts">
  import { untrack } from 'svelte';
  import {
    VALID_COLOURS,
    detectPrefix,
    entryTitle,
    matchesTag,
  } from './collections.ts';
  import { isHidden } from './tabs.ts';
  import type { Collection, Entry, SearchHit } from './types.ts';

  interface Props {
    mode: 'create' | 'edit' | 'share';
    initialTag?: string;
    collection?: Collection | null;
    /** The overview note's choices: your notes, newest first (the web's
     * _own_note_options). */
    noteEntries: Entry[];
    /** Every entry and its tags, for what a new collection's tag holds. */
    entries: Entry[];
    hitsById: Map<string, SearchHit>;
    busy?: boolean;
    error?: string;
    onclose: () => void;
    onsave: (payload: {
      tag: string;
      name: string;
      colour: string;
      description: string;
      overview_note_id: string | null;
      hide_prefix: string;
    }) => void;
    onshare?: (username: string, role: string) => void;
    onunshare?: (username: string) => void;
  }

  let {
    mode,
    initialTag = '',
    collection = null,
    noteEntries,
    entries,
    hitsById,
    busy = false,
    error = '',
    onclose,
    onsave,
    onshare,
    onunshare,
  }: Props = $props();

  let tag = $state('');
  let name = $state('');
  let colour = $state('teal');
  let description = $state('');
  let overviewNoteId = $state('');
  let hidePrefix = $state('');
  let shareUsername = $state('');
  let shareRole = $state('edit');

  // Your notes, lists and files the tag being typed would bring in, as the
  // web says under "Make #tag a collection".
  function tagged(raw: string) {
    const key = raw.trim().replace(/^#/, '');
    const found = { notes: [] as Entry[], files: 0, lists: 0 };
    if (!key) return found;
    for (const e of entries) {
      if (e.role !== 'owner' || isHidden(e)) continue;
      if (!(hitsById.get(e.id)?.tags ?? []).some((t) => matchesTag(t, key)))
        continue;
      if (e.kind === 'note') found.notes.push(e);
      else if (e.kind === 'list') found.lists++;
      else found.files++;
    }
    return found;
  }
  const holds = $derived(mode === 'create' ? tagged(tag) : null);
  const plural = (n: number, word: string) =>
    `${n} ${word}${n === 1 ? '' : 's'}`;
  const sub = $derived.by(() => {
    if (mode === 'edit' && collection) return `Tag: #${collection.tag}`;
    if (!holds) return '';
    if (!tag.trim())
      return 'A collection gives a tag its own home page. Any note, list or file with this tag joins automatically.';
    const parts = [
      holds.notes.length ? plural(holds.notes.length, 'note') : '',
      holds.files ? plural(holds.files, 'file') : '',
      holds.lists ? plural(holds.lists, 'list') : '',
    ].filter(Boolean);
    return parts.length
      ? `${parts.join(' and ')} already ${holds.notes.length + holds.files + holds.lists === 1 ? 'has' : 'have'} this tag. They'll all be in it.`
      : 'Any note, list or file with this tag will appear here.';
  });

  $effect(() => {
    if (mode === 'edit' && collection) {
      tag = collection.tag;
      name = collection.name;
      colour = collection.colour || 'teal';
      description = collection.description || '';
      overviewNoteId = collection.overview_note_id ?? '';
      hidePrefix = collection.hide_prefix || '';
    } else if (mode === 'create') {
      tag = initialTag;
      name = initialTag ? (initialTag.split('/').at(-1) ?? initialTag) : '';
      colour = 'teal';
      description = '';
      overviewNoteId = '';
      // The prefix its notes share, suggested once, as the web's form does.
      hidePrefix = untrack(() =>
        initialTag
          ? detectPrefix(tagged(initialTag).notes.map(entryTitle).sort(), name)
          : '',
      );
    } else {
      shareUsername = '';
      shareRole = 'edit';
    }
  });

  function submitForm(event: SubmitEvent) {
    event.preventDefault();
    if (mode === 'share') {
      if (shareUsername.trim() && onshare) {
        onshare(shareUsername.trim(), shareRole);
        shareUsername = '';
      }
      return;
    }
    onsave({
      tag: tag.trim().replace(/^#/, ''),
      name: name.trim(),
      colour,
      description: description.trim(),
      overview_note_id: overviewNoteId || null,
      hide_prefix: hidePrefix,
    });
  }
</script>

<svelte:window
  onkeydown={(event) => {
    if (event.key === 'Escape') onclose();
  }}
/>

<div
  class="modal-backdrop"
  role="presentation"
  onclick={(e) => {
    if (e.target === e.currentTarget) onclose();
  }}
>
  <div
    class="modal-dialog"
    role="dialog"
    aria-modal="true"
    aria-labelledby="collection-modal-title"
  >
    <form class="stack" onsubmit={submitForm}>
      {#if mode === 'share' && collection}
        <h2 id="collection-modal-title">Share {collection.name}</h2>
        <p class="modal-sub">
          Every note, list and file tagged #{collection.tag} is shared with these
          people, including ones tagged later.
        </p>
        {#if error}<p class="error">{error}</p>{/if}
        {#if collection.shares.length}
          <div class="card">
            {#each collection.shares as s (s.username)}
              <div class="row-link">
                <span class="text">
                  <span class="title">{s.display_name || s.username}</span>
                  <span class="meta"
                    >{s.role === 'read' ? 'Can view' : 'Can edit'}</span
                  >
                </span>
                <button
                  type="button"
                  class="btn danger"
                  disabled={busy}
                  onclick={() => onunshare?.(s.username)}
                >
                  Remove
                </button>
              </div>
            {/each}
          </div>
        {:else}
          <p class="muted" style="margin:0">
            Only you can see this collection.
          </p>
        {/if}
        <label class="field">
          <span>Add someone (vJournal username)</span>
          <input
            type="text"
            bind:value={shareUsername}
            placeholder="avery"
            required
            autocomplete="off"
          />
        </label>
        <label class="field">
          <span>Access</span>
          <select bind:value={shareRole}>
            <option value="edit">Can edit</option>
            <option value="read">Can view</option>
          </select>
        </label>
        <div class="modal-actions">
          <button type="button" class="btn quiet" onclick={onclose}>Done</button
          >
          <button type="submit" class="btn" disabled={busy}>Share</button>
        </div>
      {:else}
        <h2 id="collection-modal-title">
          {#if mode === 'edit'}
            Edit {collection?.name}
          {:else if initialTag}
            Make #{initialTag} a collection
          {:else}
            New collection
          {/if}
        </h2>
        {#if sub}<p class="modal-sub">{sub}</p>{/if}
        {#if error}<p class="error">{error}</p>{/if}

        {#if mode === 'create'}
          <label class="field">
            <span>Tag</span>
            <input
              type="text"
              bind:value={tag}
              placeholder="vfitness"
              required
              autocomplete="off"
              autocapitalize="none"
              spellcheck="false"
            />
          </label>
        {/if}

        <label class="field">
          <span>Name</span>
          <input
            type="text"
            bind:value={name}
            placeholder="vFitness"
            required
            maxlength="120"
            autocomplete="off"
          />
        </label>

        <div class="field">
          <span>Colour</span>
          <div class="swatch-row">
            {#each VALID_COLOURS as c (c)}
              <button
                type="button"
                class="swatch"
                data-colour={c}
                aria-label={c}
                aria-pressed={colour === c}
                onclick={() => (colour = c)}
              ></button>
            {/each}
          </div>
        </div>

        <label class="field">
          <span>Description (optional)</span>
          <input
            type="text"
            bind:value={description}
            placeholder="Specs, code notes and run records…"
            maxlength="1000"
          />
        </label>

        <label class="field">
          <span>Overview note (optional)</span>
          <select bind:value={overviewNoteId}>
            <option value="">None</option>
            {#each noteEntries as n (n.id)}
              <option value={n.id}>{entryTitle(n)}</option>
            {/each}
          </select>
        </label>

        <label class="field">
          <span>Hide title prefix inside this collection (optional)</span>
          <input
            type="text"
            bind:value={hidePrefix}
            placeholder="vFitness - "
            maxlength="120"
            autocomplete="off"
          />
          <span class="muted" style="font-size:.84rem">
            For example, “vFitness - spec-ops” shows as “spec-ops”. Nothing is
            renamed.
          </span>
        </label>

        <div class="modal-actions">
          <button type="button" class="btn quiet" onclick={onclose}
            >Cancel</button
          >
          <button type="submit" class="btn" disabled={busy}>
            {mode === 'edit' ? 'Save changes' : 'Make collection'}
          </button>
        </div>
      {/if}
    </form>
  </div>
</div>
