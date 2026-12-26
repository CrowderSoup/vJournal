<script lang="ts">
  // What you can do with the open note: a menu under its button, or a sheet
  // from the bottom on a phone. A <dialog>, so focus, Escape and (on a phone)
  // swiping it down work as every other sheet's do.
  import type { Snippet } from 'svelte';
  import { menuKeys, placeMenu } from '@vjournal/theme/page.ts';
  import { modal } from './modal';
  let {
    label,
    anchor,
    onclose,
    children,
  }: {
    label: string;
    anchor: HTMLElement | undefined;
    onclose: () => void;
    children: Snippet;
  } = $props();
  function place(menu: HTMLElement) {
    if (anchor) placeMenu(menu, anchor);
  }
</script>

<svelte:window onresize={onclose} />
<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<dialog
  class="sheet action-menu"
  aria-label={label}
  use:place
  use:modal
  oncancel={onclose}
  onkeydown={menuKeys}
  onclick={(event) => {
    if (event.target === event.currentTarget) onclose();
  }}
>
  {@render children()}
</dialog>
