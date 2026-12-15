import { describe, expect, it } from 'vitest';
import serverPrefixFixtures from './server-prefix-fixtures.json';
import { detectPrefix } from './collections';

describe('the hidden prefix a new collection suggests', () => {
  it('is the server’s', () => {
    expect(serverPrefixFixtures.length).toBeGreaterThan(5);
    for (const c of serverPrefixFixtures) {
      expect(detectPrefix(c.titles, c.name), c.titles.join(' | ')).toBe(
        c.prefix,
      );
    }
  });
});
