// The `.list` format and its edits, ported from the server's
// apps/files/listfmt.py, which is the source of truth. The fixtures in
// native/crates/vj-model/tests/ are computed from that module
// (server/scripts/list_fixtures.py), and the tests here run against them, so
// this can't drift from it: change listfmt.py first, then this.
//
// One difference: the server gives every item an ID when it parses a list.
// The native app leaves new items without one until the server has them, so
// parse() can leave them empty (missingIds: 'leave') and serialize() writes
// such an item without its ^id.

export const ID_ALPHABET = 'abcdefghijklmnopqrstuvwxyz0123456789';
export const ID_LENGTH = 6;
export const MAX_TEXT_LENGTH = 500;
export const MAX_NOTE_LENGTH = 400;

const ITEM_RE = /^- \[( |x|X)\] (.*?)(?: \^([a-z0-9]+))?$/;
const NOTE_RE = /^(.*?)\s*\[\[([^[\]|#^\n]+)(?:\|[^[\]\n]*)?\]\]$/;
const SECTION_RE = /^## (.+)$/;
const FRONTMATTER_KEY_RE = /^([A-Za-z_][A-Za-z0-9_-]*):(?: (.*))?$/;

export class ListFormatError extends Error {
  name = 'ListFormatError';
}

export class ItemNotFound extends Error {
  name = 'ItemNotFound';
  constructor(readonly itemId: string) {
    super(`no item with id ${pyRepr(itemId)}`);
  }
}

export interface Item {
  id: string;
  text: string;
  checked: boolean;
  section: string | null;
  // The linked note's path as written in the [[link]], or null.
  note: string | null;
}

export interface ListDoc {
  title: string;
  items: Item[];
  // The section headings, in order, those with no items too. Read it with
  // sections(), which adds any an item has just been put in.
  sections: string[];
  // Frontmatter keys other than type and title, in order.
  extra: [string, string][];
}

export type Op =
  | { op: 'add'; text: string; section?: string | null; checked?: boolean }
  | { op: 'check' | 'uncheck' | 'remove'; id: string }
  | { op: 'rename'; id: string; text: string }
  | {
      op: 'move';
      id: string;
      section?: string | null;
      position?: number | null;
    }
  | { op: 'set_note'; id: string; note: string | null }
  | { op: 'clear_checked' }
  | { op: 'set_title'; title: string }
  | { op: 'add_section' | 'remove_section'; section: string }
  | { op: 'rename_section'; section: string; name: string }
  | { op: 'move_section'; section: string; position: number };

export const OPS = [
  'add',
  'check',
  'uncheck',
  'rename',
  'move',
  'remove',
  'clear_checked',
  'set_title',
  'set_note',
  'add_section',
  'rename_section',
  'move_section',
  'remove_section',
];

/** Section names in order, empty ones included. */
export function sections(doc: ListDoc): string[] {
  const seen = [...new Set(doc.sections)];
  for (const item of doc.items)
    if (item.section !== null && !seen.includes(item.section))
      seen.push(item.section);
  return seen;
}

/** Items in file order: unsectioned first, then each section in order. */
export function normalize(doc: ListDoc): void {
  const order = new Map<string | null, number>([[null, 0]]);
  doc.sections = sections(doc);
  doc.sections.forEach((name, n) => order.set(name, n + 1));
  // Array.prototype.sort is stable, as Python's is.
  doc.items.sort((a, b) => order.get(a.section)! - order.get(b.section)!);
}

export function randomId(doc: ListDoc): string {
  const taken = new Set(doc.items.map((item) => item.id));
  for (;;) {
    const bytes = crypto.getRandomValues(new Uint8Array(ID_LENGTH));
    const candidate = [...bytes]
      .map((byte) => ID_ALPHABET[byte % ID_ALPHABET.length])
      .join('');
    if (!taken.has(candidate)) return candidate;
  }
}

export function cleanText(text: unknown): string {
  if (typeof text !== 'string')
    throw new ListFormatError('item text must be a string');
  const value = pyStrip(text);
  if (!value) throw new ListFormatError("item text can't be empty");
  if (value.includes('\n') || value.includes('\r'))
    throw new ListFormatError("item text can't contain a line break");
  if ([...value].length > MAX_TEXT_LENGTH)
    throw new ListFormatError(
      `item text is longer than ${MAX_TEXT_LENGTH} characters`,
    );
  if (/ \^[a-z0-9]+$/.test(value))
    throw new ListFormatError("item text can't end with a ^id");
  return value;
}

export function cleanNote(note: unknown): string | null {
  if (note === null || note === undefined) return null;
  if (typeof note !== 'string')
    throw new ListFormatError('note must be a string');
  let value = pyStrip(note).replace(/^\/+|\/+$/g, '');
  if (value.startsWith('[[') && value.endsWith(']]'))
    value = pyStrip(value.slice(2, -2));
  if (!value) return null;
  if (/[[\]|#^\n\r]/.test(value))
    throw new ListFormatError(
      "a note path can't contain [ ] | # ^ or a line break",
    );
  if ([...value].length > MAX_NOTE_LENGTH)
    throw new ListFormatError(
      `note path is longer than ${MAX_NOTE_LENGTH} characters`,
    );
  return value;
}

export function cleanSection(section: unknown): string | null {
  if (section === null || section === undefined) return null;
  if (typeof section !== 'string')
    throw new ListFormatError('section must be a string');
  const value = pyStrip(section);
  if (!value) return null;
  if (value.includes('\n') || value.includes('\r'))
    throw new ListFormatError("section can't contain a line break");
  if ([...value].length > 100)
    throw new ListFormatError('section is longer than 100 characters');
  return value;
}

export function cleanTitle(title: unknown): string {
  if (typeof title !== 'string' || !pyStrip(title))
    throw new ListFormatError("title can't be empty");
  const value = pyStrip(title);
  if (value.includes('\n') || value.includes('\r'))
    throw new ListFormatError("title can't contain a line break");
  if ([...value].length > 200)
    throw new ListFormatError('title is longer than 200 characters');
  return value;
}

export interface ParseOptions {
  // 'assign' (the server's way) gives an item without an ^id a new one;
  // 'leave' keeps it empty, for the server to assign when it syncs.
  missingIds?: 'assign' | 'leave';
  newId?: (doc: ListDoc) => string;
}

export function parse(text: string, options: ParseOptions = {}): ListDoc {
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  if (!lines.length || pyStrip(lines[0]) !== '---')
    throw new ListFormatError('a list starts with frontmatter (---)');
  let end = -1;
  for (let i = 1; i < lines.length; i++)
    if (pyStrip(lines[i]) === '---') {
      end = i;
      break;
    }
  if (end < 0) throw new ListFormatError("frontmatter isn't closed with ---");

  const meta = new Map<string, string>();
  for (let n = 1; n < end; n++) {
    const line = lines[n];
    if (!pyStrip(line)) continue;
    const m = FRONTMATTER_KEY_RE.exec(line);
    if (!m)
      throw new ListFormatError(
        `line ${n + 1}: frontmatter must be key: value`,
      );
    meta.set(m[1], pyStrip(m[2] ?? ''));
  }
  if (meta.get('type') !== 'list')
    throw new ListFormatError('frontmatter must say type: list');
  if (!meta.has('title'))
    throw new ListFormatError('frontmatter must have a title');
  const doc: ListDoc = {
    title: cleanTitle(unquote(meta.get('title')!)),
    items: [],
    sections: [],
    extra: [...meta].filter(([key]) => key !== 'type' && key !== 'title'),
  };

  let section: string | null = null;
  const missing: Item[] = [];
  for (let index = end + 1; index < lines.length; index++) {
    const line = lines[index];
    const n = index + 1;
    if (!pyStrip(line)) continue;
    let m = SECTION_RE.exec(line);
    if (m) {
      section = cleanSection(m[1]);
      if (section !== null && !doc.sections.includes(section))
        doc.sections.push(section);
      continue;
    }
    m = ITEM_RE.exec(line);
    if (m) {
      let text = pyStrip(m[2]);
      let note: string | null = null;
      // "- [ ] [[Plan]]" alone is an item called [[Plan]], not a note.
      const linked = NOTE_RE.exec(text);
      if (linked && pyStrip(linked[1])) {
        text = pyStrip(linked[1]);
        note = pyStrip(linked[2]) || null;
      }
      const item: Item = {
        id: m[3] ?? '',
        text,
        checked: m[1] !== ' ',
        section,
        note,
      };
      if (!item.text) throw new ListFormatError(`line ${n}: item has no text`);
      if (item.id && doc.items.some((other) => other.id === item.id))
        throw new ListFormatError(
          `line ${n}: item id ^${item.id} is used twice`,
        );
      doc.items.push(item);
      if (!item.id) missing.push(item);
      continue;
    }
    throw new ListFormatError(
      `line ${n}: a list can only hold - [ ] items and ## sections`,
    );
  }
  if (options.missingIds !== 'leave') {
    const newId = options.newId ?? randomId;
    for (const item of missing) item.id = newId(doc);
  }
  return doc;
}

export function serialize(doc: ListDoc): string {
  const out = ['---', 'type: list', `title: ${quote(doc.title)}`];
  for (const [key, value] of doc.extra)
    out.push(value ? `${key}: ${value}` : `${key}:`);
  out.push('---');
  for (const item of doc.items)
    if (item.section === null) out.push(itemLine(item));
  for (const section of sections(doc)) {
    out.push(`## ${section}`);
    for (const item of doc.items)
      if (item.section === section) out.push(itemLine(item));
  }
  return out.join('\n') + '\n';
}

export function newList(title: string): ListDoc {
  return { title: cleanTitle(title), items: [], sections: [], extra: [] };
}

export function find(doc: ListDoc, id: string): Item {
  const item = doc.items.find((other) => other.id === id);
  if (!item) throw new ItemNotFound(id);
  return item;
}

export interface ApplyOptions {
  // An ID for a new item. The server's way is random; the native app
  // leaves it empty, for the server to fill in.
  newId?: (doc: ListDoc) => string;
}

/** Apply one edit, as the server's apply_op does. Changes doc in place and
 * returns the item it made or changed, if any. */
export function applyOp(
  doc: ListDoc,
  op: Op,
  options: ApplyOptions = {},
): Item | null {
  const result = apply(doc, op, options);
  normalize(doc);
  return result;
}

function apply(doc: ListDoc, op: Op, options: ApplyOptions): Item | null {
  if (!op || typeof op !== 'object')
    throw new ListFormatError('an edit must be an object');
  const kind = (op as { op: unknown }).op;
  if (typeof kind !== 'string' || !OPS.includes(kind))
    throw new ListFormatError(
      `unknown edit ${pyRepr(kind)}; expected one of ${pyList([...OPS].sort())}`,
    );
  if (op.op === 'add') {
    const item: Item = {
      id: '',
      text: cleanText(op.text),
      checked: Boolean(op.checked),
      section: cleanSection(op.section),
      note: null,
    };
    item.id = (options.newId ?? randomId)(doc);
    doc.items.push(item);
    return item;
  }
  if (op.op === 'clear_checked') {
    doc.items = doc.items.filter((item) => !item.checked);
    return null;
  }
  if (op.op === 'set_title') {
    doc.title = cleanTitle(op.title);
    return null;
  }
  if (
    op.op === 'add_section' ||
    op.op === 'rename_section' ||
    op.op === 'move_section' ||
    op.op === 'remove_section'
  ) {
    editSection(doc, op);
    return null;
  }
  const id = (op as { id?: unknown }).id;
  if (typeof id !== 'string' || !id)
    throw new ListFormatError(`${op.op} needs an item id`);
  const item = find(doc, id);
  switch (op.op) {
    case 'check':
    case 'uncheck':
      item.checked = op.op === 'check';
      break;
    case 'rename':
      item.text = cleanText(op.text);
      break;
    case 'move': {
      const position = op.position;
      if (
        position !== undefined &&
        position !== null &&
        !Number.isInteger(position)
      )
        throw new ListFormatError('position must be a whole number');
      doc.items.splice(doc.items.indexOf(item), 1);
      item.section = cleanSection(op.section);
      const peers = doc.items
        .map((other, index) => (other.section === item.section ? index : -1))
        .filter((index) => index >= 0);
      let index: number;
      if (
        position === undefined ||
        position === null ||
        position >= peers.length
      )
        index = peers.length ? peers.at(-1)! + 1 : doc.items.length;
      else {
        if (position < 0)
          throw new ListFormatError("position can't be negative");
        index = peers[position];
      }
      doc.items.splice(index, 0, item);
      break;
    }
    case 'set_note':
      item.note = cleanNote(op.note);
      break;
    case 'remove':
      doc.items.splice(doc.items.indexOf(item), 1);
      break;
  }
  return item;
}

function sectionName(value: unknown): string {
  const name = cleanSection(value);
  if (name === null) throw new ListFormatError('a section needs a name');
  return name;
}

function editSection(
  doc: ListDoc,
  op: Extract<
    Op,
    {
      op: 'add_section' | 'rename_section' | 'move_section' | 'remove_section';
    }
  >,
) {
  const all = sections(doc);
  if (op.op === 'add_section') {
    const name = sectionName(op.section);
    doc.sections = all.includes(name) ? all : [...all, name];
    return;
  }
  const old = cleanSection(op.section);
  if (old === null) throw new ListFormatError('which section?');
  if (!all.includes(old))
    throw new ListFormatError(`there's no section called "${old}"`);
  if (op.op === 'rename_section') {
    const name = sectionName(op.name);
    if (name !== old && all.includes(name))
      throw new ListFormatError(`there's already a section called "${name}"`);
    doc.sections = all.map((other) => (other === old ? name : other));
    for (const item of doc.items) if (item.section === old) item.section = name;
  } else if (op.op === 'move_section') {
    if (!Number.isInteger(op.position))
      throw new ListFormatError('position must be a whole number');
    if (op.position < 0)
      throw new ListFormatError("position can't be negative");
    doc.sections = all.filter((other) => other !== old);
    doc.sections.splice(op.position, 0, old);
  } else {
    doc.sections = all.filter((other) => other !== old);
    for (const item of doc.items) if (item.section === old) item.section = null;
  }
}

/** A copy that edits can't reach back through. */
export function clone(doc: ListDoc): ListDoc {
  return {
    title: doc.title,
    items: doc.items.map((item) => ({ ...item })),
    sections: [...doc.sections],
    extra: doc.extra.map(([key, value]) => [key, value]),
  };
}

// "- milk", "* [ ] eggs", "1. bread": a pasted list. The marker isn't the item.
const LIST_MARKER = /^\s*(?:[-*+•]|\d+[.)])\s+(?:\[[ xX]\]\s+)?/;

/** What someone typed in the add box, as items: one per line, so pasting a
 * list adds each of its lines. As the server's _ops_from_form. */
export function itemsFromInput(text: string): string[] {
  if (!/[\r\n]/.test(text)) return pyStrip(text) ? [text] : [];
  return text
    .split(/\r\n|\r|\n/)
    .map((line) => pyStrip(line.replace(LIST_MARKER, '')))
    .filter(Boolean);
}

function itemLine(item: Item): string {
  const note = item.note ? ` [[${item.note}]]` : '';
  const id = item.id ? ` ^${item.id}` : '';
  return `- [${item.checked ? 'x' : ' '}] ${item.text}${note}${id}`;
}

export function quote(value: string): string {
  if (/[:#[\]{}&*!|>'"%@`]|^[-?\s]|\s$/.test(value))
    return '"' + value.replace(/\\/g, '\\\\').replace(/"/g, '\\"') + '"';
  return value;
}

function unquote(value: string): string {
  if (value.length >= 2 && value[0] === '"' && value.at(-1) === '"')
    return value.slice(1, -1).replace(/\\"/g, '"').replace(/\\\\/g, '\\');
  if (value.length >= 2 && value[0] === "'" && value.at(-1) === "'")
    return value.slice(1, -1).replace(/''/g, "'");
  return value;
}

// Python's str.strip() with no argument strips what str.isspace() says is
// space. That isn't quite JS's \s (no U+FEFF; \x1c-\x1f and U+0085 too).
const PY_SPACE =
  '\\t\\n\\v\\f\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000';
const PY_STRIP = new RegExp(`^[${PY_SPACE}]+|[${PY_SPACE}]+$`, 'g');
function pyStrip(value: string): string {
  return value.replace(PY_STRIP, '');
}

function pyRepr(value: unknown): string {
  if (typeof value === 'string') {
    const q = value.includes("'") && !value.includes('"') ? '"' : "'";
    const body = value.replace(/\\/g, '\\\\').replace(/\n/g, '\\n');
    return q + (q === "'" ? body.replace(/'/g, "\\'") : body) + q;
  }
  if (value === undefined || value === null) return 'None';
  if (typeof value === 'boolean') return value ? 'True' : 'False';
  return String(value);
}

function pyList(values: string[]): string {
  return '[' + values.map(pyRepr).join(', ') + ']';
}
