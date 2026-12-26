import { describe, it, expect } from 'vitest';
import { LinkResolver } from './links';
import { linkContexts, linksOut, properties } from './panel';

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

describe('linkContexts', () => {
  const resolver = new LinkResolver(['Notes/Plan.md', 'Notes/Run.md']);
  const lines = (text: string) =>
    linkContexts(text, 'Notes/Run.md', 'Notes/Plan.md', resolver);
  it('gives the first two lines that link here, as they read', () => {
    expect(
      lines(
        '# Run\n- [ ] **Read** [[plan#Week|the plan]] first\n[[Run]] only\n> See [[Plan]]\nand [[Plan]]\n',
      ),
    ).toEqual(['Read the plan first', 'See Plan']);
    expect(lines('Nothing here')).toEqual([]);
  });
  it('trims a long line around the link', () => {
    const [line] = lines(`${'a '.repeat(200)}[[Plan]]${' b'.repeat(200)}`);
    expect(line).toMatch(/^…a .* Plan b .*…$/);
    expect(line.length).toBeLessThan(203);
  });
});
