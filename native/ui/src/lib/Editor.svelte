<script lang="ts">
  import { onMount } from 'svelte';
  import { EditorState, Compartment } from '@codemirror/state';
  import { EditorView, keymap } from '@codemirror/view';
  import { markdown } from '@codemirror/lang-markdown';
  import {
    autocompletion,
    type CompletionContext,
  } from '@codemirror/autocomplete';
  import { basicSetup } from 'codemirror';
  import { wikiCandidates } from './list';
  import type { Entry } from './types';
  let {
    value,
    readonly = false,
    autofocus = false,
    entries,
    onchange,
    onsave,
  }: {
    value: string;
    readonly?: boolean;
    autofocus?: boolean;
    entries: Entry[];
    onchange: (value: string) => void;
    onsave: () => void;
  } = $props();
  let host: HTMLDivElement;
  let view = $state.raw<EditorView>();
  let applying = false;
  const permissions = new Compartment();
  function wiki(context: CompletionContext) {
    const match = context.matchBefore(/\[\[[^\]\n]*/);
    if (!match) return null;
    return {
      from: match.from + 2,
      options: wikiCandidates(entries, match.text.slice(2)).map((path) => ({
        label: path,
        type: 'text',
        apply: path + ']]',
      })),
      validFor: /^[^\]\n]*$/,
    };
  }
  onMount(() => {
    view = new EditorView({
      parent: host,
      state: EditorState.create({
        doc: value,
        extensions: [
          basicSetup,
          markdown(),
          EditorState.lineSeparator.of(value.includes('\r\n') ? '\r\n' : '\n'),
          autocompletion({ override: [wiki] }),
          permissions.of([
            EditorState.readOnly.of(readonly),
            EditorView.editable.of(!readonly),
          ]),
          keymap.of([
            {
              key: 'Mod-s',
              run: () => {
                onsave();
                return true;
              },
            },
          ]),
          // Notes are prose: wrap rather than scroll sideways, on phones above all.
          EditorView.lineWrapping,
          EditorView.contentAttributes.of({ 'aria-label': 'Markdown editor' }),
          EditorView.updateListener.of((update) => {
            if (update.docChanged && !applying)
              onchange(update.state.sliceDoc());
          }),
          EditorView.theme({
            '&': {
              height: '100%',
              backgroundColor: 'transparent',
              color: '#e5e8de',
            },
            '.cm-scroller': {
              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
              fontSize: '14px',
              lineHeight: '1.8',
            },
            '.cm-content': { padding: '28px 28px 100px' },
            '.cm-gutters': {
              backgroundColor: 'transparent',
              border: 'none',
              color: '#73877d',
            },
            '.cm-activeLine': { backgroundColor: '#c4d3a408' },
            '.cm-activeLineGutter': { backgroundColor: 'transparent' },
            '.cm-cursor': { borderLeftColor: '#d5df9c' },
            '.cm-tooltip': {
              backgroundColor: '#24372f',
              borderColor: '#516a59',
            },
            '&.cm-focused': { outline: 'none' },
            '.cm-selectionBackground, &.cm-focused .cm-selectionBackground': {
              backgroundColor: '#52674366',
            },
          }),
        ],
      }),
    });
    if (autofocus) view.focus();
    return () => {
      view?.destroy();
      view = undefined;
    };
  });
  $effect(() => {
    if (view && value !== view.state.sliceDoc()) {
      applying = true;
      view.dispatch({
        changes: { from: 0, to: view.state.doc.length, insert: value },
      });
      applying = false;
    }
  });
  $effect(() => {
    view?.dispatch({
      effects: permissions.reconfigure([
        EditorState.readOnly.of(readonly),
        EditorView.editable.of(!readonly),
      ]),
    });
  });
</script>

<div class="editor" bind:this={host}></div>

<style>
  .editor {
    height: 100%;
    min-height: 0;
    overflow: hidden;
  }
</style>
