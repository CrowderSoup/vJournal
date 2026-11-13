import { describe, it, expect } from 'vitest';
import { linksOut, properties } from './panel';

describe('properties', () => {
  it('reads the frontmatter people write, leaving out what shows elsewhere', () => {
    const text =
      '---\ntitle: Plan\nstatus: draft\ntags: [a]\nwho:\n  - Ann\n  - Bo\nmood: "ok"\nlist: [x, y]\n---\n# Plan\n';
    expect(properties(text)).toEqual([
      ['status', 'draft'],
      ['who', 'Ann, Bo'],
      ['mood', 'ok'],
      ['list', 'x, y'],
    ]);
    expect(properties('# No frontmatter')).toEqual([]);
  });
});

describe('linksOut', () => {
  it('lists the notes it links to, once each, resolved', () => {
    const paths = [
      'Notes/Plan.md',
      'Notes/Run.md',
      'Notes/pic.png',
      'Notes/Self.md',
    ];
    const text =
      'See [[Plan]], [[run#Week|the run]], [[Plan]] again, ![[pic.png]], [[Self]] and [[Nowhere]].';
    expect(linksOut(text, 'Notes/Self.md', paths)).toEqual([
      'Notes/Plan.md',
      'Notes/Run.md',
    ]);
  });
});
