import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { LinkResolver } from './links';

interface Vault {
  paths: string[];
  links: [string, string, string | null][];
}
const vaults = JSON.parse(
  readFileSync(new URL('./server-link-fixtures.json', import.meta.url), 'utf8'),
) as Vault[];

describe('links resolve where the server sends them', () => {
  for (const [index, vault] of vaults.entries()) {
    const resolver = new LinkResolver(vault.paths);
    for (const [target, source, expected] of vault.links)
      it(`vault ${index}: [[${target}]] from ${source}`, () => {
        expect(resolver.resolve(target, source)).toBe(expected);
      });
  }
});
