<script lang="ts">
  // Who a list or a collection is shared with, and sharing it: the web's
  // Share page (server/templates/web/share.html) as a sheet over the page.
  import type { CollectionShare } from './types.ts';

  interface Props {
    name: string;
    about: string;
    /** null until the server has answered. */
    shares: CollectionShare[] | null;
    busy?: boolean;
    error?: string;
    onclose: () => void;
    /** True once it's shared, so the name typed can go. */
    onshare: (username: string, role: string) => Promise<boolean>;
    onunshare: (username: string) => void;
  }
  let {
    name,
    about,
    shares,
    busy = false,
    error = '',
    onclose,
    onshare,
    onunshare,
  }: Props = $props();

  let username = $state('');
  let role = $state('edit');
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
    aria-labelledby="share-modal-title"
  >
    <form
      class="stack"
      onsubmit={async (event) => {
        event.preventDefault();
        const who = username.trim();
        if (who && (await onshare(who, role))) username = '';
      }}
    >
      <h2 id="share-modal-title">Share {name}</h2>
      <p class="modal-sub">{about}</p>
      {#if error}<p class="error" role="alert">{error}</p>{/if}
      {#if shares?.length}
        <div class="card">
          {#each shares as s (s.username)}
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
                onclick={() => onunshare(s.username)}
              >
                Remove
              </button>
            </div>
          {/each}
        </div>
      {:else if shares}
        <p class="muted" style="margin:0">Only you can see this.</p>
      {:else if !error}
        <p class="muted" style="margin:0" role="status">Looking…</p>
      {/if}
      <label class="field">
        <span>Their vJournal username</span>
        <input
          type="text"
          bind:value={username}
          placeholder="avery"
          required
          autocomplete="off"
          autocapitalize="none"
          spellcheck="false"
        />
      </label>
      <label class="field">
        <span>Access</span>
        <select bind:value={role}>
          <option value="edit">Can edit</option>
          <option value="read">Can view</option>
        </select>
      </label>
      <p class="muted" style="margin:0">
        They need to have signed in to vJournal once.
      </p>
      <div class="modal-actions">
        <button type="button" class="btn quiet" onclick={onclose}>Done</button>
        <button type="submit" class="btn" disabled={busy}>Share</button>
      </div>
    </form>
  </div>
</div>
