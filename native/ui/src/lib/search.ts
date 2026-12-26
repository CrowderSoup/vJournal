// The search results view: what the daemon's search found, joined to the
// files the app knows, then filtered the way the web app's /search/ is: by
// type, tag, when it changed, and sorted by match or by date.
import { isHidden, tabOf } from './tabs';
import type { Entry, SearchHit } from './types';

export type Kind = '' | 'notes' | 'lists' | 'files';
export type Changed = '' | 'week' | 'month';
export type Sort = '' | 'recent';
export interface Filters {
  kind: Kind;
  tag: string;
  changed: Changed;
  sort: Sort;
  /** Only what's under Shared: Show more from the Shared tab. */
  shared: boolean;
}
export const NO_FILTERS: Filters = {
  kind: '',
  tag: '',
  changed: '',
  sort: '',
  shared: false,
};
// The first of each is the default, as on the web.
export const KINDS: [Kind, string][] = [
  ['', 'All'],
  ['notes', 'Notes'],
  ['lists', 'Lists'],
  ['files', 'Files'],
];
export const CHANGES: [Changed, string][] = [
  ['', 'Any time'],
  ['week', 'This week'],
  ['month', 'This month'],
];
export const SORTS: [Sort, string][] = [
  ['', 'Best match'],
  ['recent', 'Recent'],
];
const DAYS: Record<Exclude<Changed, ''>, number> = { week: 7, month: 31 };
const DAY = 86_400_000;
/** Rows the view shows at most. Everything is local, but a long list of
 * buttons is slow to lay out on a phone. */
export const RESULTS_CAP = 200;

export interface Result {
  entry: Entry;
  snippet: string;
  tags: string[];
  /** A list's items: [left to do, all]. */
  items?: [number, number];
}

const tagMatches = (tags: string[], want: string) => {
  const key = want.toLowerCase();
  return tags.some((tag) => {
    const t = tag.toLowerCase();
    return t === key || t.startsWith(key + '/');
  });
};

/** The results for `text`: the daemon's hits, best first, then files whose
 * title or path has the text but whose body isn't indexed yet (metadata
 * only). Nothing typed means every note, list and file (images, PDFs),
 * newest edit first, as on the web. */
export function results(
  entries: Entry[],
  hits: SearchHit[],
  text: string,
  filters: Filters,
  now: number,
): Result[] {
  const typed = text.trim().toLowerCase();
  const found = new Map(hits.map((hit, rank) => [hit.id, { hit, rank }]));
  const since = filters.changed ? now - DAYS[filters.changed] * DAY : null;
  const rows = entries
    .filter((entry) => {
      if (isHidden(entry)) return false;
      if (
        typed &&
        !found.has(entry.id) &&
        !(entry.title + ' ' + entry.path).toLowerCase().includes(typed)
      )
        return false;
      if (filters.kind === 'notes' && entry.kind !== 'note') return false;
      if (filters.kind === 'lists' && entry.kind !== 'list') return false;
      if (filters.kind === 'files' && entry.kind !== 'attachment') return false;
      if (filters.shared && tabOf(entry) !== 'shared') return false;
      if (since !== null && (entry.modified_at ?? 0) < since) return false;
      if (
        filters.tag &&
        !tagMatches(found.get(entry.id)?.hit.tags ?? [], filters.tag)
      )
        return false;
      return true;
    })
    .map((entry): Result => {
      const hit = found.get(entry.id)?.hit;
      return {
        entry,
        snippet: hit?.snippet ?? '',
        tags: hit?.tags ?? [],
        items: hit?.items,
      };
    });
  const rank = (row: Result) => found.get(row.entry.id)?.rank ?? Infinity;
  const recent = (a: Result, b: Result) =>
    (b.entry.modified_at ?? 0) - (a.entry.modified_at ?? 0);
  rows.sort(
    typed && filters.sort !== 'recent'
      ? (a, b) => rank(a) - rank(b) || recent(a, b)
      : recent,
  );
  return rows.slice(0, RESULTS_CAP);
}

/** Tags to pick from: every tag the search found, most used first. */
export function tagChoices(hits: SearchHit[]): string[] {
  const counts = new Map<string, number>();
  for (const hit of hits)
    for (const tag of hit.tags ?? [])
      counts.set(tag, (counts.get(tag) ?? 0) + 1);
  return [...counts]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .map(([tag]) => tag);
}

/** A snippet's text, split where the daemon marked matches (U+0002 starts
 * one, U+0003 ends it), so the view shows the note's text as text. */
