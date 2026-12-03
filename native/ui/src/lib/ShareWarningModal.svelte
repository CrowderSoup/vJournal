<script lang="ts">
  import Icon from './Icon.svelte';
  import type { Collection } from './types.ts';

  interface Props {
    itemTitle: string;
    itemKind: string;
    collections: Collection[];
    oncancel: () => void;
    onconfirm: () => void;
  }

  let { itemTitle, itemKind, collections, oncancel, onconfirm }: Props =
    $props();

  const people = $derived.by(() => {
    const map = new Map<
      string,
      { username: string; display_name: string; role: string }
    >();
    for (const c of collections) {
      for (const s of c.shares) {
        if (!map.has(s.username)) map.set(s.username, s);
      }
    }
    return [...map.values()];
  });
</script>

<div
  class="modal-backdrop"
  role="presentation"
  onclick={(e) => {
    if (e.target === e.currentTarget) oncancel();
  }}
>
  <div
    class="modal-dialog"
    role="dialog"
    aria-modal="true"
    aria-labelledby="sw-native-title"
  >
    <div class="share-warn-icon" aria-hidden="true">
      <Icon name="people" />
    </div>
    <h2 id="sw-native-title">This will share “{itemTitle}”</h2>
    <p class="modal-sub">
      {#if collections.length === 1}
        #{collections[0].tag} is a shared collection. Adding the tag puts this
        {itemKind} in it, and everyone {collections[0].name} is shared with will see
        it.
      {:else}
        Adding these tags puts this {itemKind} in shared collections ({collections
          .map((c) => c.name)
          .join(', ')}), and everyone they're shared with will see it.
      {/if}
    </p>
    <div class="share-warn-box">
      <div class="share-warn-avatars" aria-hidden="true">
        {#each people.slice(0, 4) as p (p.username)}
          <span class="share-warn-avatar">
            {(p.display_name || p.username).slice(0, 1).toUpperCase()}
          </span>
        {/each}
      </div>
      <span class="share-warn-text">
        {people.map((p) => p.display_name || p.username).join(', ')} · {people.length}
        {people.length === 1 ? 'person' : 'people'}
      </span>
    </div>
    <p class="muted" style="margin:0;font-size:.88rem">
      Removing the tag later stops sharing it, unless it's also shared another
      way.
    </p>
    <div class="modal-actions">
      <button type="button" class="btn quiet" onclick={oncancel}
        >Don't add</button
      >
      <button type="button" class="btn" onclick={onconfirm}
        >Add and share</button
      >
    </div>
  </div>
</div>
