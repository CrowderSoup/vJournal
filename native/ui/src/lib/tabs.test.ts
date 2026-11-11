import { describe, expect, it } from 'vitest';
import { tabOf, tabTree } from './tabs';
import type { Entry } from './types';

const entry = (
  path: string,
  kind: Entry['kind'],
  role: Entry['role'] = 'owner',
): Entry => ({
  id: path,
  path,
  kind,
  role,
  revision: 1,
  state: 'synced',
  local: true,
});

const entries = [
  entry('Projects/Deep/Plan.md', 'note'),
  entry('Archive/Apple.md', 'note'),
  entry('photo.png', 'attachment'),
  entry('Household/Groceries.list', 'list'),
  entry('Shared/alex/Trips/Packing.list', 'list', 'edit'),
  entry('Shared/alex/Ideas.md', 'note', 'read'),
  entry('Shared/sam/Recipes.md', 'note', 'edit'),
];

describe('tabs', () => {
  it('puts a file on a tab by its kind and whose it is', () => {
    expect(entries.map(tabOf)).toEqual([
      'notes',
      'notes',
      'notes',
      'lists',
      'shared',
      'shared',
      'shared',
    ]);
  });

  it('shows notes and lists flat, by name, without folders', () => {
    const notes = tabTree(entries, 'notes');
    expect(notes.children).toEqual([]);
    expect(notes.files.map((e) => e.path)).toEqual([
      'Archive/Apple.md',
      'photo.png',
      'Projects/Deep/Plan.md',
    ]);
    expect(tabTree(entries, 'lists').files.map((e) => e.path)).toEqual([
      'Household/Groceries.list',
    ]);
  });

  it('groups what is shared with you by person, keeping their folders', () => {
    const shared = tabTree(entries, 'shared');
    expect(shared.children.map((n) => n.label)).toEqual(['alex', 'sam']);
    const alex = shared.children[0];
    expect(alex.children.map((n) => n.path)).toEqual(['Shared/alex/Trips']);
    expect(alex.files.map((e) => e.path)).toEqual(['Shared/alex/Ideas.md']);
  });

  it('filters by name or path', () => {
    expect(tabTree(entries, 'notes', 'deep').files.map((e) => e.id)).toEqual([
      'Projects/Deep/Plan.md',
    ]);
    expect(tabTree(entries, 'shared', 'nothing').children).toEqual([]);
  });
});
