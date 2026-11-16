<script lang="ts">
  // The shared theme first; the app's own styles build on its tokens.
  import '@vjournal/theme/theme.css';
  import '../app.css';
  import logo from '@vjournal/theme/logo.svg';
  import Icons from '#lib/Icons.svelte';
  import { reportError } from '#lib/backend.ts';
  import { reportUnhandled } from '#lib/errors.ts';
  import { onMount } from 'svelte';
  let { children } = $props();
  // Unhandled errors go to the app process, which reports them.
  onMount(() => reportUnhandled(window, reportError));
</script>

<svelte:head>
  <link rel="icon" href={logo} type="image/svg+xml" />
</svelte:head>

<Icons />
{@render children()}
