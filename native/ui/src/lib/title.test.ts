import { describe, it, expect } from 'vitest';
import { opensWithTitle } from './title';

describe('opensWithTitle', () => {
  it('sees the title as the first heading, after any frontmatter', () => {
    expect(opensWithTitle('# Trip notes\n\nText', 'Trip notes')).toBe(true);
    expect(opensWithTitle('\n# trip NOTES ##\n', 'Trip notes')).toBe(true);
    expect(opensWithTitle('---\ntags: [a]\n---\n# Plan\n', 'Plan')).toBe(true);
    expect(opensWithTitle('---\r\na: 1\r\n---\r\n# Plan\r\n', 'Plan')).toBe(
      true,
    );
  });
  it('is false for anything else', () => {
    expect(opensWithTitle('Text\n# Plan', 'Plan')).toBe(false);
    expect(opensWithTitle('## Plan', 'Plan')).toBe(false);
    expect(opensWithTitle('# Plans', 'Plan')).toBe(false);
    expect(opensWithTitle('', 'Plan')).toBe(false);
  });
});
