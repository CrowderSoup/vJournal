import { describe, expect, it } from 'vitest';
import { move, tiles, todayPath, toggle } from './pins';
import type { Entry } from './types';

const entry = (id: string, path: string, kind: Entry['kind']): Entry => ({
  id,
  path,
  kind,
  role: 'owner',
  revision: 1,
  state: 'synced',
  local: true,
});
const now = new Date(2026, 10, 11, 9);
const entries = [
  entry('a', 'Lists/Costco.list', 'list'),
  entry('b', 'Notes/Plan.md', 'note'),
  entry('c', 'Notes/photo.png', 'attachment'),
];

describe('home pins', () => {
  it('names today the way the server does', () => {
    expect(todayPath(now)).toBe('Notes/2026-11-11.md');
  });
  it('shows what is pinned, in order, and nothing else', () => {
    expect(
      tiles(['b', 'today', 'a'], entries, now).map((t) => [t.kind, t.title]),
    ).toEqual([
      ['note', 'Plan'],
      ['today', "Today's note"],
      ['list', 'Costco'],
    ]);
    expect(tiles([], entries, now)).toEqual([]);
  });
  it("shows today's note before it exists, and finds it once it does", () => {
    expect(tiles(['today'], entries, now)[0].entry).toBeUndefined();
    const daily = entry('d', 'Notes/2026-11-11.md', 'note');
    expect(tiles(['today'], [...entries, daily], now)[0].entry).toBe(daily);
  });
  it('leaves out pins it has no note or list for', () => {
    expect(tiles(['missing', 'c', 'a'], entries, now)).toHaveLength(1);
  });
  it('toggles and moves pins', () => {
    expect(toggle(['today'], 'a')).toEqual(['today', 'a']);
    expect(toggle(['today', 'a'], 'today')).toEqual(['a']);
    expect(move(['today', 'a', 'b'], 'b', -1)).toEqual(['today', 'b', 'a']);
    expect(move(['today', 'a'], 'today', -1)).toEqual(['today', 'a']);
    expect(move(['today', 'a'], 'a', 1)).toEqual(['today', 'a']);
  });
});
