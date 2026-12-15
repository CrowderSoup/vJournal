import type { Collection, CollectionColour, Entry, SearchHit } from './types';
import { isHidden } from './tabs';

export const VALID_COLOURS: CollectionColour[] = [
  'teal',
  'copper',
  'plum',
  'moss',
  'slate',
];

export function tagKey(raw: string): string {
  return raw.trim().replace(/^#/, '').toLowerCase();
}

export function matchesTag(fileTagKey: string, collTagKey: string): boolean {
  const k = tagKey(fileTagKey);
  const c = tagKey(collTagKey);
  return !!k && !!c && (k === c || k.startsWith(c + '/'));
}

export function sectionKey(
  fileTagKey: string,
  collTagKey: string,
): string | null {
  const k = tagKey(fileTagKey);
  const prefix = tagKey(collTagKey) + '/';
  if (!k.startsWith(prefix)) return null;
  const seg = k.slice(prefix.length).split('/')[0];
  return seg || null;
}

export function sectionLabel(key: string): string {
  const words = key.replace(/[-_]+/g, ' ').trim();
  return words ? words[0].toUpperCase() + words.slice(1) : key;
}

export function stripPrefix(title: string, hidePrefix: string): string {
  if (!hidePrefix) return title;
  if (title.toLowerCase().startsWith(hidePrefix.toLowerCase())) {
    const trimmed = title.slice(hidePrefix.length).trimStart();
    if (trimmed) return trimmed;
  }
  return title;
}

/** The prefix to suggest hiding when two or more of a tag's notes start with
 * `<name> - `, `<name> — ` or `<name>: `, as the server's detect_prefix
 * (server-prefix-fixtures.json holds the two together). */
export function detectPrefix(titles: string[], name: string): string {
  const base = name.trim();
  if (!base || titles.length < 2) return '';
  for (const sep of [' - ', ' — ', ': ']) {
    const candidate = base + sep;
    const folded = candidate.toLowerCase();
    const matches = titles.filter(
      (t) => t.toLowerCase().startsWith(folded) && t.length > candidate.length,
    );
    // The first match's own casing.
    if (matches.length >= 2) return matches[0].slice(0, candidate.length);
  }
  return '';
}

export function entryTitle(entry: Entry): string {
  return (
    entry.title ||
    entry.path
      .split('/')
      .at(-1)!
      .replace(/\.(md|list)$/, '')
  );
}

const FM_DELIM_RE = /^---[ \t]*$/;
const YAML_KEY_RE = /^("[^"]*"|'[^']*'|[^\s#'"][^\n]*?)[ \t]*:(?:[ \t]+(.*))?$/;
const BLOCK_SCALAR_RE = /^([|>])([-+]?)\d?[-+]?(?:[ \t]+#.*)?$/;
const FENCE_OPEN_RE = /^(?:[ \t]*>)*[ \t]*(`{3,}|~{3,})(.*)$/;
const WIKILINK_RE = /(!?)\[\[([^\[\]\n]+?)\]\]/g;
const BODY_TAG_RE = /(?<!\S)#([^\s!"#$%&'()*+,.:;<=>?@[\\\]^`{|}~]+)/g;

function splitLinesRaw(
  text: string,
  pos = 0,
): Array<[line: string, start: number, after: number]> {
  const out: Array<[string, number, number]> = [];
  const len = text.length;
  while (pos < len) {
    const nl = text.indexOf('\n', pos);
    const end = nl === -1 ? len : nl;
    const after = nl === -1 ? len : nl + 1;
    const line = text.slice(pos, end).replace(/\r$/, '');
    out.push([line, pos, after]);
    pos = after;
  }
  return out;
}

function splitFrontmatterLoose(text: string): [string | null, number] {
  const start = text.startsWith('\ufeff') ? 1 : 0;
  const lines = splitLinesRaw(text, start);
  if (!lines.length || !FM_DELIM_RE.test(lines[0][0])) return [null, 0];
  const blockStart = lines[0][2];
  for (let i = 1; i < lines.length; i++) {
    if (FM_DELIM_RE.test(lines[i][0])) {
      return [text.slice(blockStart, lines[i][1]), lines[i][2]];
    }
  }
  return [null, 0];
}

