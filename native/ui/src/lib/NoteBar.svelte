<script lang="ts">
  // The one bar over a note, a list or a file: Back, saying where to, and
  // what you can do with it. Its title shows once the page's own has scrolled
  // under it. Its look and behaviour are the shared theme's (page.css, page.ts).
  import { onMount, type Snippet } from 'svelte';
  import { followScroll } from '@vjournal/theme/page.ts';
  import Icon from './Icon.svelte';
  let {
    back,
    title,
    onback,
    children,
  }: {
    back: string;
    title: string;
    onback: () => void;
    children?: Snippet;
  } = $props();
  onMount(() => followScroll());
</script>

<header class="notebar">
  <button class="notebar-back" aria-label="Back to {back}" onclick={onback}
    ><Icon name="back" /><span>{back}</span></button
  >
  <span class="notebar-title" aria-hidden="true">{title}</span>
  <div class="notebar-end">{@render children?.()}</div>
</header>