export function snippetParts(
  snippet: string,
): { text: string; mark: boolean }[] {
  const parts: { text: string; mark: boolean }[] = [];
  for (const [i, piece] of plainSnippet(snippet).split('\u0002').entries()) {
    const [inside, after] =
      i === 0 ? [null, piece] : splitOnce(piece, '\u0003');
    if (inside) parts.push({ text: inside, mark: true });
    if (after) parts.push({ text: after, mark: false });
  }
  return parts;
}
function splitOnce(text: string, at: string): [string, string] {
  const i = text.indexOf(at);
  return i < 0 ? [text, ''] : [text.slice(0, i), text.slice(i + at.length)];
}

/** When something last changed, short, as the web app says it. */
export function changedLabel(ms: number | undefined, now: number): string {
  if (!ms) return '';
  const day = new Date(ms);
  const today = new Date(now);
  const midnight = (d: Date) =>
    new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((midnight(today) - midnight(day)) / DAY);
  if (days === 0) return 'Today';
  if (days === 1) return 'Yesterday';
  return day.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    ...(day.getFullYear() === today.getFullYear() ? {} : { year: 'numeric' }),
  });
}

/** The same in the middle of a sentence: "Edited today". */
export function changedMid(ms: number | undefined, now: number): string {
  return changedLabel(ms, now).replace(/^(Today|Yesterday)$/, (day) =>
    day.toLowerCase(),
  );
}

/** A result's second line: whose and what it is, a list's items, when it
 * changed, and up to three tags. */
export function metaLine(row: Result, now: number): string {
  const { entry } = row;
  const what =
    entry.kind === 'list'
      ? 'list'
      : entry.kind === 'attachment'
        ? 'file'
        : 'note';
  const parts = [
    entry.role !== 'owner'
      ? `${entry.path.split('/')[1]}'s ${what}`
      : what[0].toUpperCase() + what.slice(1),
  ];
  if (row.items) parts.push(itemsLabel(row.items));
  const when = changedLabel(entry.modified_at, now);
  if (when) parts.push(when);
  for (const tag of row.tags.slice(0, 3)) parts.push('#' + tag);
  return parts.join(' · ');
}

// Markdown syntax that reads as noise in a one-line snippet, as the server's
// apps/files/search.py takes it out. The marks (U+0002/U+0003) pass through.
const PLAIN: [RegExp, string][] = [
  [/!\[\[[^\]\n]*\]\]|!\[[^\]\n]*\]\([^)\n]*\)/g, ''], // embeds, images
  [/\[\[[^\]|\n]*\|([^\]\n]+)\]\]/g, '$1'], // [[target|alias]]
  [/\[\[(?:[^\]#|\n]*\/)?([^\]#|\n/]*)(?:#[^\]\n]*)?\]\]/g, '$1'], // [[Folder/target#h]]
  [/\[([^\]\n]+)\]\([^)\n]*\)/g, '$1'], // [text](url)
  [/(^|\n)[ \t]*---[ \t]*(?=\n|$)/g, '$1'], // frontmatter fences
  [
    /(^|\n)[ \t]*(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+(?:\[.\][ \t]+)?|\d+[.)][ \t]+)/g,
    '$1',
  ],
  [/[ \t]\^[a-z0-9]+(?=\n|$)/g, ''], // list item ids
  [/\*\*|__|~~|`+|==|%%/g, ''],
  [/!?\[\[[^\]\n]*$|^[^\[\n]*\]\]/g, ''], // a link cut off at either end
];
/** A snippet without its Markdown, on one line. */
export function plainSnippet(snippet: string): string {
  let text = snippet;
  for (const [pattern, to] of PLAIN) text = text.replace(pattern, to);
  return text.split(/\s+/).join(' ').trim();
}

/** "3 items", or "2 of 3 left" once some are checked. */
export function itemsLabel([left, all]: [number, number]): string {
  if (left === all) return `${all} ${all === 1 ? 'item' : 'items'}`;
  return `${left} of ${all} left`;
}

/** The icon for a file: an image, a list, a note, or any other file. */
export function kindIcon(entry: { kind: string; path: string }): string {
  if (entry.kind === 'list') return 'list';
  if (entry.kind !== 'attachment') return 'note';
  return /\.(png|jpe?g|gif|webp|avif|bmp|svg|heic)$/i.test(entry.path)
    ? 'image'
    : 'file';
}