function isYamlItem(line: string): boolean {
  return line === '-' || line.startsWith('- ');
}

function isYamlComment(line: string): boolean {
  return line.trimStart().startsWith('#');
}

function unquoteYamlKey(key: string): string {
  const k = key.trim();
  if (
    k.length >= 2 &&
    k[0] === k[k.length - 1] &&
    (k[0] === '"' || k[0] === "'")
  ) {
    return k.slice(1, -1);
  }
  return k;
}

function closingBracket(v: string): number {
  let depth = 0;
  let quote: string | null = null;
  let escaped = false;
  for (let i = 0; i < v.length; i++) {
    const c = v[i];
    if (quote) {
      if (escaped) escaped = false;
      else if (c === '\\' && quote === '"') escaped = true;
      else if (c === quote) quote = null;
    } else if (c === '"' || c === "'") {
      quote = c;
    } else if (c === '[' || c === '{') {
      depth += 1;
    } else if (c === ']' || c === '}') {
      depth -= 1;
      if (depth === 0) return i;
    }
  }
  return -1;
}

function splitFlow(inner: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  let quote: string | null = null;
  let escaped = false;
  let start = 0;
  for (let i = 0; i < inner.length; i++) {
    const c = inner[i];
    if (quote) {
      if (escaped) escaped = false;
      else if (c === '\\' && quote === '"') escaped = true;
      else if (c === quote) quote = null;
    } else if (c === '"' || c === "'") {
      quote = c;
    } else if (c === '[' || c === '{') {
      depth += 1;
    } else if (c === ']' || c === '}') {
      depth -= 1;
    } else if (c === ',' && depth === 0) {
      parts.push(inner.slice(start, i));
      start = i + 1;
    }
  }
  parts.push(inner.slice(start));
  return parts;
}

type FmValue = null | string | FmValue[] | Record<string, never>;

function parseYamlScalar(raw: string): FmValue {
  const v = raw.trim();
  if (!v) return null;
  if (v[0] === '"') {
    const m = /^"((?:[^"\\]|\\.)*)"/.exec(v);
    if (!m) return v;
    try {
      return JSON.parse(`"${m[1]}"`) as string;
    } catch {
      return m[1];
    }
  }
  if (v[0] === "'") {
    const m = /^'((?:[^']|'')*)'/.exec(v);
    if (!m) return v;
    return m[1].replace(/''/g, "'");
  }
  if (v[0] === '[' || v[0] === '{') {
    const end = closingBracket(v);
    if (end < 0) return v;
    if (v[0] === '{') return {};
    return splitFlow(v.slice(1, end))
      .filter((p) => p.trim())
      .map((p) => parseYamlScalar(p));
  }
  const trimmed = v.split(/[ \t]#/, 1)[0].trimEnd();
  if (
    trimmed === '~' ||
    trimmed === 'null' ||
    trimmed === 'Null' ||
    trimmed === 'NULL'
  ) {
    return null;
  }
  return trimmed;
}

function parseYamlBlockForTags(lines: string[]): FmValue {
  const content = lines.filter((l) => l.trim() && !isYamlComment(l));
  if (!content.length) return null;
  const indent = Math.min(
    ...content.map((l) => l.length - l.replace(/^[ \t]+/, '').length),
  );
  const dedented = lines.map((l) => (l.trim() ? l.slice(indent) : ''));
  const first = dedented.find((l) => l.trim() && !isYamlComment(l));
  if (!first || !isYamlItem(first)) return {};
  const items: string[][] = [];
  for (const line of dedented) {
    if (!line.trim() || isYamlComment(line)) continue;
    if (isYamlItem(line)) {
      items.push([line.slice(2)]);
    } else if (/^[ \t]/.test(line) && items.length) {
      items[items.length - 1].push(line);
    }
  }
  return items.map((item) => {
    const head = item[0].trim();
    const rest = item.slice(1);
    if (
      !head ||
      isYamlItem(head) ||
      (!`'"[{#`.includes(head[0]) && YAML_KEY_RE.test(head))
    ) {
      return {};
    }
    if (rest.length) {
      return parseYamlScalar(
        [head, ...rest.map((r) => r.trim()).filter(Boolean)].join(' '),
      );
    }
    return parseYamlScalar(head);
  });
}

