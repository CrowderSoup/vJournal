<script lang="ts">
  // The vault's folders and notes, in the web app's sidebar style. Folders
  // start closed, except those holding the open note, or all while filtering.
  import Icon from './Icon.svelte';
  import type { Tree } from './tree';
  import type { Entry } from './types';
  let {
    tree,
    selected,
    expand = false,
    onopen,
  }: {
    tree: Tree;
    selected: string;
    expand?: boolean;
    onopen: (entry: Entry) => void;
  } = $props();
  const name = (entry: Entry) =>
    entry.title ||
    entry.path
      .split('/')
      .at(-1)!
      .replace(/\.(md|list)$/, '');
</script>

{#snippet branch(node: Tree)}
  {#each node.children as child (child.path)}
    <details open={expand || selected.startsWith(child.path + '/')}>
      <summary class="frame-link"
        ><Icon name="folder" size="sm" tone="copper" /><span class="name"
          >{child.label}</span
        ><span class="frame-count">{child.files.length || ''}</span></summary
      >
      <div class="children">{@render branch(child)}</div>
    </details>
  {/each}
  {#each node.files as entry (entry.id)}
    <button
      class="frame-link"
      aria-current={selected === entry.path ? 'page' : undefined}
      onclick={() => onopen(entry)}
      title={entry.path}
      disabled={entry.kind === 'attachment'}
      ><Icon
        name={entry.kind === 'list'
          ? 'list'
          : entry.kind === 'attachment'
            ? 'share'
            : 'note'}
        size="sm"
        tone={entry.kind === 'list' ? 'teal' : ''}
      /><span class="name">{name(entry)}</span>{#if !entry.local}<span
          class="frame-count"
          title="Downloads when opened"><Icon name="cloud" size="sm" /></span
        >{/if}{#if entry.role === 'read'}<span
          class="frame-count"
          title="Read-only"><Icon name="lock" size="sm" /></span
        >{/if}</button
    >
  {/each}
{/snippet}
<nav aria-label="Vault files">{@render branch(tree)}</nav>

<style>
  nav {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  summary {
    list-style: none;
    cursor: pointer;
  }
  summary::-webkit-details-marker {
    display: none;
  }
  .children {
    display: flex;
    flex-direction: column;
    gap: 2px;
    margin-left: 18px;
    padding-left: 8px;
    border-left: 1px solid var(--line);
  }
  button:disabled {
    opacity: 0.55;
  }
</style>
