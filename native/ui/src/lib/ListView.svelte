<script lang="ts">
  // A list the way the web app shows one: sections of round ticks, and a box
  // to add an item. Changes are edits to the buffer, saved like any note.
  import Icon from './Icon.svelte';
  import { addListItem, listRows, toggleListLine } from './list';
  let {
    value,
    readonly = false,
    onchange,
  }: {
    value: string;
    readonly?: boolean;
    onchange: (value: string) => void;
  } = $props();
  const rows = $derived(listRows(value));
  const groups = $derived.by(() => {
    const out: { name: string; rows: typeof rows }[] = [];
    for (const row of rows) {
      const last = out.at(-1);
      if (last && last.name === row.section) last.rows.push(row);
      else out.push({ name: row.section, rows: [row] });
    }
    return out;
  });
  const sections = $derived([
    ...new Set(rows.map((row) => row.section).filter(Boolean)),
  ]);
  const complete = $derived(rows.filter((row) => row.checked).length);
  let text = $state('');
  let section = $state('');
  function add(event: SubmitEvent) {
    event.preventDefault();
    if (!text.trim()) return;
    onchange(addListItem(value, section, text));
    text = '';
  }
</script>

<div class="list">
  <p class="muted progress">
    {complete} of {rows.length} done{#if readonly}
      · read-only{/if}
  </p>
  {#each groups as group, index (index)}
    <div class="group">
      {#if group.name}<span class="label">{group.name}</span
        >{:else if index > 0}<span class="label">Other</span>{/if}
      <ul class="card">
        {#each group.rows as row (row.line)}
          <li class:checked={row.checked}>
            <button
              class="tick"
              aria-pressed={row.checked}
              disabled={readonly}
              onclick={() =>
                onchange(toggleListLine(value, row.line, !row.checked))}
              ><span class="box"></span><span class="text">{row.text}</span
              ></button
            >
          </li>
        {/each}
      </ul>
    </div>
  {/each}
  {#if rows.length === 0}<p class="empty">Nothing on this list yet.</p>{/if}
  {#if !readonly}
    <form class="add card" onsubmit={add}>
      {#if sections.length}<label class="add-to"
          ><span>Add to</span><select bind:value={section} aria-label="Section"
            ><option value="">No section</option
            >{#each sections as name (name)}<option>{name}</option
              >{/each}</select
          ></label
        >{/if}
      <div class="add-line">
        <input
          type="text"
          bind:value={text}
          placeholder="Add an item"
          aria-label="New item"
          enterkeyhint="done"
          autocomplete="off"
        /><button type="submit" aria-label="Add" disabled={!text.trim()}
          ><Icon name="plus" /></button
        >
      </div>
    </form>
  {/if}
</div>

<style>
  .list {
    display: grid;
    gap: 16px;
  }
  .progress {
    margin: 0 6px;
  }
  .group {
    display: grid;
    gap: 8px;
  }
  .group > .label {
    padding: 0 6px;
  }
  ul {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  li + li {
    border-top: 1px solid var(--line-soft);
  }
  .tick {
    all: unset;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    gap: 14px;
    width: 100%;
    min-height: 58px;
    padding: 12px 16px;
    cursor: pointer;
  }
  .tick:disabled {
    cursor: default;
  }
  .tick:focus-visible {
    outline: 2px solid var(--teal);
    outline-offset: -4px;
  }
  .box {
    flex: none;
    width: 28px;
    height: 28px;
    border-radius: 50%;
    border: 2px solid var(--box-line);
    display: grid;
    place-items: center;
    transition:
      background 0.15s,
      border-color 0.15s;
  }
  .checked .box {
    background: var(--teal);
    border-color: var(--teal);
  }
  .checked .box::after {
    content: '';
    width: 7px;
    height: 13px;
    border: solid var(--on-teal);
    border-width: 0 3px 3px 0;
    transform: translateY(-2px) rotate(45deg);
  }
  .text {
    font-size: 1.06rem;
    overflow-wrap: anywhere;
  }
  .checked .text {
    color: var(--ink-subtle);
    text-decoration: line-through;
    text-decoration-thickness: 1.5px;
  }
  .add {
    display: grid;
    gap: 2px;
    padding: 6px 6px 6px 16px;
    box-shadow: var(--shadow-md);
  }
  .add:focus-within {
    border-color: var(--teal);
  }
  .add-to {
    display: flex;
    align-items: center;
    gap: 8px;
    padding-top: 4px;
    font-size: 0.85rem;
    font-weight: 600;
    color: var(--ink-subtle);
  }
  .add-to select {
    min-height: 32px;
    padding: 0 10px;
    border-radius: 10px;
    border: 1px solid var(--line);
    background: var(--paper-2);
    color: var(--ink);
    font-size: 0.88rem;
    font-weight: 650;
  }
  .add-line {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .add-line input {
    flex: 1;
    min-width: 0;
    min-height: 44px;
    padding: 0;
    border: 0;
    outline: 0;
    background: transparent;
    font-size: 1.06rem;
  }
  .add-line input:focus {
    box-shadow: none;
  }
  .add-line button {
    flex: none;
    width: 44px;
    height: 44px;
    border-radius: 12px;
    border: 0;
    display: grid;
    place-items: center;
    background: var(--teal);
    color: var(--on-teal);
  }
  .add-line button:disabled {
    background: var(--line-soft);
    color: var(--ink-subtle);
  }
</style>
