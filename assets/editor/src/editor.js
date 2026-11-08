// The note editor. Markdown stays the text that gets saved; this view
// draws it as you type. Loaded only when an editor opens.

import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { EditorState } from "@codemirror/state";
import { drawSelection, dropCursor, EditorView, keymap, placeholder } from "@codemirror/view";

import { continueList, indentList, outdentList, toggleBold, toggleCode, toggleItalic } from "./keys.js";
import { journalMarkdown } from "./markdown.js";
import { livePreview } from "./preview.js";

const theme = EditorView.theme({
  "&": { backgroundColor: "transparent", color: "inherit", height: "auto" },
  "&.cm-focused": { outline: "none" },
  ".cm-scroller": {
    fontFamily: "var(--font-read)",
    lineHeight: "1.68",
    height: "auto",
    overflow: "visible",
  },
  ".cm-content": {
    caretColor: "var(--teal)",
    padding: "22px 20px 48px",
    minHeight: "calc(100dvh - 150px)",
  },
  ".cm-line": { padding: "0" },
  ".cm-cursor, .cm-dropCursor": { borderLeftColor: "var(--teal)" },
  "&.cm-focused .cm-selectionBackground, .cm-selectionBackground": {
    backgroundColor: "var(--mark)",
  },
  ".cm-placeholder": { color: "var(--ink-subtle)", fontFamily: "var(--font-ui)" },
});

function extensions(textarea) {
  return [
    journalMarkdown(),
    livePreview(),
    history(),
    drawSelection(),
    dropCursor(),
    EditorView.lineWrapping,
    EditorState.allowMultipleSelections.of(true),
    placeholder("Write in Markdown"),
    theme,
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
      "aria-label": textarea.getAttribute("aria-label") || "Note text",
      spellcheck: "true",
      autocapitalize: "sentences",
    }),
    EditorView.updateListener.of((update) => {
      if (!update.docChanged) return;
      const next = update.state.doc.toString();
      if (textarea.value === next) return;
      textarea.value = next;
      textarea.dispatchEvent(new Event("input", { bubbles: true }));
    }),
  ];
}

export function mount(textarea) {
  const host = document.createElement("div");
  host.className = "editor-live";
  textarea.before(host);
  let view;
  try {
    view = new EditorView({
      parent: host,
      state: EditorState.create({ doc: textarea.value, extensions: extensions(textarea) }),
    });
  } catch (error) {
    host.remove();
    throw error;
  }
  textarea.classList.add("editor-source");
  textarea.setAttribute("aria-hidden", "true");
  textarea.tabIndex = -1;

  const flush = () => {
    const next = view.state.doc.toString();
    if (textarea.value === next) return;
    textarea.value = next;
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
  };

  return {
    focus() { view.focus(); },
    focusEnd() {
      const end = view.state.doc.length;
      view.focus();
      view.dispatch({ selection: { anchor: end }, scrollIntoView: true });
    },
    setValue(next) {
      const current = view.state.doc.toString();
      if (current === next) return;
      view.dispatch({
        changes: { from: 0, to: current.length, insert: next },
        selection: { anchor: next.length },
      });
    },
    flush,
    destroy() {
      view.destroy();
      host.remove();
      textarea.classList.remove("editor-source");
      textarea.removeAttribute("aria-hidden");
      textarea.removeAttribute("tabindex");
    },
  };
}
