import { describe, expect, it } from 'vitest';
import serverInboxFixtures from './server-inbox-fixtures.json';
import {
  cleanSection,
  collectionTagsOn,
  filingTag,
  inboxExcluded,
  unfiledEntries,
} from './collections';
import { createMock } from './mock';
import type { Collection, Entry, Note, SearchHit } from './types';

const vfit: Collection = {
  id: 'c1',
  tag: 'vfitness',
  tag_key: 'vfitness',
  name: 'vFitness',
  colour: 'teal',
  description: '',
  overview_note_id: null,
  hide_prefix: '',
  is_archived: true,
  owner: 'aaron',
  role: 'owner',
  shares: [],
  updated_at: 1,
};
const theirs: Collection = {
  ...vfit,
  id: 'c2',
  tag: 'cpu',
  tag_key: 'cpu',
  owner: 'avery',
  role: 'read',
  is_archived: false,
};

const entry = (
  id: string,
  path: string,
  kind: Entry['kind'] = 'note',
  extra: Partial<Entry> = {},
): Entry => ({
  id,
  path,
  kind,
  role: 'owner',
  revision: 1,
  state: 'clean',
  local: true,
  modified_at: Number(id.replace(/\D/g, '')),
  ...extra,
});

describe('the Inbox', () => {
  it('leaves out what the server leaves out', () => {
    expect(serverInboxFixtures.length).toBeGreaterThan(10);
    for (const c of serverInboxFixtures) {
      expect(
        inboxExcluded(c.kind, c.name, c.tags, c.item_note),
        `${c.kind} ${c.name} ${c.tags.join(',')}`,
      ).toBe(c.excluded);
    }
  });

  it('is own notes and lists outside collections, newest first', () => {
    const entries = [
      entry('n1', 'Notes/Garden plan.md'),
      entry('n2', 'Notes/vFitness - spec.md'),
      entry('n3', 'Notes/2026-12-01.md'),
      entry('n4', 'Notes/Tent.md'),
      entry('l5', 'Lists/Groceries.list', 'list'),
      entry('a6', 'Notes/photo.png', 'attachment'),
      entry('n7', 'Shared/aaron/Trips/Plan.md'),
      entry('n8', 'Shared/avery/Theirs.md', 'note', { role: 'edit' }),
      entry('n9', 'Notes/CPU thing.md'),
      entry('n10', 'Notes/Evicted.md', 'note', {
        local: false,
        state: 'metadata_only',
      }),
    ];
    const hits = new Map<string, SearchHit>([
      ['n1', { id: 'n1', title: 'Garden plan', tags: ['garden'] }],
      ['n2', { id: 'n2', title: 'spec', tags: ['vfitness/spec'] }],
      ['n4', { id: 'n4', title: 'Tent', item_note: true }],
      ['n9', { id: 'n9', title: 'CPU', tags: ['cpu'] }],
    ]);
    // Archived collections still hold their notes; someone else's
    // collection doesn't file my notes.
    expect(
      unfiledEntries([vfit, theirs], entries, hits).map((e) => e.id),
    ).toEqual(['n9', 'l5', 'n1']);
  });
});

describe('filing', () => {
  it('adds the tag unless it is already in the collection', () => {
    expect(filingTag(vfit, [])).toBe('vfitness');
    expect(filingTag(vfit, ['vfitness/spec'])).toBeNull();
    expect(filingTag(vfit, ['vfitness'], 'spec')).toBe('vfitness/spec');
    expect(filingTag(vfit, ['VFitness/Spec'], 'spec')).toBeNull();
    expect(
      collectionTagsOn(vfit, ['vfitness', 'vfitness/spec', 'cpu']),
    ).toEqual(['vfitness', 'vfitness/spec']);
    expect(cleanSection(' #spec ')).toBe('spec');
    expect(cleanSection('a/b')).toBeNull();
    expect(cleanSection('two words')).toBeNull();
    expect(cleanSection('')).toBe('');
  });

  it("the demo's retag_note files a note in and out", async () => {
    const mock = createMock();
    const path = 'Notes/Field notes.md';
    const before = await mock.request<Note>({
      method: 'read_note',
      params: { path },
    });
    const filed = await mock.request<Note>({
      method: 'retag_note',
      params: { path, add: ['vfitness/spec'] },
    });
    expect(filed.content).toContain('  - vfitness/spec');
    const out = await mock.request<Note>({
      method: 'retag_note',
      params: { path, remove: ['vfitness/spec'] },
    });
    expect(out.content).not.toContain('vfitness');
    expect(out.content.trim().length).toBeGreaterThan(0);
    expect(before.content).not.toContain('vfitness');
  });
});
