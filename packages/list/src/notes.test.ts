import { expect, it } from 'vitest';

import { itemNoteName, itemNoteText, noteSnippet } from './notes';

it('names an item note as the server does', () => {
  expect(itemNoteName('Tent / poles [x]')).toBe('Tent poles x');
  expect(itemNoteName(' ...  ')).toBe('Note');
  expect(itemNoteName('a'.repeat(70) + ' ' + 'b'.repeat(20))).toBe(
    'a'.repeat(70),
  );
  expect(itemNoteName('c'.repeat(90))).toBe('c'.repeat(80));
});

it('writes the list it belongs to in its frontmatter', () => {
  expect(itemNoteText('Camping trip')).toBe(
    '---\nlist: "[[Camping trip]]"\n---\n',
  );
});

it('shows the first words, past frontmatter and a title', () => {
  expect(noteSnippet('---\nlist: "[[X]]"\n---\n')).toBe('');
  expect(noteSnippet('---\na: 1\n---\n# Title\nFirst  line\n\nsecond')).toBe(
    'First line second',
  );
  const long = noteSnippet('word '.repeat(60));
  expect([...long]).toHaveLength(140);
  expect(long.endsWith('…')).toBe(true);
});
