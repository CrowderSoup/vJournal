<script lang="ts">
  import { VALID_COLOURS, entryTitle } from './collections.ts';
  import type { Collection, Entry } from './types.ts';

  interface Props {
    mode: 'create' | 'edit' | 'share';
    initialTag?: string;
    collection?: Collection | null;
    noteEntries: Entry[];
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
      hidePrefix = '';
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

<div
  class="modal-backdrop"
  role="presentation"
  onclick={(e) => {
    if (e.target === e.currentTarget) onclose();
  }}
>
  <div class="modal-dialog" role="dialog" aria-modal="true">
    <form class="stack" onsubmit={submitForm}>
      {#if mode === 'share' && collection}
        <h2>Share {collection.name}</h2>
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
        <h2>
          {#if mode === 'edit'}
            Edit {collection?.name}
          {:else if initialTag}
            Make #{initialTag} a collection
          {:else}
            New collection
          {/if}
        </h2>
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
          />
          <span class="muted" style="font-size:.82rem">
            Hides the prefix inside the collection without renaming anything.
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