function frontmatterTagNames(block: string): string[] {
  const lines = block.split('\n').map((l) => l.replace(/\r$/, ''));
  const out: string[] = [];
  const pushSplit = (s: string) => {
    for (const part of s.split(/[,\s]+/)) {
      const cleaned = part.trim().replace(/^#+/, '').replace(/\/+$/, '');
      if (cleaned) out.push(cleaned);
    }
  };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i++];
    if (!line.trim() || isYamlComment(line)) continue;
    if (/^[ \t]/.test(line) || isYamlItem(line)) continue;
    const m = YAML_KEY_RE.exec(line);
    if (!m) continue;
    const key = unquoteYamlKey(m[1]);
    let value = (m[2] ?? '').trim();
    if (value.startsWith('#')) value = '';
    let j = i;
    while (
      j < lines.length &&
      (!lines[j].trim() || /^[ \t]/.test(lines[j]) || isYamlItem(lines[j]))
    ) {
      j += 1;
    }
    while (j > i && !lines[j - 1].trim()) j -= 1;
    const child = lines.slice(i, j);
    i = j;

    const lower = key.toLowerCase();
    if (lower !== 'tags' && lower !== 'tag') continue;

    let parsed: FmValue = null;
    const header = BLOCK_SCALAR_RE.exec(value);
    if (header) {
      const nonEmpty = child.filter((l) => l.trim());
      const indent = nonEmpty.length
        ? Math.min(
            ...nonEmpty.map((l) => l.length - l.replace(/^[ \t]+/, '').length),
          )
        : 0;
      const stripped = child.map((l) => l.slice(indent));
      const joined =
        header[1] === '|'
          ? stripped.join('\n')
          : stripped
              .join('\n')
              .split('\n\n')
              .map((p) => p.replace(/\n/g, ' '))
              .join('\n');
      parsed = joined.replace(/\n+$/, '') + (header[2] === '-' ? '' : '\n');
    } else if (value) {
      const full = child.length
        ? [value, ...child.map((c) => c.trim()).filter(Boolean)].join(' ')
        : value;
      parsed = parseYamlScalar(full);
    } else if (child.length) {
      parsed = parseYamlBlockForTags(child);
    }

    if (typeof parsed === 'string') {
      pushSplit(parsed);
    } else if (Array.isArray(parsed)) {
      for (const item of parsed) {
        if (typeof item === 'string') pushSplit(item);
      }
    }
  }
  return out;
}

function blankSpans(text: string, spans: Array<[number, number]>): string {
  if (!spans.length) return text;
  const out: string[] = new Array(text.length);
  for (let i = 0; i < text.length; i++) out[i] = text[i];
  for (const [a, b] of spans) {
    for (let i = a; i < b; i++) {
      if (out[i] !== '\n') out[i] = ' ';
    }
  }
  return out.join('');
}

