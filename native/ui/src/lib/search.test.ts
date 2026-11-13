import { describe, expect, it } from 'vitest';
import {
  changedLabel,
  itemsLabel,
  metaLine,
  NO_FILTERS,
  results,
  snippetParts,
  tagChoices,
} from './search';
import type { Entry, SearchHit } from './types';

const NOW = new Date(2026, 10, 12, 15, 0).getTime();
const DAY = 86_400_000;
const entry = (
  id: string,
  path: string,
  daysAgo: number,
  extra: Partial<Entry> = {},
): Entry => ({
  id,
  path,
  kind: path.endsWith('.list') ? 'list' : 'note',
  role: 'owner',
  revision: 1,
  state: 'clean',
  local: true,
  title: path
    .split('/')
    .at(-1)!
    .replace(/\.(md|list)$/, ''),
  modified_at: NOW - daysAgo * DAY,
  ...extra,
});
const entries = [
  entry('a', 'Notes/Kayak trip.md', 10),
  entry('b', 'Notes/Packing.md', 0),
  entry('c', 'Lists/Pack.list', 2),
  entry('d', 'Shared/alex/Plans.md', 1, { role: 'read' }),
  entry('e', 'Notes/_agent.md', 0),
  entry('f', 'Notes/pic.png', 5, { kind: 'attachment' }),
];
const hits: SearchHit[] = [
  {
    id: 'a',
    title: 'Kayak trip',
    snippet: 'a \u0002pack\u0003ed boat',
    tags: ['trip', 'outdoors/water'],
  },
  { id: 'c', title: 'Pack', snippet: '', tags: [], items: [2, 3] },
  { id: 'b', title: 'Packing', snippet: '', tags: ['trip'] },
];
const ids = (rows: { entry: Entry }[]) => rows.map((row) => row.entry.id);

describe('search results', () => {
  it('keeps the match order, then title matches, and leaves out hidden files', () => {
    const rows = results(entries, hits.slice(0, 2), 'pack', NO_FILTERS, NOW);
    // "Packing" isn't a hit but its title has the words (metadata only).
    expect(ids(rows)).toEqual(['a', 'c', 'b']);
    expect(rows[1].items).toEqual([2, 3]);
  });
  it('lists everything newest first when nothing is typed', () => {
    expect(ids(results(entries, hits, '', NO_FILTERS, NOW))).toEqual([
      'b',
      'd',
      'c',
      'f',
      'a',
    ]);
  });
  it('sorts by recent when asked', () => {
    const rows = results(
      entries,
      hits,
      'pack',
      { ...NO_FILTERS, sort: 'recent' },
      NOW,
    );
    expect(ids(rows)).toEqual(['b', 'c', 'a']);
  });
  it('filters by type, tag, date and Shared', () => {
    const run = (f: Partial<typeof NO_FILTERS>) =>
      ids(results(entries, hits, '', { ...NO_FILTERS, ...f }, NOW));
    expect(run({ kind: 'lists' })).toEqual(['c']);
    expect(run({ kind: 'notes' })).toEqual(['b', 'd', 'a']);
    expect(run({ tag: 'trip' })).toEqual(['b', 'a']);
    expect(run({ tag: 'Outdoors' })).toEqual(['a']); // a parent tag finds its nested tags
    expect(run({ kind: 'files' })).toEqual(['f']);
    expect(run({ changed: 'week' })).toEqual(['b', 'd', 'c', 'f']);
    expect(run({ shared: true })).toEqual(['d']);
  });
  it('offers the tags it found, most used first', () => {
    expect(tagChoices(hits)).toEqual(['trip', 'outdoors/water']);
  });
});

describe('showing a result', () => {
  it('splits a snippet at its marks, as text', () => {
    expect(snippetParts('a \u0002<b>\u0003 c \u0002d\u0003')).toEqual([
      { text: 'a ', mark: false },
      { text: '<b>', mark: true },
      { text: ' c ', mark: false },
      { text: 'd', mark: true },
    ]);
    expect(snippetParts('')).toEqual([]);
    expect(snippetParts('ld notes]] so. Try [[Notes/Fi')).toEqual([
      { text: 'so. Try', mark: false },
    ]);
  });
  it('takes the Markdown out of a snippet', () => {
    const raw =
      '…ekend\n---\n\n## Outside\n- [ ] Take \u0002the\u0003 long way home ^walk01\n- [x] See [[Notes/Field notes|notes]] and [[Notes/Welcome#Top]] **now**';
    expect(snippetParts(raw)).toEqual([
      { text: '…ekend Outside Take ', mark: false },
      { text: 'the', mark: true },
      { text: ' long way home See notes and Welcome now', mark: false },
    ]);
  });
  it('says what a result is', () => {
    const row = {
      entry: entry('x', 'Shared/alex/Pack.list', 1, { role: 'edit' }),
      snippet: '',
      tags: ['a', 'b', 'c', 'd'],
      items: [1, 2] as [number, number],
    };
    expect(metaLine(row, NOW)).toBe(
      "alex's list · 1 of 2 left · Yesterday · #a · #b · #c",
    );
  });
  it('says when something changed', () => {
    expect(changedLabel(NOW - 60_000, NOW)).toBe('Today');
    expect(changedLabel(NOW - DAY, NOW)).toBe('Yesterday');
    expect(changedLabel(new Date(2026, 10, 3).getTime(), NOW)).toBe('Nov 3');
    expect(changedLabel(new Date(2025, 0, 9).getTime(), NOW)).toBe(
      'Jan 9, 2025',
    );
    expect(changedLabel(undefined, NOW)).toBe('');
  });
  it('counts what is left on a list', () => {
    expect(itemsLabel([3, 3])).toBe('3 items');
    expect(itemsLabel([1, 1])).toBe('1 item');
    expect(itemsLabel([2, 3])).toBe('2 of 3 left');
  });
});
