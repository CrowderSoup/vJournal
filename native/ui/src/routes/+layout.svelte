<script lang="ts">
  import '../app.css';
  import Icons from '#lib/Icons.svelte';
  let { children } = $props();
</script>

<Icons />
{@render children()}
