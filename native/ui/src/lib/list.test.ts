import { describe, it, expect } from 'vitest';
import { EditorState } from '@codemirror/state';
import { wikiCandidates, ftsQuery, newListText } from './list';
it('preserves CRLF in CodeMirror source and edited bytes', () => {
  const original = '---\r\ntitle: É\r\n---\r\n# Hello\r\n';
  const state = EditorState.create({
    doc: original,
    extensions: [EditorState.lineSeparator.of('\r\n')],
  });
  expect(state.sliceDoc()).toBe(original);
  const changed = state.update({
    changes: { from: state.doc.line(4).to, insert: ' world' },
  }).state;
  expect(changed.sliceDoc()).toBe(original.replace('# Hello', '# Hello world'));
});
it('completes note paths without changing their Unicode spelling', () => {
  expect(
    wikiCandidates(
      [
        { path: 'Notes/Été.md', kind: 'note' },
        { path: 'Lists/Été.list', kind: 'list' },
      ],
      'ÉT',
    ),
  ).toEqual(['Notes/Été']);
});
it('quotes user search text as FTS prefix terms, not FTS operators', () => {
  expect(ftsQuery('hello OR x"y')).toBe('"hello"* AND "OR"* AND "x""y"*');
  expect(ftsQuery('   ')).toBe('');
});

describe('a new list', () => {
  // What apps.files.listfmt.serialize(new_list(title)) writes.
  it.each([
    ['Groceries', '---\ntype: list\ntitle: Groceries\n---\n'],
    ['Trip: Maine', '---\ntype: list\ntitle: "Trip: Maine"\n---\n'],
    ['#home', '---\ntype: list\ntitle: "#home"\n---\n'],
    ['- dash', '---\ntype: list\ntitle: "- dash"\n---\n'],
    ['Say "hi"', '---\ntype: list\ntitle: "Say \\"hi\\""\n---\n'],
  ])('%s is written as the server writes it', (title, text) => {
    expect(newListText(title)).toBe(text);
  });
});
