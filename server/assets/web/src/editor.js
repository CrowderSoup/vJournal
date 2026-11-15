// The note editor. Markdown stays the text that gets saved; this view
// draws it as you type. Loaded only when an editor opens.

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

const theme = EditorView.theme({
  "&": { backgroundColor: "transparent", color: "inherit", height: "auto" },
  "&.cm-focused": { outline: "none" },
  ".cm-scroller": {
    fontFamily: "var(--font-read)",
    lineHeight: "1.68",
    height: "auto",
    // overflow: visible makes WebKit report a width of 0, so a long
    // line (a banner URL) is laid out as if it were hundreds of rows
    // and the rest of the note is left blank.
    overflow: "auto",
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

// Links and images in the note, resolved by the server the way the note
// page resolves them (data-link-url is /n/<id>/link).
function host(textarea) {
  const form = textarea.form;
  const base = form?.dataset.linkUrl;
  if (!base) return {};
  const lookUp = (target) =>
    fetch(`${base}?to=${encodeURIComponent(target)}`, { headers: { Accept: "application/json" } })
      .then((response) => (response.ok ? response.json() : null))
      .catch(() => null);
  const go = (url, newTab) => {
    if (newTab) window.open(url, "_blank", "noopener");
    else window.location.assign(url);
  };
  const search = form.dataset.searchUrl || "/search/";
  const uploadUrl = form.dataset.uploadUrl;
  return {
    // A photo or a file pasted, dropped or picked: kept on its own, with
    // its progress for the placeholder the editor shows meanwhile
    // (packages/editor/src/uploads.ts). Its embed goes in when it's kept,
    // and the note then saves itself like any other change.
    upload(file, progress) {
      if (!uploadUrl) return Promise.reject(new Error("This note can't take files."));
      const body = new FormData();
      body.append("files", file, file.name);
      body.append("csrfmiddlewaretoken", form.querySelector("[name=csrfmiddlewaretoken]")?.value || "");
      window.vjournalUploading = (window.vjournalUploading || 0) + 1;
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", uploadUrl);
        xhr.setRequestHeader("X-Requested-With", "fetch");
        xhr.responseType = "json";
        xhr.upload.addEventListener("progress", (event) => {
          if (event.lengthComputable && event.total) progress(event.loaded / event.total);
        });
        xhr.addEventListener("load", () => {
          const data = xhr.response || {};
          const embed = data.files?.[0]?.embed;
          if (xhr.status < 300 && embed) return resolve(embed);
          const why = (data.problems || []).join(" ").replace(`${file.name}: `, "");
          if (xhr.status === 413) return reject(new Error("It's too big to upload."));
          if (xhr.status === 403 || xhr.status === 401) return reject(new Error("You're signed out. Sign in again, then retry."));
          reject(new Error(why || `The server said no (${xhr.status}).`));
        });
        xhr.addEventListener("error", () => reject(new Error("No connection. Check it and retry.")));
        xhr.addEventListener("timeout", () => reject(new Error("The upload took too long. Retry when you have a better connection.")));
        xhr.send(body);
      }).finally(() => { window.vjournalUploading -= 1; });
    },
    async imageUrl(target) {
      const found = await lookUp(target);
      return found && found.image ? found.url : null;
    },
    openLink(link) {
      if (link.kind === "url") {
        // Another site opens beside the note, not in place of it.
        if (/^https?:/i.test(link.target)) window.open(link.target, "_blank", "noopener");
        else window.location.assign(link.target);
        return;
      }
      if (link.kind === "tag") {
        go(`${search}?tag=${encodeURIComponent(link.target)}`, link.newTab);
        return;
      }
      // A link to nothing yet searches for its name.
      lookUp(link.target).then((found) =>
        go(found ? found.page || found.url : `${search}?q=${encodeURIComponent(link.target.split("#")[0])}`, link.newTab),
      );
    },
  };
}

// On the note page the editor sits in the paper, which has its own padding.
const bare = EditorView.theme({
  ".cm-content": { padding: "4px 0 48px", minHeight: "40vh" },
});

function extensions(textarea, { readonly = false, inline = false } = {}) {
  return [
    ...(inline ? [bare] : []),
    EditorState.readOnly.of(readonly),
    EditorView.editable.of(!readonly),
    journalMarkdown(),
    livePreview({ remoteImages: true }),
    hostedEditor(host(textarea)),
    toolbar(),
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

// options.readonly: someone who can only read the note (links still open).
// options.inline: on the note page, inside its paper.
export function mount(textarea, options = {}) {
  const host = document.createElement("div");
  host.className = "editor-live";
  textarea.before(host);
  let view;
  try {
    view = new EditorView({
      parent: host,
      state: EditorState.create({ doc: textarea.value, extensions: extensions(textarea, options) }),
    });
  } catch (error) {
    host.remove();
    throw error;
  }
  textarea.classList.add("editor-source");
  textarea.setAttribute("aria-hidden", "true");
  textarea.tabIndex = -1;
  // The first measure can run before the card has a width, or before
  // the reading font has loaded. A long line (a banner URL) is then
  // counted as hundreds of rows, and everything under it stays blank.
  const remeasure = () => { if (!view.destroyed) view.requestMeasure(); };
  requestAnimationFrame(remeasure);
  document.fonts?.ready.then(remeasure);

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
    // Put the cursor at the end without focusing or scrolling, so a
    // phone doesn't open the keyboard on the properties at the top.
    placeEnd() {
      const end = view.state.doc.length;
      if (view.state.selection.main.head === end && view.state.selection.main.empty) return;
      const y = window.scrollY;
      view.dispatch({ selection: { anchor: end } });
      // Moving the caret can scroll the page to the end of the note.
      // Put it back. The phone should still be looking at the top.
      const pin = () => { if (window.scrollY !== y) window.scrollTo(window.scrollX, y); };
      pin();
      requestAnimationFrame(pin);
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
