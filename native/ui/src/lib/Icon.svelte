<script lang="ts">
  // One of the symbols in the shared icon set (Icons.svelte).
  let {
    name,
    size = '',
    tone = '',
  }: {
    name: string;
    size?: '' | 'sm' | 'lg';
    tone?: '' | 'teal' | 'copper';
  } = $props();
</script>

<svg class="i {size} {tone}" aria-hidden="true"><use href="#i-{name}" /></svg>
