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

export function entryTitle(entry: Entry): string {
  return (
    entry.title ||
    entry.path
      .split('/')
      .at(-1)!
      .replace(/\.(md|list)$/, '')
  );
}

/** Extract casefolded tags from a Markdown note's frontmatter and body. */
export function extractNoteTags(markdown: string): Set<string> {
  const out = new Set<string>();
  const text = markdown.replace(/\r\n/g, '\n');
  let body = text;
  if (text.startsWith('---\n')) {
    const end = text.indexOf('\n---', 4);
    if (end !== -1) {
      const fm = text.slice(4, end);
      body = text.slice(end + 4);
      const lines = fm.split('\n');
      let inTags = false;
      for (const line of lines) {
        const m = line.match(/^(?:tags|tag)\s*:\s*(.*)$/i);
        if (m) {
          const rest = m[1].trim();
          if (rest.startsWith('[') && rest.endsWith(']')) {
            for (const part of rest.slice(1, -1).split(',')) {
              const cleaned = tagKey(part.replace(/^['"]|['"]$/g, ''));
              if (cleaned) out.add(cleaned);
            }
            inTags = false;
          } else if (rest) {
            for (const part of rest.split(/[,\s]+/)) {
              const cleaned = tagKey(part.replace(/^['"]|['"]$/g, ''));
              if (cleaned) out.add(cleaned);
            }
            inTags = false;
          } else {
            inTags = true;
          }
          continue;
        }
        if (inTags) {
          const item = line.match(/^\s*-\s*(.+)$/);
          if (item) {
            const cleaned = tagKey(item[1].trim().replace(/^['"]|['"]$/g, ''));
            if (cleaned) out.add(cleaned);
          } else if (line.trim() && !/^\s/.test(line)) {
            inTags = false;
          }
        }
      }
    }
  }
  // Strip fenced code blocks and inline code before scanning #tags.
  const stripped = body
    .replace(/```[\s\S]*?```/g, '')
    .replace(/`[^`\n]+`/g, '');
  for (const m of stripped.matchAll(
    /(?:^|[\s([{-])#([A-Za-z_][\w/-]*|[\w/-]*[A-Za-z_][\w/-]*)/g,
  )) {
    const cleaned = tagKey(m[1]);
    if (cleaned) out.add(cleaned);
  }
  return out;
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
