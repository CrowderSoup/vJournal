import { describe, expect, it } from 'vitest';
import serverNoteFixtures from '../../../crates/vj-model/tests/server-note-fixtures.json';
import {
  buildCollectionView,
  collectionsForFile,
  extractNoteTagNames,
  extractNoteTags,
  newlySharedCollections,
  overlapNotes,
  stripPrefix,
} from './collections';
import type { Collection, Entry, SearchHit } from './types';

const vfit: Collection = {
  id: 'c1',
  tag: 'vfitness',
  tag_key: 'vfitness',
  name: 'vFitness',
  colour: 'teal',
  description: 'Specs and runs',
  overview_note_id: 'n0',
  hide_prefix: 'vFitness - ',
  is_archived: false,
  owner: 'aaron',
  role: 'owner',
  shares: [],
  updated_at: 1,
};

const cpu: Collection = {
  id: 'c2',
  tag: 'cpu',
  tag_key: 'cpu',
  name: 'CPU',
  colour: 'copper',
  description: 'Family',
  overview_note_id: null,
  hide_prefix: '',
  is_archived: false,
  owner: 'aaron',
  role: 'owner',
  shares: [{ username: 'avery', display_name: 'Avery', role: 'edit' }],
  updated_at: 1,
};

const entries: Entry[] = [
  {
    id: 'n0',
    path: 'Notes/vFitness overview.md',
    kind: 'note',
    role: 'owner',
    revision: 1,
    state: 'clean',
    local: true,
    title: 'vFitness overview',
    modified_at: 10,
  },
  {
    id: 'n1',
    path: 'Notes/vFitness - spec-ops.md',
    kind: 'note',
    role: 'owner',
    revision: 1,
    state: 'clean',
    local: true,
    title: 'vFitness - spec-ops',
    modified_at: 20,
  },
  {
    id: 'n2',
    path: 'Notes/vFitness - code-layout.md',
    kind: 'note',
    role: 'owner',
    revision: 1,
    state: 'clean',
    local: true,
    title: 'vFitness - code-layout',
    modified_at: 15,
  },
  {
    id: 'f1',
    path: 'Notes/route.png',
    kind: 'attachment',
    role: 'owner',
    revision: 1,
    state: 'clean',
    local: true,
    title: 'route.png',
    modified_at: 5,
  },
  {
    id: 'l1',
    path: 'Lists/Launch.list',
    kind: 'list',
    role: 'owner',
    revision: 1,
    state: 'clean',
    local: true,
    title: 'Launch',
    modified_at: 5,
  },
];

const hits = new Map<string, SearchHit>([
  ['n0', { id: 'n0', title: 'vFitness overview', tags: ['vfitness'] }],
  [
    'n1',
    { id: 'n1', title: 'vFitness - spec-ops', tags: ['vfitness/spec', 'cpu'] },
  ],
  [
    'n2',
    { id: 'n2', title: 'vFitness - code-layout', tags: ['vfitness/code'] },
  ],
  ['f1', { id: 'f1', title: 'route.png', tags: ['vfitness'] }],
  ['l1', { id: 'l1', title: 'Launch', tags: ['vfitness'], items: [2, 5] }],
]);

describe('collections helpers', () => {
  it('strips hide_prefix without losing the title', () => {
    expect(stripPrefix('vFitness - spec-ops', 'vFitness - ')).toBe('spec-ops');
    expect(stripPrefix('vfitness - Spec', 'vFitness - ')).toBe('Spec');
    expect(stripPrefix('vFitness - ', 'vFitness - ')).toBe('vFitness - ');
  });

  it('extracts tags from frontmatter and body while ignoring code blocks', () => {
    const md =
      '---\ntags:\n  - vfitness/spec\n  - CPU\n---\nHello #ops\n```\n#ignored\n```\n`#also-ignored`\n';
    expect([...extractNoteTags(md)].sort()).toEqual([
      'cpu',
      'ops',
      'vfitness/spec',
    ]);
  });

  it('matches all server notefmt tag fixtures', () => {
    expect(serverNoteFixtures.length).toBeGreaterThan(0);
    for (const fixture of serverNoteFixtures) {
      expect(extractNoteTagNames(fixture.text).sort(), fixture.name).toEqual(
        fixture.tags,
      );
    }
  });

  it('builds sections, overview, files, lists, and Venn overlaps', () => {
    const view = buildCollectionView(vfit, [vfit, cpu], entries, hits);
    expect(view.overviewEntry?.id).toBe('n0');
    expect(view.sections.map((s) => [s.key, s.items[0].displayTitle])).toEqual([
      ['code', 'code-layout'],
      ['spec', 'spec-ops'],
    ]);
    expect(view.files.map((f) => f.name)).toEqual(['route.png']);
    expect(view.lists.map((l) => [l.title, l.done, l.total])).toEqual([
      ['Launch', 3, 5],
    ]);
    expect(view.overlaps).toHaveLength(1);
    expect(view.overlaps[0].bothCount).toBe(1);
    expect(
      overlapNotes(view, cpu, entries, hits, 'both').map((n) => n.entry.id),
    ).toEqual(['n1']);
    expect(
      overlapNotes(view, cpu, entries, hits, 'only').map((n) => n.entry.id),
    ).toEqual(['n2', 'n0']);
  });

  it('detects newly-added shared collections and file breadcrumbs', () => {
    expect(newlySharedCollections([vfit, cpu], [], ['vfitness'])).toEqual([]);
    expect(
      newlySharedCollections(
        [vfit, cpu],
        ['vfitness'],
        ['vfitness', 'cpu/kids'],
      ).map((c) => c.id),
    ).toEqual(['c2']);
    expect(
      newlySharedCollections([vfit, cpu], ['cpu'], ['cpu', 'cpu/kids']),
    ).toEqual([]);
    const crumbs = collectionsForFile(
      [vfit, cpu],
      entries[1],
      hits.get('n1')!.tags!,
    );
    expect(crumbs.map((c) => [c.collection.name, c.section])).toEqual([
      ['vFitness', 'Spec'],
      ['CPU', ''],
    ]);
  });
});