function maskCode(text: string, start: number): string {
  const spans: Array<[number, number]> = [];
  const prose: Array<[number, number]> = [];
  let segment = start;
  let fence: [string, number, number] | null = null;

  for (const [line, lineStart, after] of splitLinesRaw(text, start)) {
    if (!fence) {
      const m = FENCE_OPEN_RE.exec(line);
      if (m && !(m[1][0] === '`' && m[2].includes('`'))) {
        prose.push([segment, lineStart]);
        fence = [m[1][0], m[1].length, lineStart];
      }
    } else {
      const closeRe = new RegExp(
        `^(?:[ \\t]*>)*[ \\t]*\\${fence[0]}{${fence[1]},}[ \\t]*$`,
      );
      if (closeRe.test(line)) {
        spans.push([fence[2], after]);
        fence = null;
        segment = after;
      }
    }
  }
  if (fence) spans.push([fence[2], text.length]);
  else prose.push([segment, text.length]);

  for (const [a, b] of prose) {
    // Split paragraphs on blank lines (\n[ \t>\r]*(?=\n)).
    const blankRe = /\n[ \t>\r]*(?=\n)/g;
    blankRe.lastIndex = a;
    let pStart = a;
    const paras: Array<[number, number]> = [];
    let bm: RegExpExecArray | null;
    while ((bm = blankRe.exec(text)) !== null && bm.index < b) {
      paras.push([pStart, bm.index]);
      pStart = bm.index + bm[0].length;
    }
    paras.push([pStart, b]);

    for (const [pa, pb] of paras) {
      let pos = pa;
      while (pos < pb) {
        const idx = text.indexOf('`', pos);
        if (idx === -1 || idx >= pb) break;
        let openEnd = idx;
        while (openEnd < pb && text[openEnd] === '`') openEnd += 1;
        const n = openEnd - idx;
        let search = openEnd;
        let closeEnd = -1;
        while (search < pb) {
          const ci = text.indexOf('`', search);
          if (ci === -1 || ci >= pb) break;
          let ce = ci;
          while (ce < pb && text[ce] === '`') ce += 1;
          if (ce - ci === n) {
            closeEnd = ce;
            break;
          }
          search = ce;
        }
        if (closeEnd !== -1) {
          spans.push([idx, closeEnd]);
          pos = closeEnd;
        } else {
          pos = openEnd;
        }
      }
    }
  }
  return blankSpans(text, spans);
}

/** Extract tags (preserving first-seen spelling) following server `notefmt.py`. */
export function extractNoteTagNames(markdown: string): string[] {
  const seen = new Map<string, string>();
  const add = (name: string) => {
    const key = name.toLowerCase();
    if (key && !seen.has(key)) seen.set(key, name);
  };
  const [block, bodyStart] = splitFrontmatterLoose(markdown);
  if (block !== null) {
    for (const name of frontmatterTagNames(block)) add(name);
  }
  const masked = maskCode(markdown, bodyStart);
  const hidden: Array<[number, number]> = [];
  const hideFront = Math.max(bodyStart, markdown.startsWith('\ufeff') ? 1 : 0);
  if (hideFront > 0) hidden.push([0, hideFront]);
  WIKILINK_RE.lastIndex = 0;
  let wm: RegExpExecArray | null;
  while ((wm = WIKILINK_RE.exec(masked)) !== null) {
    hidden.push([wm.index, wm.index + wm[0].length]);
  }
  const body = blankSpans(masked, hidden);
  BODY_TAG_RE.lastIndex = 0;
  let tm: RegExpExecArray | null;
  while ((tm = BODY_TAG_RE.exec(body)) !== null) {
    const name = tm[1].replace(/\/+$/, '');
    if (name && !/^\d+$/.test(name)) add(name);
  }
  return [...seen.values()];
}

/** Extract casefolded tags from a Markdown note's frontmatter and body. */
export function extractNoteTags(markdown: string): Set<string> {
  return new Set(extractNoteTagNames(markdown).map((t) => t.toLowerCase()));
}

/** Shared collections owned by the user that match `newTags` and did NOT match `oldTags`. */
export function newlySharedCollections(
  collections: Collection[],
  oldTags: Iterable<string>,
  newTags: Iterable<string>,
): Collection[] {
  const oldSet = [...oldTags].map(tagKey).filter(Boolean);
  const newSet = [...newTags].map(tagKey).filter(Boolean);
  return collections.filter((c) => {
    if (c.role !== 'owner' || !c.shares.length) return false;
    const wasIn = oldSet.some((k) => matchesTag(k, c.tag_key));
    const nowIn = newSet.some((k) => matchesTag(k, c.tag_key));
    return nowIn && !wasIn;
  });
}

function ownerMatches(entry: Entry, collection: Collection): boolean {
  if (collection.role === 'owner') {
    return entry.role === 'owner';
  }
  // Shared collection: recipient sees the owner's files under Shared/<owner>/...
  const prefix = `Shared/${collection.owner}/`.toLowerCase();
  return entry.path.toLowerCase().startsWith(prefix);
}

export interface CollectionNoteItem {
  entry: Entry;
  title: string;
  displayTitle: string;
  tags: string[];
  subtags: string[];
}

