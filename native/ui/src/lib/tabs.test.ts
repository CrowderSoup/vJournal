import { describe, expect, it } from 'vitest';
import {
  allRecent,
  isHidden,
  recentMore,
  recentTree,
  sidebarMore,
  tabOf,
  tabTree,
} from './tabs';
import type { Entry } from './types';

const entry = (
  path: string,
  kind: Entry['kind'],
  role: Entry['role'] = 'owner',
  modified_at = 0,
): Entry => ({
  id: path,
  path,
  kind,
  role,
  revision: 1,
  state: 'synced',
  local: true,
  modified_at,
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

  it('shows notes and lists flat, without folders', () => {
    const notes = tabTree(entries, 'notes');
    expect(notes.children).toEqual([]);
    // No mtimes: name order. A photo isn't a recent note.
    expect(notes.files.map((e) => e.path)).toEqual([
      'Notes/Apple.md',
      'Notes/Deep plan.md',
    ]);
    expect(tabTree(entries, 'lists').files.map((e) => e.path)).toEqual([
      'Lists/Groceries.list',
    ]);
  });

  it('caps notes and lists at the twelve most recently edited', () => {
    const notes = Array.from({ length: 14 }, (_, i) =>
      entry(`Notes/N${String(i).padStart(2, '0')}.md`, 'note', 'owner', i),
    );
    notes.push(entry('Notes/photo.png', 'attachment', 'owner', 100));
    const shown = tabTree(notes, 'notes');
    expect(shown.files.map((e) => e.path)).toEqual(
      Array.from(
        { length: 12 },
        (_, i) => `Notes/N${String(13 - i).padStart(2, '0')}.md`,
      ),
    );
    expect(sidebarMore(notes, 'notes')).toBe(true);
    expect(allRecent(notes, 'notes').map((e) => e.path)[0]).toBe(
      'Notes/N13.md',
    );
    expect(allRecent(notes, 'notes')).toHaveLength(14);
    // A filter shows the photo and the oldest note, past the cap.
    expect(tabTree(notes, 'notes', 'photo').files.map((e) => e.path)).toEqual([
      'Notes/photo.png',
    ]);
    expect(tabTree(notes, 'notes', 'n00').files.map((e) => e.path)).toEqual([
      'Notes/N00.md',
    ]);
    expect(sidebarMore(notes, 'notes', 'n00')).toBe(false);
  });

  it('puts your notes and lists together in Recent, newest first, twelve of them', () => {
    const mixed = [
      ...Array.from({ length: 7 }, (_, i) =>
        entry(`Notes/N${i}.md`, 'note', 'owner', i * 2),
      ),
      ...Array.from({ length: 7 }, (_, i) =>
        entry(`Lists/L${i}.list`, 'list', 'owner', i * 2 + 1),
      ),
      entry('Notes/photo.png', 'attachment', 'owner', 100),
      entry('Shared/alex/Trips/Packing.list', 'list', 'edit', 200),
    ];
    const shown = recentTree(mixed).files.map((e) => e.path);
    expect(shown).toHaveLength(12);
    expect(shown.slice(0, 3)).toEqual([
      'Lists/L6.list',
      'Notes/N6.md',
      'Lists/L5.list',
    ]);
    // Not an attachment, and not something shared: that's under Shared.
    expect(shown).not.toContain('Notes/photo.png');
    expect(shown).not.toContain('Shared/alex/Trips/Packing.list');
    expect(recentMore(mixed)).toBe(true);
    // A filter shows every match by name, past the cap.
    expect(recentTree(mixed, 'l0').files.map((e) => e.path)).toEqual([
      'Lists/L0.list',
    ]);
    expect(recentMore(mixed, 'l0')).toBe(false);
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

  it('leaves out notes and lists whose names start with an underscore', () => {
    const withHidden = [
      ...entries,
      entry('Notes/_agent state.md', 'note', 'owner', 99),
      entry('Lists/_queue.list', 'list', 'owner', 99),
      entry('Shared/alex/Trips/_scratch.md', 'note', 'edit'),
      entry('Notes/not_hidden.md', 'note'),
    ];
    expect(isHidden(withHidden[8])).toBe(true);
    expect(isHidden(withHidden[11])).toBe(false);
    const notes = tabTree(withHidden, 'notes').files.map((e) => e.path);
    expect(notes).not.toContain('Notes/_agent state.md');
    expect(notes).toContain('Notes/not_hidden.md');
    expect(tabTree(withHidden, 'lists').files.map((e) => e.path)).toEqual([
      'Lists/Groceries.list',
    ]);
    expect(tabTree(withHidden, 'notes', 'agent').files).toEqual([]);
    expect(allRecent(withHidden, 'lists')).toHaveLength(1);
    const alex = tabTree(withHidden, 'shared').children[0];
    expect(alex.children[0].files.map((e) => e.path)).toEqual([
      'Shared/alex/Trips/Packing.list',
    ]);
  });
});
