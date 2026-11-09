<script lang="ts">
  import { listRows, toggleListLine } from './list';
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
  const complete = $derived(rows.filter((row) => row.checked).length);
</script>

<div class="list">
  <div class="progress">
    <span>{complete} of {rows.length} complete</span><progress
      max={Math.max(1, rows.length)}
      value={complete}
    ></progress>
  </div>
  {#each rows as row, index (row.line)}
    {#if index === 0 || rows[index - 1].section !== row.section}<h2>
        {row.section || 'Items'}
      </h2>{/if}
    <label class:done={row.checked}
      ><input
        type="checkbox"
        checked={row.checked}
        disabled={readonly}
        onchange={(event) =>
          onchange(
            toggleListLine(value, row.line, event.currentTarget.checked),
          )}
      /><span>{row.text}</span><small>^{row.id || 'draft'}</small></label
    >
  {/each}
  {#if rows.length === 0}<p>
      No checkbox items. Switch to Markdown to edit the list source.
    </p>{/if}
</div>

<style>
  .list {
    padding: 30px 42px;
    overflow: auto;
    height: 100%;
    box-sizing: border-box;
  }
  .progress {
    display: flex;
    gap: 20px;
    align-items: center;
    font-size: 12px;
    color: #a6b6aa;
  }
  progress {
    width: 100px;
    height: 5px;
    accent-color: #c8d899;
  }
  h2 {
    font-size: 12px;
    text-transform: uppercase;
    letter-spacing: 0.14em;
    color: #b9c9ac;
    margin: 32px 0 16px;
  }
  label {
    display: flex;
    align-items: flex-start;
    gap: 14px;
    padding: 14px 0;
    border-bottom: 1px solid #ffffff0b;
    font-size: 15px;
    line-height: 1.6;
    cursor: pointer;
  }
  input {
    margin-top: 5px;
    accent-color: #cad899;
  }
  label.done span {
    color: #81968a;
    text-decoration: line-through;
  }
  small {
    margin-left: auto;
    font: 10px monospace;
    color: #6b8174;
    white-space: nowrap;
  }
  input:disabled {
    cursor: not-allowed;
  }
</style>