export interface CollectionSection {
  key: string;
  label: string;
  items: CollectionNoteItem[];
}

export interface CollectionListItem {
  entry: Entry;
  title: string;
  done: number;
  total: number;
  tags: string[];
}

export interface CollectionFileItem {
  entry: Entry;
  name: string;
  tags: string[];
  isImage: boolean;
}

export interface CollectionOverlap {
  collection: Collection;
  bothCount: number;
  thisOnlyCount: number;
  otherOnlyCount: number;
}

export interface CollectionViewData {
  collection: Collection;
  overviewEntry: Entry | null;
  notes: CollectionNoteItem[];
  sections: CollectionSection[];
  unsectioned: CollectionNoteItem[];
  files: CollectionFileItem[];
  lists: CollectionListItem[];
  overlaps: CollectionOverlap[];
  totalCount: number;
}

const IMAGE_RE = /\.(png|jpe?g|gif|webp|svg|avif|bmp|ico)$/i;

function matchingEntryIds(
  collection: Collection,
  entries: Entry[],
  hitsById: Map<string, SearchHit>,
): Set<string> {
  const ids = new Set<string>();
  for (const entry of entries) {
    if (isHidden(entry) || !ownerMatches(entry, collection)) continue;
    const tags = hitsById.get(entry.id)?.tags ?? [];
    if (tags.some((t) => matchesTag(t, collection.tag_key))) {
      ids.add(entry.id);
    }
  }
  return ids;
}

export function collectionItemCount(
  collection: Collection,
  entries: Entry[],
  hitsById: Map<string, SearchHit>,
): number {
  return matchingEntryIds(collection, entries, hitsById).size;
}

export function buildCollectionView(
  collection: Collection,
  allCollections: Collection[],
  entries: Entry[],
  hitsById: Map<string, SearchHit>,
): CollectionViewData {
  const matched = matchingEntryIds(collection, entries, hitsById);
  const byRecent = (a: Entry, b: Entry) =>
    (b.modified_at ?? 0) - (a.modified_at ?? 0) ||
    entryTitle(a).localeCompare(entryTitle(b));

  const noteEntries = entries
    .filter((e) => e.kind === 'note' && matched.has(e.id))
    .sort(byRecent);
  const fileEntries = entries
    .filter((e) => e.kind === 'attachment' && matched.has(e.id))
    .sort(byRecent);
  const listEntries = entries
    .filter((e) => e.kind === 'list' && matched.has(e.id))
    .sort(byRecent);

  const overviewEntry = collection.overview_note_id
    ? (entries.find(
        (e) => e.id === collection.overview_note_id && e.kind === 'note',
      ) ?? null)
    : null;

  const notes: CollectionNoteItem[] = noteEntries.map((entry) => {
    const title = entryTitle(entry);
    const tags = hitsById.get(entry.id)?.tags ?? [];
    const subs = [
      ...new Set(
        tags
          .map((t) => sectionKey(t, collection.tag_key))
          .filter((s): s is string => !!s),
      ),
    ].sort();
    return {
      entry,
      title,
      displayTitle: stripPrefix(title, collection.hide_prefix),
      tags,
      subtags: subs,
    };
  });

  const buckets = new Map<string, CollectionNoteItem[]>();
  const unsectioned: CollectionNoteItem[] = [];
  for (const item of notes) {
    if (item.subtags.length) {
      for (const s of item.subtags) {
        const list = buckets.get(s) ?? [];
        list.push(item);
        buckets.set(s, list);
      }
    } else if (!overviewEntry || item.entry.id !== overviewEntry.id) {
      unsectioned.push(item);
    }
  }
  const sections: CollectionSection[] = [...buckets.entries()]
    .sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]))
    .map(([key, items]) => ({ key, label: sectionLabel(key), items }));

  const files: CollectionFileItem[] = fileEntries.map((entry) => ({
    entry,
    name: entry.path.split('/').at(-1)!,
    tags: hitsById.get(entry.id)?.tags ?? [],
    isImage: IMAGE_RE.test(entry.path),
  }));

  const lists: CollectionListItem[] = listEntries.map((entry) => {
    const hit = hitsById.get(entry.id);
    const left = hit?.items?.[0] ?? 0;
    const total = hit?.items?.[1] ?? 0;
    return {
      entry,
      title: entryTitle(entry),
      done: Math.max(0, total - left),
      total,
      tags: hit?.tags ?? [],
    };
  });

  const overlaps: CollectionOverlap[] = [];
  for (const other of allCollections) {
    if (
      other.id === collection.id ||
      other.is_archived ||
      other.owner !== collection.owner
    )
      continue;
    const otherIds = matchingEntryIds(other, entries, hitsById);
    let bothCount = 0;
    for (const id of matched) if (otherIds.has(id)) bothCount++;
    if (bothCount > 0) {
      overlaps.push({
        collection: other,
        bothCount,
        thisOnlyCount: matched.size - bothCount,
        otherOnlyCount: otherIds.size - bothCount,
      });
    }
  }
  overlaps.sort(
    (a, b) =>
      b.bothCount - a.bothCount ||
      a.collection.name.localeCompare(b.collection.name),
  );

  return {
    collection,
    overviewEntry,
    notes,
    sections,
    unsectioned,
    files,
    lists,
    overlaps,
    totalCount: matched.size,
  };
}

