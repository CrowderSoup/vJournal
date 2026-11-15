// Live preview. The document is still the Markdown source. Decorations
// draw it the way it will read: headings larger, bold actually bold.
// The marks (** , #, -) stay visible while the cursor is in them, and
// step aside when it leaves, the way Obsidian's editor does.
// An image in the vault (![[photo.png]]) shows when the app says where its
// bytes are (host.ts); one on the web (http) only if the app asks for
// `remoteImages`: the native app loads nothing from the network.

import { syntaxTree } from '@codemirror/language';
import {
  Facet,
  StateField,
  type EditorState,
  type Extension,
  type Range,
  type Text,
} from '@codemirror/state';
import {
  Decoration,
  EditorView,
  WidgetType,
  type DecorationSet,
} from '@codemirror/view';
import type { SyntaxNode, SyntaxNodeRef } from '@lezer/common';
import { isImageName, noteHost, wikiParts, type NoteHost } from './host';

const HEADING = /^(?:ATX|Setext)Heading([1-6])$/;
const INLINE: Record<string, string> = {
  StrongEmphasis: 'cm-strong',
  Emphasis: 'cm-em',
  Strikethrough: 'cm-strike',
  InlineCode: 'cm-code',
};
const CALLOUT = /^\[!([\w-]+)\][+-]?[ \t]*/;
const SIZE = /^\d{1,4}(?:x\d{1,4})?$/;

export class CheckWidget extends WidgetType {
  constructor(readonly checked: boolean) {
    super();
  }
  eq(other: CheckWidget) {
    return other.checked === this.checked;
  }
  toDOM(view: EditorView) {
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.className = 'cm-task';
    box.checked = this.checked;
    box.disabled = view.state.readOnly;
    box.setAttribute(
      'aria-label',
      this.checked ? 'Checked item' : 'Unchecked item',
    );
    box.addEventListener('mousedown', (event) => {
      event.preventDefault();
      if (view.state.readOnly) return;
      const pos = view.posAtDOM(box);
      const marker = view.state.doc.sliceString(
        pos,
        Math.min(view.state.doc.length, pos + 6),
      );
      const at = marker.search(/\[(?: |[xX])\]/);
      if (at < 0) return;
      const from = pos + at;
      const current = view.state.doc.sliceString(from, from + 3);
      const insert = current === '[ ]' ? '[x]' : '[ ]';
      view.dispatch({
        changes: { from, to: from + 3, insert },
        userEvent: 'input',
      });
    });
    return box;
  }
  ignoreEvent() {
    return true;
  }
}

export class BulletWidget extends WidgetType {
  constructor(
    readonly text: string,
    readonly number: boolean,
  ) {
    super();
  }
  eq(other: BulletWidget) {
    return other.text === this.text;
  }
  toDOM() {
    const span = document.createElement('span');
    span.className = this.number ? 'cm-bullet cm-num' : 'cm-bullet';
    span.setAttribute('aria-hidden', 'true');
    span.textContent = this.text;
    return span;
  }
  ignoreEvent() {
    return true;
  }
}

export class RuleWidget extends WidgetType {
  eq() {
    return true;
  }
  toDOM() {
    const rule = document.createElement('hr');
    rule.className = 'cm-hr';
    return rule;
  }
}

export class PropsWidget extends WidgetType {
  eq() {
    return true;
  }
  toDOM(view: EditorView) {
    const el = document.createElement('div');
    el.className = 'cm-props';
    el.textContent = 'Properties';
    el.addEventListener('mousedown', (event) => {
      event.preventDefault();
      const pos = view.posAtDOM(el);
      const text = view.state.doc.sliceString(
        pos,
        Math.min(view.state.doc.length, pos + 6),
      );
      const nl = text.indexOf('\n');
      view.dispatch({ selection: { anchor: pos + (nl >= 0 ? nl + 1 : 0) } });
      view.focus();
    });
    return el;
  }
  ignoreEvent() {
    return true;
  }
}

