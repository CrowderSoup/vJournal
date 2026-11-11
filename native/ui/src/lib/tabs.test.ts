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
  entry('Notes/Deep plan.md', 'note'),
  entry('Notes/Apple.md', 'note'),
  entry('Notes/photo.png', 'attachment'),
  entry('Lists/Groceries.list', 'list'),
  entry('Shared/me/Household/Chores.md', 'note'),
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
      'shared',
    ]);
  });

  it('shows notes and lists flat, by name, without folders', () => {
    const notes = tabTree(entries, 'notes');
    expect(notes.children).toEqual([]);
    expect(notes.files.map((e) => e.path)).toEqual([
      'Notes/Apple.md',
      'Notes/Deep plan.md',
      'Notes/photo.png',
    ]);
    expect(tabTree(entries, 'lists').files.map((e) => e.path)).toEqual([
      'Lists/Groceries.list',
    ]);
  });

  it('groups shared folders by person, yours too, keeping their folders', () => {
    const shared = tabTree(entries, 'shared');
    expect(shared.children.map((n) => n.label)).toEqual(['alex', 'me', 'sam']);
    expect(shared.children[1].children.map((n) => n.path)).toEqual([
      'Shared/me/Household',
    ]);
    const alex = shared.children[0];
    expect(alex.children.map((n) => n.path)).toEqual(['Shared/alex/Trips']);
    expect(alex.files.map((e) => e.path)).toEqual(['Shared/alex/Ideas.md']);
  });

  it('filters by name or path', () => {
    expect(tabTree(entries, 'notes', 'deep').files.map((e) => e.id)).toEqual([
      'Notes/Deep plan.md',
    ]);
    expect(tabTree(entries, 'shared', 'nothing').children).toEqual([]);
  });
});