export function overlapNotes(
  view: CollectionViewData,
  other: Collection,
  entries: Entry[],
  hitsById: Map<string, SearchHit>,
  mode: 'both' | 'only',
): CollectionNoteItem[] {
  const otherIds = matchingEntryIds(other, entries, hitsById);
  return view.notes.filter((n) =>
    mode === 'only' ? !otherIds.has(n.entry.id) : otherIds.has(n.entry.id),
  );
}

export interface CollectionCrumb {
  collection: Collection;
  section: string;
  sectionKey: string;
}

export function collectionsForFile(
  collections: Collection[],
  entry: Entry | undefined,
  tags: Iterable<string>,
): CollectionCrumb[] {
  if (!entry) return [];
  const keys = [...tags].map(tagKey).filter(Boolean);
  if (!keys.length) return [];
  const out: CollectionCrumb[] = [];
  for (const c of collections) {
    if (c.is_archived || !ownerMatches(entry, c)) continue;
    if (keys.some((k) => matchesTag(k, c.tag_key))) {
      const sec = keys
        .map((k) => sectionKey(k, c.tag_key))
        .find((s): s is string => !!s);
      out.push({
        collection: c,
        section: sec ? sectionLabel(sec) : '',
        sectionKey: sec ?? '',
      });
    }
  }
  return out;
}

export interface TagSummaryRow {
  key: string;
  name: string;
  notesCount: number;
  filesCount: number;
  listsCount: number;
  total: number;
  collection: Collection | null;
}