// Whether an http(s) image is fetched and shown. Off unless a host turns
// it on; any one asking is enough.
export const remoteImages = Facet.define<boolean, boolean>({
  combine: (values) => values.some(Boolean),
});

type ImageUrl = NonNullable<NoteHost['imageUrl']>;

// Each host's answers, so redrawing a line doesn't ask again.
const imageUrls = new WeakMap<ImageUrl, Map<string, Promise<string | null>>>();

function lookUp(imageUrl: ImageUrl, target: string) {
  let known = imageUrls.get(imageUrl);
  if (!known) imageUrls.set(imageUrl, (known = new Map()));
  let url = known.get(target);
  if (!url) {
    url = Promise.resolve()
      .then(() => imageUrl(target))
      .catch(() => null);
    known.set(target, url);
  }
  return url;
}

export class ImageWidget extends WidgetType {
  constructor(
    readonly src: string,
    readonly alt: string,
    readonly remote = false,
    // From the host: where a vault image's bytes are.
    readonly imageUrl: ImageUrl | null = null,
    // ![[photo.png|300]] sets the width.
    readonly width: number | null = null,
  ) {
    super();
  }
  eq(other: ImageWidget) {
    return (
      other.src === this.src &&
      other.alt === this.alt &&
      other.remote === this.remote &&
      other.imageUrl === this.imageUrl &&
      other.width === this.width
    );
  }
  image(src: string, view?: EditorView) {
    const img = document.createElement('img');
    img.className = 'cm-img';
    img.src = src;
    img.alt = this.alt || '';
    img.loading = 'lazy';
    if (this.width) img.width = this.width;
    // Its height isn't known until it loads: measure again so the lines
    // under it are where the editor thinks they are.
    if (view) img.addEventListener('load', () => view.requestMeasure());
    return img;
  }
  toDOM(view?: EditorView) {
    if (/^https?:\/\//.test(this.src))
      return this.remote ? this.image(this.src, view) : this.chip();
    if (!this.imageUrl || !this.src) return this.chip();
    // A vault image: its name until the host says where it is.
    const box = document.createElement('span');
    box.className = 'cm-image';
    box.append(this.chip());
    void lookUp(this.imageUrl, this.src).then((url) => {
      if (url) box.replaceChildren(this.image(url, view));
    });
    return box;
  }
  chip() {
    const chip = document.createElement('span');
    chip.className = 'cm-embed';
    chip.textContent = this.alt || this.src || 'image';
    return chip;
  }
}

export class TableWidget extends WidgetType {
  readonly key: string;
  constructor(
    readonly rows: string[][],
    readonly aligns: string[],
  ) {
    super();
    this.key = JSON.stringify([rows, aligns]);
  }
  eq(other: TableWidget) {
    return other.key === this.key;
  }
  toDOM() {
    const table = document.createElement('table');
    table.className = 'cm-table';
    this.rows.forEach((row, index) => {
      const tr = document.createElement('tr');
      row.forEach((cell, column) => {
        const td = document.createElement(index === 0 ? 'th' : 'td');
        const align = this.aligns[column];
        if (align) td.style.textAlign = align;
        td.textContent = cell;
        tr.appendChild(td);
      });
      table.appendChild(tr);
    });
    return table;
  }
}

function active(state: EditorState, from: number, to: number) {
  return state.selection.ranges.some(
    (range) => range.from <= to && range.to >= from,
  );
}

function forLines(
  doc: Text,
  from: number,
  to: number,
  fn: (line: { from: number; to: number }) => void,
) {
  if (from >= to) return;
  let pos = from;
  while (pos <= to) {
    const line = doc.lineAt(Math.min(pos, doc.length));
    fn(line);
    if (line.to >= to) break;
    pos = line.to + 1;
  }
}

function pipeIndex(text: string) {
  for (let i = 0; i < text.length; i++) {
    if (text[i] === '\\') {
      i += 1;
      continue;
    }
    if (text[i] === '|') return i;
  }
  return -1;
}

function plainInline(text: string) {
  return text
    .replace(/!\[[^\]]*\]\([^)]*\)/g, (all) =>
      all.replace(/^!\[([^\]]*)\].*$/, '$1'),
    )
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/\[\[(?:[^\]|]+\|)?([^\]]+)\]\]/g, '$1')
    .replace(/[*_~`]/g, '');
}

function readTable(node: SyntaxNode, doc: Text) {
  const rows: string[][] = [];
  let aligns: string[] = [];
  for (let row = node.firstChild; row; row = row.nextSibling) {
    if (row.name === 'TableDelimiter') {
      const parts = doc
        .sliceString(row.from, row.to)
        .split('|')
        .map((part) => part.trim())
        .filter(Boolean);
      aligns = parts.map((part) => {
        const left = part.startsWith(':');
        const right = part.endsWith(':');
        if (left && right) return 'center';
        if (right) return 'right';
        if (left) return 'left';
        return '';
      });
      continue;
    }
    if (row.name !== 'TableHeader' && row.name !== 'TableRow') continue;
    const cells = [];
    for (let cell = row.firstChild; cell; cell = cell.nextSibling) {
      if (cell.name === 'TableCell')
        cells.push(plainInline(doc.sliceString(cell.from, cell.to).trim()));
    }
    rows.push(cells);
  }
  return { rows, aligns };
}

// ![](My%20photo.png) names "My photo.png" in the vault.
function localPath(src: string) {
  if (/^[a-z][a-z0-9+.-]*:/i.test(src)) return src;
  try {
    return decodeURIComponent(src);
  } catch {
    return src;
  }
}

function imageParts(raw: string) {
  const match = /^!\[([^\]]*)\]\(([^)\s]*)/.exec(raw);
  return match ? { alt: match[1], src: match[2] } : { alt: raw, src: '' };
}

interface Callout {
  from: number;
  to: number;
  kind: string;
  markerFrom: number;
  markerTo: number;
}

type ReplaceSpec = Parameters<typeof Decoration.replace>[0];

class Builder {
  doc: Text;
  items: Range<Decoration>[] = [];
  callouts: Callout[] = [];
  quotes: { from: number; to: number }[] = [];
  blocks = new Set<number>();
  constructor(readonly state: EditorState) {
    this.doc = state.doc;
  }

  mark(from: number, to: number, cls: string) {
    if (from < to)
      this.items.push(Decoration.mark({ class: cls }).range(from, to));
  }

  replace(from: number, to: number, spec: ReplaceSpec = {}) {
    if (from < to) this.items.push(Decoration.replace(spec).range(from, to));
  }

  // A block widget has to cover whole lines, including the line break,
  // or the editor leaves a blank hole where the text was.
  block(from: number, to: number, spec: ReplaceSpec = {}) {
    if (from >= this.doc.length) return;
    const start = this.doc.lineAt(from).from;
    if (this.blocks.has(start)) return;
    const endLine = this.doc.lineAt(
      Math.min(Math.max(to, from + 1) - 1, this.doc.length),
    );
    let end = endLine.to;
    if (end < this.doc.length && this.doc.sliceString(end, end + 1) === '\n')
      end += 1;
    for (let pos = start; pos < end;) {
      const line = this.doc.lineAt(pos);
      this.blocks.add(line.from);
      pos = line.to + 1;
    }
    this.replace(start, end, { ...spec, block: true });
  }

  line(at: number, cls: string) {
    this.items.push(Decoration.line({ class: cls }).range(at));
  }

  text(from: number, to: number) {
    return this.doc.sliceString(from, Math.min(to, this.doc.length));
  }

  finish() {
    return Decoration.set(this.items, true);
  }
}

function decorate(node: SyntaxNodeRef, b: Builder): boolean | void {
  const { state, doc } = b;
  const name = node.name;
  const heading = HEADING.exec(name);

  if (name === 'Frontmatter') {
    if (!active(state, node.from, node.to))
      b.block(node.from, node.to, { widget: new PropsWidget() });
    else
      forLines(doc, node.from, node.to, (line) =>
        b.line(line.from, 'cm-frontmatter'),
      );
    return false;
  }

  if (name === 'FencedCode' || name === 'CodeBlock') {
    const on = active(state, node.from, node.to);
    const fenceAt = new Set<number>();
    let textFrom = node.to;
    let textTo = node.from;
    for (let child = node.node.firstChild; child; child = child.nextSibling) {
      if (child.name === 'CodeMark' || child.name === 'CodeInfo')
        fenceAt.add(doc.lineAt(child.from).from);
      if (child.name === 'CodeText') {
        textFrom = Math.min(textFrom, child.from);
        textTo = Math.max(textTo, child.to);
      }
    }
    const folded = !on && name === 'FencedCode';
    if (folded) {
      for (const at of fenceAt) b.block(at, at + 1);
    } else {
      for (let child = node.node.firstChild; child; child = child.nextSibling) {
        if (child.name === 'CodeMark' || child.name === 'CodeInfo')
          b.mark(child.from, child.to, 'cm-formatting');
      }
    }
    const showFrom = folded && textTo > textFrom ? textFrom : node.from;
    const showTo = folded && textTo > textFrom ? textTo : node.to;
    forLines(doc, showFrom, showTo, (line) => {
      if (folded && fenceAt.has(line.from)) return;
      b.line(line.from, 'cm-code-line');
    });
    return false;
  }

  if (name === 'Table') {
    if (!active(state, node.from, node.to)) {
      const { rows, aligns } = readTable(node.node, doc);
      if (rows.length)
        b.block(node.from, node.to, { widget: new TableWidget(rows, aligns) });
      return false;
    }
    forLines(doc, node.from, node.to, (line) =>
      b.line(line.from, 'cm-table-src'),
    );
    return;
  }

  if (name === 'HorizontalRule') {
    const line = doc.lineAt(node.from);
    if (!active(state, line.from, line.to))
      b.block(line.from, line.to, { widget: new RuleWidget() });
    else b.mark(node.from, node.to, 'cm-formatting');
    return false;
  }

  if (name === 'Blockquote') {
    b.quotes.push({ from: node.from, to: node.to });
    const lead = /^(> ?)/.exec(b.text(node.from, node.to));
    let info: Callout | null = null;
    if (lead) {
      const restFrom = node.from + lead[0].length;
      const match = CALLOUT.exec(b.text(restFrom, node.to));
      if (match) {
        info = {
          from: node.from,
          to: node.to,
          kind: match[1].toLowerCase().replace(/[^\w-]/g, ''),
          markerFrom: restFrom,
          markerTo: restFrom + match[0].length,
        };
        b.callouts.push(info);
      }
    }
    const cls = info
      ? `cm-quote cm-callout cm-callout-${info.kind}`
      : 'cm-quote';
    forLines(doc, node.from, node.to, (line) => b.line(line.from, cls));
    if (info) {
      const on = active(state, node.from, node.to);
      if (on) b.mark(info.markerFrom, info.markerTo, 'cm-formatting');
      else b.replace(info.markerFrom, info.markerTo);
      const line = doc.lineAt(info.markerFrom);
      if (info.markerTo < line.to)
        b.mark(info.markerTo, line.to, 'cm-callout-title');
    }
    return;
  }

  if (name === 'QuoteMark') {
    const quote = b.quotes.find(
      (item) => node.from >= item.from && node.to <= item.to,
    );
    const on = quote ? active(state, quote.from, quote.to) : true;
    if (on) b.mark(node.from, node.to, 'cm-formatting');
    else
      b.replace(
        node.from,
        node.to + (b.text(node.to, node.to + 1) === ' ' ? 1 : 0),
      );
    return false;
  }

  if (name === 'ListItem') {
    const listMark = node.node.getChildren('ListMark')[0];
    const taskNode = node.node.getChildren('Task')[0];
    const task = taskNode && taskNode.getChildren('TaskMarker')[0];
    if (listMark && task) {
      const checked = /[xX]/.test(b.text(task.from, task.to));
      const line = doc.lineAt(listMark.from);
      if (checked) b.line(line.from, 'cm-task-done');
      if (active(state, listMark.from, task.to)) {
        b.mark(listMark.from, listMark.to, 'cm-formatting');
        b.mark(task.from, task.to, 'cm-formatting');
      } else {
        b.replace(listMark.from, task.to, {
          widget: new CheckWidget(checked),
        });
      }
    } else if (listMark) {
      if (active(state, node.from, node.to))
        b.mark(listMark.from, listMark.to, 'cm-formatting');
      else {
        const label = b.text(listMark.from, listMark.to);
        const number = /^\d/.test(label);
        b.replace(listMark.from, listMark.to, {
          widget: new BulletWidget(number ? label : '•', number),
        });
      }
    }
    return;
  }

  if (heading) {
    const level = heading[1];
    const marks = node.node.getChildren('HeaderMark');
    let from = node.from;
    let to = node.to;
    if (name.startsWith('ATX')) {
      const open = marks[0];
      if (open) {
        from = open.to;
        if (b.text(from, from + 1) === ' ') from += 1;
      }
      const close = marks[1];
      if (close) {
        to = close.from;
        if (b.text(to - 1, to) === ' ') to -= 1;
      }
    } else if (marks[0]) {
      to = marks[0].from;
      if (b.text(to - 1, to) === '\n') to -= 1;
    }
    b.mark(from, to, `cm-h${level}`);
    return;
  }

  if (name === 'HeaderMark') {
    const parent = node.node.parent;
    const on = parent ? active(state, parent.from, parent.to) : true;
    const setext = parent && parent.name.startsWith('Setext');
    if (!on && setext) {
      b.block(node.from, node.to);
    } else if (!on && parent && node.from === parent.from) {
      let to = node.to;
      if (b.text(to, to + 1) === ' ') to += 1;
      b.replace(node.from, to);
    } else if (!on) {
      let from = node.from;
      if (b.text(from - 1, from) === ' ') from -= 1;
      b.replace(from, node.to);
    } else b.mark(node.from, node.to, 'cm-formatting');
    return false;
  }

  if (INLINE[name]) {
    const on = active(state, node.from, node.to);
    b.mark(node.from, node.to, INLINE[name]);
    for (let child = node.node.firstChild; child; child = child.nextSibling) {
      if (
        child.name === 'EmphasisMark' ||
        child.name === 'StrikethroughMark' ||
        child.name === 'CodeMark'
      ) {
        if (on) b.mark(child.from, child.to, 'cm-formatting');
        else b.replace(child.from, child.to);
      }
    }
    return;
  }

  if (name === 'WikiLink') {
    const on = active(state, node.from, node.to);
    const open = node.node.firstChild;
    const close = open && open.nextSibling;
    const embed = b.text(node.from, node.from + 1) === '!';
    const cls = embed ? 'cm-embed' : 'cm-wikilink';
    if (!open || !close || close.name !== 'WikiLinkMark') {
      b.mark(node.from, node.to, cls);
      return false;
    }
    const inner = b.text(open.to, close.from);
    const pipe = pipeIndex(inner);
    const imageUrl = state.facet(noteHost).imageUrl;
    if (!on && embed && imageUrl) {
      const { target, alias } = wikiParts(inner);
      if (isImageName(target)) {
        const size = SIZE.test(alias) ? parseInt(alias, 10) : null;
        b.replace(node.from, node.to, {
          widget: new ImageWidget(
            target.split('#')[0],
            size || !alias ? target : alias,
            false,
            imageUrl,
            size,
          ),
        });
        return false;
      }
    }
    if (on) {
      b.mark(open.from, open.to, 'cm-formatting');
      b.mark(close.from, close.to, 'cm-formatting');
      b.mark(open.to, close.from, cls);
    } else if (pipe >= 0 && embed && SIZE.test(inner.slice(pipe + 1))) {
      b.replace(open.from, open.to);
      b.replace(open.to + pipe, close.to);
      b.mark(open.to, open.to + pipe, cls);
    } else if (pipe >= 0) {
      b.replace(open.from, open.to + pipe + 1);
      b.replace(close.from, close.to);
      b.mark(open.to + pipe + 1, close.from, cls);
    } else {
      b.replace(open.from, open.to);
      b.replace(close.from, close.to);
      b.mark(open.to, close.from, cls);
    }
    return false;
  }

  if (name === 'Tag') {
    b.mark(node.from, node.to, 'cm-tag');
    return false;
  }

  if (name === 'Link' || name === 'Autolink') {
    if (
      b.callouts.some(
        (item) => node.from >= item.markerFrom && node.to <= item.markerTo,
      )
    )
      return false;
    const on = active(state, node.from, node.to);
    let cursor = node.from;
    for (let child = node.node.firstChild; child; child = child.nextSibling) {
      if (child.from > cursor) b.mark(cursor, child.from, 'cm-link');
      if (child.name === 'URL' && (name === 'Autolink' || on))
        b.mark(
          child.from,
          child.to,
          name === 'Autolink' ? 'cm-link' : 'cm-formatting',
        );
      else if (child.name === 'URL' || child.name === 'LinkMark') {
        if (on) b.mark(child.from, child.to, 'cm-formatting');
        else b.replace(child.from, child.to);
      }
      cursor = Math.max(cursor, child.to);
    }
    if (cursor < node.to) b.mark(cursor, node.to, 'cm-link');
    return false;
  }

  if (name === 'Image') {
    if (!active(state, node.from, node.to)) {
      const { alt, src } = imageParts(b.text(node.from, node.to));
      b.replace(node.from, node.to, {
        widget: new ImageWidget(
          localPath(src),
          alt,
          state.facet(remoteImages),
          state.facet(noteHost).imageUrl ?? null,
        ),
      });
    } else {
      for (let child = node.node.firstChild; child; child = child.nextSibling) {
        if (child.name === 'LinkMark' || child.name === 'URL')
          b.mark(child.from, child.to, 'cm-formatting');
      }
    }
    return false;
  }

  if (name === 'Escape') {
    if (!active(state, node.from, node.to)) b.replace(node.from, node.from + 1);
    return false;
  }
}

export function buildDecorations(state: EditorState): DecorationSet {
  const b = new Builder(state);
  const tree = syntaxTree(state);
  tree.iterate({
    enter(node) {
      return decorate(node, b);
    },
  });
  // An unfinished parse still leaves a usable tree; what isn't parsed yet
  // shows as plain text until the parser catches up (see update below).
  return b.items.length ? b.finish() : Decoration.none;
}

// A state field, not a view plugin. Plugin decorations are applied too
// late to change the line layout, and CodeMirror refuses block widgets
// from them. A rule, a table, or collapsed properties would throw and
// leave the rest of the note blank.
export const previewField = StateField.define<DecorationSet>({
  create(state) {
    return buildDecorations(state);
  },
  update(decos, tr) {
    // Transaction.selection is set only when this transaction moves
    // the cursor. (selectionSet lives on view updates, not here.)
    // The parser only reaches a little past the viewport, then finishes
    // in the background as the note scrolls. That lands as a transaction
    // with a new tree and no edit, so a changed tree rebuilds too, or
    // text scrolled into view stays plain until it's clicked.
    return tr.docChanged ||
      tr.selection ||
      syntaxTree(tr.startState) !== syntaxTree(tr.state)
      ? buildDecorations(tr.state)
      : decos;
  },
  provide: (field) => EditorView.decorations.from(field),
});

export type LivePreviewOptions = {
  // Fetch and show http(s) images. Off by default.
  remoteImages?: boolean;
};

export function livePreview(options: LivePreviewOptions = {}): Extension {
  return [previewField, remoteImages.of(Boolean(options.remoteImages))];
}
