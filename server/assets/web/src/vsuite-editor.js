// The vSuite editor: vJournal's note editor (packages/editor) for another app
// to mount on a <textarea>, so Markdown writes the same everywhere. vTodo
// copies the built file (static/web/vsuite-editor.js) for task notes and
// comments, the way it copies packages/theme. It has none of vJournal's own
// parts: no [[note]] links to look up and no uploads. Link inserts a web
// link, and a web link opens in a new tab.
//
//   const editor = vsuiteEditor.mount(textarea, { minHeight: "180px" });
//   editor.destroy();
//
// The textarea stays the source of truth: every change is written back to
// it, with an input event, so a form posts what was typed.

import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { EditorState } from "@codemirror/state";
import { drawSelection, dropCursor, EditorView, keymap, placeholder } from "@codemirror/view";

import {
  continueList,
  hostedEditor,
  indentList,
  journalMarkdown,
  livePreview,
  outdentList,
  toggleBold,
  toggleCode,
  toggleItalic,
  toolbar,
} from "@vjournal/editor";

// Smaller than a vJournal note: it sits in a panel, beside other fields.
const theme = (minHeight) =>
  EditorView.theme({
    "&": { backgroundColor: "transparent", color: "inherit", height: "auto", fontSize: "1rem" },
    "&.cm-focused": { outline: "none" },
    // A host without vJournal's reading font sets --editor-font (vTodo: its UI font).
    ".cm-scroller": { fontFamily: "var(--editor-font, var(--font-read))", lineHeight: "1.6", height: "auto", overflow: "auto" },
    ".cm-content": { caretColor: "var(--teal)", padding: "12px 14px 16px", minHeight },
    ".cm-line": { padding: "0" },
    ".cm-cursor, .cm-dropCursor": { borderLeftColor: "var(--teal)" },
    "&.cm-focused .cm-selectionBackground, .cm-selectionBackground": { backgroundColor: "var(--mark)" },
    ".cm-placeholder": { color: "var(--ink-subtle)", fontFamily: "var(--font-ui)" },
  });

// Web links open beside the page; nothing else is a link here.
const host = {
  openLink(link) {
    if (link.kind === "url" && /^https?:/i.test(link.target)) window.open(link.target, "_blank", "noopener");
  },
};

export function mount(textarea, options = {}) {
  const box = document.createElement("div");
  box.className = "editor-live vsuite-editor";
  textarea.before(box);

  const write = (view) => {
    const next = view.state.doc.toString();
    if (textarea.value === next) return;
    textarea.value = next;
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
  };

  let view;
  try {
    view = new EditorView({
      parent: box,
      state: EditorState.create({
        doc: textarea.value,
        extensions: [
          journalMarkdown(),
          livePreview({ remoteImages: false }),
          hostedEditor(host),
          toolbar({ links: "urls" }),
          history(),
          drawSelection(),
          dropCursor(),
          EditorView.lineWrapping,
          placeholder(options.placeholder || textarea.getAttribute("placeholder") || "Write in Markdown"),
          theme(options.minHeight || "120px"),
          keymap.of([
            { key: "Mod-b", run: toggleBold, preventDefault: true },
            { key: "Mod-i", run: toggleItalic, preventDefault: true },
            { key: "Mod-e", run: toggleCode, preventDefault: true },
            { key: "Enter", run: continueList },
            { key: "Tab", run: indentList },
            { key: "Shift-Tab", run: outdentList },
            ...historyKeymap,
            ...defaultKeymap,
          ]),
          EditorView.contentAttributes.of({
            "aria-label": textarea.getAttribute("aria-label") || "Text",
            spellcheck: "true",
            autocapitalize: "sentences",
          }),
          EditorView.updateListener.of((update) => {
            if (update.docChanged) write(update.view);
          }),
        ],
      }),
    });
  } catch (error) {
    box.remove();
    throw error;
  }
  textarea.hidden = true;
  requestAnimationFrame(() => {
    if (!view.destroyed) view.requestMeasure();
  });

  return {
    focus() {
      view.focus();
    },
    value() {
      return view.state.doc.toString();
    },
    // Replace the text (a form reset, a comment posted).
    setValue(next) {
      const current = view.state.doc.toString();
      if (current === next) return;
      view.dispatch({ changes: { from: 0, to: current.length, insert: next } });
    },
    destroy() {
      write(view);
      view.destroy();
      box.remove();
      textarea.hidden = false;
    },
  };
}