export function allTagsSummary(
  entries: Entry[],
  hitsById: Map<string, SearchHit>,
  collections: Collection[],
): TagSummaryRow[] {
  const ownByKey = new Map<string, Collection>();
  for (const c of collections) {
    if (c.role === 'owner') ownByKey.set(c.tag_key, c);
  }
  const map = new Map<
    string,
    { name: string; notes: Set<string>; files: Set<string>; lists: Set<string> }
  >();
  for (const entry of entries) {
    if (isHidden(entry)) continue;
    const tags = hitsById.get(entry.id)?.tags ?? [];
    for (const raw of tags) {
      const k = tagKey(raw);
      if (!k) continue;
      let row = map.get(k);
      if (!row) {
        row = {
          name: raw.replace(/^#/, ''),
          notes: new Set(),
          files: new Set(),
          lists: new Set(),
        };
        map.set(k, row);
      }
      if (entry.kind === 'note') row.notes.add(entry.id);
      else if (entry.kind === 'attachment') row.files.add(entry.id);
      else if (entry.kind === 'list') row.lists.add(entry.id);
    }
  }
  return [...map.entries()]
    .map(([key, r]) => ({
      key,
      name: r.name,
      notesCount: r.notes.size,
      filesCount: r.files.size,
      listsCount: r.lists.size,
      total: r.notes.size + r.files.size + r.lists.size,
      collection: ownByKey.get(key) ?? null,
    }))
    .sort((a, b) => b.total - a.total || a.key.localeCompare(b.key));
}

// --- the Inbox, and filing (vTodo #609) -------------------------------------
// The same rules as the server's `apps.files.collections.inbox_excluded` and
// `unfiled`, held together by server-inbox-fixtures.json
// (server/scripts/collection_fixtures.py).

// Numbered because the name was taken ("2026-11-07 2") is still a daily note.
const DAILY_NAME = /^\d{4}-\d{2}-\d{2}( \d+)?$/;
const DREAMS_NAME = /^dreams \d{4}-\d{2}-\d{2}( \d+)?$/i;
const INBOX_SKIP_TAGS = ['template', 'agent-memory'];

/** Whether a file of its owner's never shows in the Inbox, whatever its
 * tags: daily notes, Dreams, templates, agent memories, notes on list items,
 * attachments, and hidden files ("_"). `name` keeps its suffix. */
export function inboxExcluded(
  kind: string,
  name: string,
  tags: Iterable<string>,
  itemNote: boolean,
): boolean {
  if (kind !== 'note' && kind !== 'list') return true;
  if (name.startsWith('_')) return true;
  if (kind === 'note') {
    const stem = name.replace(/\.md$/i, '');
    if (DAILY_NAME.test(stem) || DREAMS_NAME.test(stem)) return true;
    if (itemNote) return true;
  }
  for (const raw of tags) {
    const k = tagKey(raw);
    if (INBOX_SKIP_TAGS.some((skip) => k === skip || k.startsWith(skip + '/')))
      return true;
  }
  return false;
}

/** The Inbox: your own notes and lists, outside shared folders, in none of
 * your collections (archived ones still hold theirs), newest edit first. */
export function unfiledEntries(
  collections: Collection[],
  entries: Entry[],
  hitsById: Map<string, SearchHit>,
): Entry[] {
  const keys = collections
    .filter((c) => c.role === 'owner')
    .map((c) => c.tag_key);
  return entries
    .filter((e) => {
      if (e.role !== 'owner' || e.path.startsWith('Shared/')) return false;
      // An evicted note's tags are in its text, which isn't here: it can't
      // be told apart from an unfiled one, so it waits until it's back.
      if (e.kind === 'note' && !e.local) return false;
      const hit = hitsById.get(e.id);
      const tags = hit?.tags ?? [];
      const name = e.path.split('/').at(-1)!;
      if (inboxExcluded(e.kind, name, tags, !!hit?.item_note)) return false;
      return !tags.some((t) => keys.some((k) => matchesTag(t, k)));
    })
    .sort(
      (a, b) =>
        (b.modified_at ?? 0) - (a.modified_at ?? 0) ||
        entryTitle(a).localeCompare(entryTitle(b)),
    );
}

/** What filing `entry` into `collection` (and `section`) adds: the tag, or
 * null when it's already there (in the collection at all, without a
 * section; with one, that section's tag). */
export function filingTag(
  collection: Collection,
  tags: Iterable<string>,
  section = '',
): string | null {
  const sec = section.trim().replace(/^[#/]+/, '');
  const tag = sec ? `${collection.tag}/${sec}` : collection.tag;
  const have = [...tags].map(tagKey);
  const already = sec
    ? have.includes(tagKey(tag))
    : have.some((k) => matchesTag(k, collection.tag_key));
  return already ? null : tag;
}

/** The tags taking `entry` out of `collection` removes: its tag and every
 * `#tag/...` one. */
export function collectionTagsOn(
  collection: Collection,
  tags: Iterable<string>,
): string[] {
  return [...tags].filter((t) => matchesTag(t, collection.tag_key));
}

/** A section name as a tag segment: no spaces, no slashes, no #. */
export function cleanSection(raw: string): string | null {
  const s = raw.trim().replace(/^[#/]+/, '');
  if (!s) return '';
  return /^[^\s!"#$%&'()*+,./:;<=>?@[\\\]^`{|}~]+$/.test(s) && !/^\d+$/.test(s)
    ? s
    : null;
}
