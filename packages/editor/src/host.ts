// What the editor asks of the app it runs in: where an embedded image's
// bytes are, and what to do when someone opens a link. The web app answers
// from the server, the native app from its own vault, so the editor itself
// never touches the network or the disk.

import { syntaxTree } from '@codemirror/language';
import { Facet, type EditorState, type Extension } from '@codemirror/state';
import { EditorView } from '@codemirror/view';
import type { SyntaxNode } from '@lezer/common';

export type LinkKind = 'wiki' | 'url' | 'tag';

export interface OpenLink {
  kind: LinkKind;
  // A wikilink's target as written, heading included ("Plan#Goals"),
  // without its alias; a URL; or a tag without the #.
  target: string;
  // True for ![[embeds]].
  embed: boolean;
  // Ctrl/Cmd or the middle button: open somewhere new if the app can.
  newTab: boolean;
}

export interface NoteHost {
  // A URL the webview can load for an image named in the note: the target
  // of ![[photo.png]], or the path of ![](photo.png). null when there's
  // no such image; the editor then shows its name.
  imageUrl?: (target: string) => string | null | Promise<string | null>;
  openLink?: (link: OpenLink) => void;
  // Keep files someone pasted, dropped or picked (photos, PDFs), and say
  // what to write for each: "![[photo.jpg]]". The note itself isn't saved:
  // the embeds go in where the cursor is, like typing.
  upload?: (files: File[]) => Promise<string[]>;
}

export const noteHost = Facet.define<NoteHost, NoteHost>({
  combine: (values) => Object.assign({}, ...values),
});

const IMAGE = /\.(?:png|jpe?g|gif|webp|avif|bmp|svg|heic)$/i;

export function isImageName(name: string) {
  return IMAGE.test(name.split('#')[0].trim());
}

// "Plan#Goals|the plan" -> { target: "Plan#Goals", alias: "the plan" }.
// Inside a table the pipe is written \|; it's still the alias marker, as
// on the server (apps/web/markdown.py).
export function wikiParts(inner: string) {
  const plain = inner.replace(/\\\|/g, '|');
  const pipe = plain.indexOf('|');
  if (pipe < 0) return { target: plain.trim(), alias: '' };
  return {
    target: plain.slice(0, pipe).trim(),
    alias: plain.slice(pipe + 1).trim(),
  };
}

// Whether the cursor or a selection touches [from, to]: then the link is
// being edited, and a click places the cursor instead of opening it.
function editing(state: EditorState, from: number, to: number) {
  return state.selection.ranges.some(
    (range) => range.from <= to && range.to >= from,
  );
}

const LINKS = new Set(['WikiLink', 'Link', 'Autolink', 'Image', 'Tag']);

function linkAt(state: EditorState, pos: number) {
  const tree = syntaxTree(state);
  for (const side of [1, -1] as const) {
    for (
      let node: SyntaxNode | null = tree.resolveInner(pos, side);
      node;
      node = node.parent
    ) {
      if (LINKS.has(node.name)) return node;
    }
  }
  return null;
}

// What the link at a syntax node points to.
export function linkTarget(
  state: EditorState,
  node: SyntaxNode,
): Omit<OpenLink, 'newTab'> | null {
  const text = state.sliceDoc(node.from, node.to);
  if (node.name === 'WikiLink') {
    const embed = text.startsWith('!');
    const inner = text.replace(/^!?\[\[/, '').replace(/\]\]$/, '');
    const { target } = wikiParts(inner);
    return target ? { kind: 'wiki', target, embed } : null;
  }
  if (node.name === 'Tag')
    return { kind: 'tag', target: text.replace(/^#/, ''), embed: false };
  const url = node.getChild('URL');
  if (!url) return null;
  const href = state.sliceDoc(url.from, url.to).replace(/^<|>$/g, '');
  if (/^[a-z][a-z0-9+.-]*:/i.test(href))
    return { kind: 'url', target: href, embed: node.name === 'Image' };
  if (href.startsWith('#') || !href) return null;
  // A relative Markdown link names a file in the vault, like a wikilink.
  let target = href;
  try {
    target = decodeURIComponent(href);
  } catch {
    // Not percent-encoded after all: use it as written.
  }
  return { kind: 'wiki', target, embed: node.name === 'Image' };
}

// A click (or tap) on a link opens it, unless the cursor is already in it:
// then it's being edited, and the click moves the cursor as usual. In a
// read-only note every link opens.
function linkClicks(): Extension {
  return EditorView.domEventHandlers({
    mousedown(event, view) {
      if (event.button !== 0 && event.button !== 1) return false;
      const open = view.state.facet(noteHost).openLink;
      if (!open) return false;
      const pos = view.posAtCoords({ x: event.clientX, y: event.clientY });
      if (pos == null) return false;
      const node = linkAt(view.state, pos);
      if (!node) return false;
      // Only what's drawn as a link opens: not the text around it.
      const el = event.target instanceof Element ? event.target : null;
      if (
        !el?.closest(
          '.cm-wikilink, .cm-embed, .cm-link, .cm-tag, .cm-img, .cm-image',
        )
      )
        return false;
      const editable = view.state.facet(EditorView.editable);
      const modifier = event.ctrlKey || event.metaKey;
      if (editable && !modifier && editing(view.state, node.from, node.to))
        return false;
      const link = linkTarget(view.state, node);
      if (!link) return false;
      event.preventDefault();
      open({ ...link, newTab: modifier || event.button === 1 });
      return true;
    },
  });
}

// Put the files' embeds in at `pos` (the cursor, or where they were
// dropped), each on a line of its own.
export async function insertFiles(
  view: EditorView,
  files: File[],
  pos = view.state.selection.main.head,
): Promise<boolean> {
  const upload = view.state.facet(noteHost).upload;
  if (!upload || !files.length) return false;
  const embeds = await upload(files);
  if (!embeds.length) return false;
  const at = Math.min(pos, view.state.doc.length);
  const line = view.state.doc.lineAt(at);
  const before = at > line.from ? '\n' : '';
  const after = at < line.to ? '\n' : '';
  const insert = before + embeds.join('\n') + after;
  view.dispatch({
    changes: { from: at, insert },
    selection: { anchor: at + insert.length },
    scrollIntoView: true,
    userEvent: 'input.paste',
  });
  return true;
}

function filesOf(data: DataTransfer | null): File[] {
  return data ? [...data.files] : [];
}

// Pasting or dropping a photo or a PDF adds it, when the app can keep it.
function fileDrops(): Extension {
  return EditorView.domEventHandlers({
    paste(event, view) {
      const files = filesOf(event.clipboardData);
      if (!files.length || !view.state.facet(noteHost).upload) return false;
      if (!view.state.facet(EditorView.editable)) return false;
      event.preventDefault();
      void insertFiles(view, files);
      return true;
    },
    drop(event, view) {
      const files = filesOf(event.dataTransfer);
      if (!files.length || !view.state.facet(noteHost).upload) return false;
      if (!view.state.facet(EditorView.editable)) return false;
      event.preventDefault();
      const pos = view.posAtCoords({ x: event.clientX, y: event.clientY });
      void insertFiles(view, files, pos ?? undefined);
      return true;
    },
  });
}

export function hostedEditor(host: NoteHost = {}): Extension {
  return [noteHost.of(host), linkClicks(), fileDrops()];
}
