<script lang="ts">
  // A list, drawn by @vjournal/list exactly as the web app draws it. This
  // is only the native app's side of it: the list is the buffer's text, so
  // a change is the new text, saved like any note. Items added here have no
  // ID until the server gives them one.
  import { onMount } from 'svelte';
  import { pinAddBar } from '@vjournal/theme/page.ts';
  import {
    mountList,
    parse,
    serialize,
    type Item,
    type ListDoc,
    type ListView,
    type NoteInfo,
  } from '@vjournal/list';
  let {
    value,
    readonly = false,
    onchange,
    noteInfo,
    openNote,
  }: {
    value: string;
    readonly?: boolean;
    onchange: (value: string) => void;
    noteInfo?: (item: Item) => Promise<NoteInfo | null>;
    openNote?: (item: Item, link: (name: string) => void) => Promise<void>;
  } = $props();

  let element: HTMLDivElement;
  let addBar: HTMLDivElement;
  let view: ListView | null = null;
  let problem = $state('');
  // The text the view last made, so its own echo isn't drawn twice.
  let mine = '';
  // Set when the view mounts, then kept in step by the effect.
  let shownReadonly: boolean | null = null;

  function read(text: string): ListDoc | null {
    try {
      const doc = parse(text, { missingIds: 'leave' });
      problem = '';
      return doc;
    } catch (cause) {
      problem = cause instanceof Error ? cause.message : String(cause);
      return null;
    }
  }

  onMount(() => {
    const doc = read(value) ?? {
      title: '',
      items: [],
      sections: [],
      extra: [],
    };
    shownReadonly = readonly;
    view = mountList(
      element,
      doc,
      {
        apply(_ops, next) {
          mine = serialize(next);
          onchange(mine);
        },
        noteInfo: noteInfo ? (item) => noteInfo(item) : undefined,
        openNote: openNote ? (item, link) => openNote(item, link) : undefined,
      },
      { readonly: readonly || problem !== '', addBar, localIds: true },
    );
    const unpin = pinAddBar(addBar);
    return () => {
      unpin();
      view?.destroy();
    };
  });

  $effect(() => {
    const text = value;
    const locked = readonly;
    if (!view || (text === mine && locked === shownReadonly)) return;
    shownReadonly = locked;
    const doc = read(text);
    if (doc) view.update(doc, { readonly: locked });
    else
      view.update(
        { title: '', items: [], sections: [], extra: [] },
        { readonly: true },
      );
  });
</script>

{#if problem}<p class="error" role="alert">
    This list has a line it can't show: {problem}. Fix it with Edit as Markdown,
    in the ⋯ menu.
  </p>{/if}
<div bind:this={element}></div>
<div class="add-bar" bind:this={addBar}></div>
