<script lang="ts">
  // The note editor, the web app's: Markdown stays the text that gets saved,
  // and the view draws it as it reads while you type (editor/preview.ts).
  import { onMount } from 'svelte';
  import { EditorState, Compartment } from '@codemirror/state';
  import {
    EditorView,
    drawSelection,
    dropCursor,
    keymap,
    placeholder,
  } from '@codemirror/view';
  import { defaultKeymap, history, historyKeymap } from '@codemirror/commands';
  import {
    autocompletion,
    type CompletionContext,
  } from '@codemirror/autocomplete';
  import {
    closeFind,
    continueList,
    findReplace,
    hostedEditor,
    indentList,
    journalMarkdown,
    livePreview,
    openFind,
    outdentList,
    toggleBold,
    toggleCode,
    toggleItalic,
    toolbar,
    type NoteHost,
  } from '@vjournal/editor';
  import { wikiCandidates } from './list';
  import type { Entry } from './types';
  let {
    value,
    readonly = false,
    autofocus = false,
    entries,
    host = {},
    onchange,
    onsave,
    onfind,
  }: {
    value: string;
    readonly?: boolean;
    autofocus?: boolean;
    entries: Entry[];
    // Links and images (host.ts). Read once, when the editor opens.
    host?: NoteHost;
    onchange: (value: string) => void;
    onsave: () => void;
    // The find box opened or closed.
    onfind?: (open: boolean) => void;
  } = $props();
  export function find() {
    if (view) openFind(view);
  }
  export function endFind() {
    if (view) closeFind(view);
  }
  let box: HTMLDivElement;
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
  const theme = EditorView.theme({
    '&': { backgroundColor: 'transparent', color: 'inherit', height: 'auto' },
    '&.cm-focused': { outline: 'none' },
    '.cm-scroller': {
      fontFamily: 'var(--font-read)',
      lineHeight: '1.68',
      height: 'auto',
      // overflow: visible makes WebKit report a width of 0, so a long line
      // is laid out as if it were hundreds of rows (the web app found this).
      overflow: 'auto',
    },
    '.cm-content': {
      caretColor: 'var(--teal)',
    },
    '.cm-line': { padding: '0' },
    '.cm-cursor, .cm-dropCursor': { borderLeftColor: 'var(--teal)' },
    '&.cm-focused .cm-selectionBackground, .cm-selectionBackground': {
      backgroundColor: 'var(--mark)',
    },
    '.cm-placeholder': {
      color: 'var(--ink-subtle)',
      fontFamily: 'var(--font-ui)',
    },
  });
  onMount(() => {
    view = new EditorView({
      parent: box,
      state: EditorState.create({
        doc: value,
        extensions: [
          journalMarkdown(),
          livePreview(),
          hostedEditor(host),
          toolbar({ float: true }),
          findReplace({ onToggle: (open) => onfind?.(open) }),
          history(),
          drawSelection(),
          dropCursor(),
          EditorView.lineWrapping,
          EditorState.allowMultipleSelections.of(true),
          EditorState.lineSeparator.of(value.includes('\r\n') ? '\r\n' : '\n'),
          placeholder('Write in Markdown'),
          theme,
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
            { key: 'Mod-b', run: toggleBold, preventDefault: true },
            { key: 'Mod-i', run: toggleItalic, preventDefault: true },
            { key: 'Mod-e', run: toggleCode, preventDefault: true },
            { key: 'Enter', run: continueList },
            { key: 'Tab', run: indentList },
            { key: 'Shift-Tab', run: outdentList },
            ...historyKeymap,
            ...defaultKeymap,
          ]),
          EditorView.contentAttributes.of({
            'aria-label': 'Note text',
            spellcheck: 'true',
            autocapitalize: 'sentences',
          }),
          EditorView.updateListener.of((update) => {
            if (update.docChanged && !applying)
              onchange(update.state.sliceDoc());
          }),
        ],
      }),
    });
    // The first measure can run before the reading font loads; a long line
    // is then miscounted and the rest of the note stays blank.
    const remeasure = () => view?.requestMeasure();
    requestAnimationFrame(remeasure);
    void document.fonts?.ready.then(remeasure);
    // The cursor starts at the end, as in the web app: at the top it would
    // sit in the properties and show them as raw text.
    view.dispatch({ selection: { anchor: view.state.doc.length } });
    // Focus without jumping to the end of a long note.
    if (autofocus) view.contentDOM.focus({ preventScroll: true });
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

<div class="editor-live" bind:this={box}></div>
