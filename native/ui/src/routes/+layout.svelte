<script lang="ts">
  // The shared theme first; the app's own styles build on its tokens.
  import '@vjournal/theme/theme.css';
  import '../app.css';
  import logo from '@vjournal/theme/logo.svg';
  import Icons from '#lib/Icons.svelte';
  let { children } = $props();
</script>

<svelte:head>
  <link rel="icon" href={logo} type="image/svg+xml" />
</svelte:head>

<Icons />
{@render children()}
