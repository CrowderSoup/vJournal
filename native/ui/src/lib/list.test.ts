import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { EditorState } from '@codemirror/state';
import {
  addListItem,
  listRows,
  toggleListLine,
  wikiCandidates,
  ftsQuery,
  newListText,
} from './list';
interface Fixture {
  source: string;
  valid: boolean;
  items?: { id: string; checked: boolean; section: string | null }[];
}
const fixtures = JSON.parse(
  readFileSync(
    new URL(
      '../../../crates/vj-model/tests/server-list-fixtures.json',
      import.meta.url,
    ),
    'utf8',
  ),
) as Fixture[];
describe('verified Python list fixtures', () => {
  for (const [index, fixture] of fixtures.entries())
    if (fixture.valid)
      it(`shows server IDs/sections and changes one checkbox byte: fixture ${index}`, () => {
        const rows = listRows(fixture.source);
        expect(
          rows.map(({ id, checked, section }) => ({
            id,
            checked,
            section: section || null,
          })),
        ).toEqual(
          fixture.items?.map(({ id, checked, section }) => ({
            id,
            checked,
            section,
          })),
        );
        for (const row of rows) {
          const changed = toggleListLine(
            fixture.source,
            row.line,
            !row.checked,
          );
          expect(changed.length).toBe(fixture.source.length);
          expect(
            [...changed].filter(
              (char, index) => char !== [...fixture.source][index],
            ),
          ).toHaveLength(1);
          expect(
            listRows(changed).find((item) => item.id === row.id)?.checked,
          ).toBe(!row.checked);
          if (!row.checked)
            expect(toggleListLine(changed, row.line, false)).toBe(
              fixture.source,
            );
        }
      });
});
it('refuses to toggle prose or a disappeared line', () => {
  expect(() => toggleListLine('prose', 0, true)).toThrow();
  expect(() => toggleListLine('', 4, true)).toThrow();
});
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

describe('adding a list item', () => {
  const list =
    '---\ntitle: Shop\n---\n- [ ] Milk ^aaaaaa\n\n## Hardware\n- [x] Nails ^bbbbbb\n';
  it('goes after the last item of its section', () => {
    expect(addListItem(list, 'Hardware', 'Glue')).toBe(
      '---\ntitle: Shop\n---\n- [ ] Milk ^aaaaaa\n\n## Hardware\n- [x] Nails ^bbbbbb\n- [ ] Glue\n',
    );
    expect(addListItem(list, '', ' Bread\n ')).toBe(
      '---\ntitle: Shop\n---\n- [ ] Milk ^aaaaaa\n- [ ] Bread\n\n## Hardware\n- [x] Nails ^bbbbbb\n',
    );
  });
  it('starts a missing section, keeps CRLF, and ignores blank text', () => {
    expect(addListItem('- [ ] Milk\n', 'Garden', 'Seeds')).toBe(
      '- [ ] Milk\n\n## Garden\n- [ ] Seeds\n',
    );
    expect(addListItem('---\ntitle: A\n---\n', '', 'One')).toBe(
      '---\ntitle: A\n---\n- [ ] One\n',
    );
    expect(addListItem('- [ ] Milk\r\n', '', 'Eggs')).toBe(
      '- [ ] Milk\r\n- [ ] Eggs\r\n',
    );
    expect(addListItem(list, '', '  ')).toBe(list);
  });
  it('round-trips through listRows', () => {
    const rows = listRows(addListItem(list, 'Hardware', 'Glue'));
    expect(rows.at(-1)).toMatchObject({ text: 'Glue', section: 'Hardware' });
  });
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
