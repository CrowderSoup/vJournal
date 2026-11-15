import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

import {
  applyOp,
  itemsFromInput,
  parse,
  serialize,
  type ListDoc,
  type Op,
} from './format';

// Both files are computed from the server's listfmt.py
// (server/scripts/list_fixtures.py).
const read = (path: string) =>
  JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));

interface ParseFixture {
  source: string;
  valid: boolean;
  title?: string;
  items?: unknown[];
  canonical?: string;
}
interface OpFixture {
  source: string;
  ops: Op[];
  applied: number;
  result?: string;
  error?: string;
}
const parsing: ParseFixture[] = read(
  '../../../native/crates/vj-model/tests/server-list-fixtures.json',
);
const editing: OpFixture[] = read('../fixtures/server-list-ops.json');

describe('reads a list as the server does', () => {
  for (const [index, fixture] of parsing.entries())
    it(`fixture ${index}`, () => {
      if (!fixture.valid) {
        expect(() => parse(fixture.source)).toThrow();
        return;
      }
      const doc = parse(fixture.source);
      expect(doc.title).toBe(fixture.title);
      expect(doc.items).toEqual(fixture.items);
      expect(serialize(doc)).toBe(fixture.canonical);
    });
});

describe('edits a list as the server does', () => {
  for (const [index, fixture] of editing.entries())
    it(`fixture ${index}: ${fixture.ops.map((op) => op.op).join(', ')}`, () => {
      let count = 0;
      const newId = () => `new${String(++count).padStart(3, '0')}`;
      const doc: ListDoc = parse(fixture.source);
      let applied = 0;
      let error = '';
      for (const op of fixture.ops) {
        try {
          applyOp(doc, op, { newId });
        } catch (cause) {
          error = (cause as Error).message;
          break;
        }
        applied++;
      }
      expect(applied).toBe(fixture.applied);
      if (fixture.error !== undefined) expect(error).toBe(fixture.error);
      else expect(serialize(doc)).toBe(fixture.result);
    });
});

describe('items without an ID yet (the native app)', () => {
  const source = '---\ntype: list\ntitle: T\n---\n- [ ] Old ^aaaaaa\n';
  it('leaves new items for the server to number', () => {
    const doc = parse(source, { missingIds: 'leave' });
    applyOp(doc, { op: 'add', text: 'New' }, { newId: () => '' });
    expect(serialize(doc)).toBe(source + '- [ ] New\n');
    const again = parse(serialize(doc), { missingIds: 'leave' });
    expect(again.items.map((item) => item.id)).toEqual(['aaaaaa', '']);
  });
  it('numbers them when asked', () => {
    const doc = parse(source + '- [ ] New\n', { newId: () => 'bbbbbb' });
    expect(doc.items[1].id).toBe('bbbbbb');
  });
});

describe('the add box', () => {
  it('is one item, or one per pasted line', () => {
    expect(itemsFromInput('Milk')).toEqual(['Milk']);
    expect(itemsFromInput('   ')).toEqual([]);
    expect(itemsFromInput('- milk\n* [ ] eggs\r\n\n1. bread\n2) jam')).toEqual([
      'milk',
      'eggs',
      'bread',
      'jam',
    ]);
  });
});
