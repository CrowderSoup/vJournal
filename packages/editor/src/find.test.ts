import { assert, test } from 'vitest';

import { EditorState } from '@codemirror/state';

import { findKey, findQuery, matches } from './find';

const found = (doc: string, terms: Parameters<typeof findQuery>[0]) => {
  const state = EditorState.create({ doc });
  return matches(state, findQuery(terms)).map(({ from, to }) =>
    state.sliceDoc(from, to),
  );
};

test('finds text whatever its case, unless asked to match it', () => {
  assert.deepEqual(found('Plan the plan', { search: 'plan' }), [
    'Plan',
    'plan',
  ]);
  assert.deepEqual(
    found('Plan the plan', { search: 'plan', caseSensitive: true }),
    ['plan'],
  );
});

test('whole word leaves out the inside of longer ones', () => {
  const doc = 'plan plans, a plan.';
  assert.equal(found(doc, { search: 'plan' }).length, 3);
  assert.equal(found(doc, { search: 'plan', wholeWord: true }).length, 2);
});

test('plain text is taken as typed, a regular expression as one', () => {
  assert.deepEqual(found('a.c abc \\n', { search: 'a.c' }), ['a.c']);
  assert.deepEqual(found('a.c abc \\n', { search: '\\n' }), ['\\n']);
  assert.deepEqual(found('a.c abc', { search: 'a.c', regexp: true }), [
    'a.c',
    'abc',
  ]);
  // Half typed, it finds nothing rather than failing.
  assert.deepEqual(found('a(b', { search: '(', regexp: true }), []);
});

test("a note's properties are never found, so never replaced", () => {
  const doc = '---\ntags: [journal]\n---\n\nMy journal.\n';
  const state = EditorState.create({ doc });
  const at = matches(state, findQuery({ search: 'journal' }));
  assert.deepEqual(
    at.map(({ from }) => from),
    [doc.lastIndexOf('journal')],
  );
});

const press = (key: string, held = '') => ({
  key,
  code: `Key${key.toUpperCase()}`,
  ctrlKey: held.includes('ctrl'),
  metaKey: held.includes('cmd'),
  altKey: held.includes('alt'),
  shiftKey: held.includes('shift'),
});

test("the keys are VS Code's, on a Mac and off it", () => {
  assert.equal(findKey(press('f', 'ctrl'), false), 'find');
  assert.equal(findKey(press('h', 'ctrl'), false), 'replace');
  assert.equal(findKey(press('g', 'ctrl shift'), false), 'previous');
  assert.equal(findKey(press('F3'), false), 'next');
  assert.equal(findKey(press('Escape'), false), 'close');
  assert.equal(findKey(press('f', 'cmd'), true), 'find');
  assert.equal(
    findKey({ ...press('f', 'cmd alt'), key: 'ƒ' }, true),
    'replace',
  );
  // ⌘H hides the app, and Ctrl F moves the cursor, on a Mac.
  assert.equal(findKey(press('h', 'cmd'), true), null);
  assert.equal(findKey(press('f', 'ctrl'), true), null);
  assert.equal(findKey(press('f'), false), null);
});
