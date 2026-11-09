<script lang="ts">
  import type { Tree } from './tree';
  import type { Entry } from './types';
  let {
    tree,
    selected,
    onopen,
  }: { tree: Tree; selected: string; onopen: (entry: Entry) => void } =
    $props();
</script>

{#snippet branch(node: Tree)}
  {#each node.children as child (child.path)}
    <details open>
      <summary>{child.label}</summary>
      <div class="children">{@render branch(child)}</div>
    </details>
  {/each}
  {#each node.files as entry (entry.id)}
    <button
      class:active={selected === entry.path}
      onclick={() => onopen(entry)}
      title={entry.path}
      disabled={entry.kind === 'attachment'}
      ><span class="icon"
        >{entry.kind === 'list'
          ? '☑'
          : entry.kind === 'attachment'
            ? '↳'
            : '◧'}</span
      ><span class="label">{entry.title || entry.path.split('/').at(-1)}</span
      >{#if !entry.local}<span class="cloud" title="Downloads on open">↓</span
        >{/if}{#if entry.role === 'read'}<span class="cloud" title="Read-only"
          >◌</span
        >{/if}</button
    >
  {/each}
{/snippet}
<nav aria-label="Vault files">{@render branch(tree)}</nav>

<style>
  nav {
    padding: 8px 10px 20px;
  }
  details {
    margin: 4px 0;
  }
  summary {
    padding: 9px 10px;
    cursor: pointer;
    color: #a4b7a8;
    font-size: 11px;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    overflow-wrap: anywhere;
  }
  .children {
    padding-left: 10px;
  }
  button {
    width: 100%;
    display: flex;
    align-items: center;
    gap: 9px;
    padding: 9px 10px;
    border: 1px solid transparent;
    background: none;
    border-radius: 7px;
    text-align: left;
    color: #b9c5ba;
    font-size: 12px;
    font-family: inherit;
    cursor: pointer;
  }
  button:hover {
    background: #ffffff05;
  }
  button.active {
    background: #c4d3a411;
    color: #e3ebc7;
    border-color: #c4d3a421;
  }
  .icon {
    font-size: 14px;
    opacity: 0.6;
  }
  .label {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .cloud {
    margin-left: auto;
    font-size: 11px;
    color: #8d9f92;
  }
  button:disabled {
    opacity: 0.45;
    cursor: not-allowed;
  }
</style>
