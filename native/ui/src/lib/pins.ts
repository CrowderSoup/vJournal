// The home screen's pins, kept by the server (apps/files/pins.py) and
// synced by the daemon (get_home_pins / set_home_pins): "today", meaning
// whatever today's daily note is, or a note or list's id, in order. Only
// what's pinned is shown.
import type { Entry } from './types';

export const TODAY = 'today';

export type Tile =
  | { key: string; kind: 'today'; title: string; entry?: Entry }
  | { key: string; kind: 'note' | 'list'; title: string; entry: Entry };

/** Where today's daily note is, as the server names it: Notes/2026-11-11.md. */
export function todayPath(now: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `Notes/${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}.md`;
}

export function entryTitle(entry: Entry): string {
  return (
    entry.title ||
    entry.path
      .split('/')
      .at(-1)!
      .replace(/\.(md|list)$/, '')
  );
}

/** The tiles to show, in order. Today's note is shown even before it
 * exists (opening it makes it); a pinned file not in the vault is not. */
export function tiles(pins: string[], entries: Entry[], now: Date): Tile[] {
  const byId = new Map(entries.map((entry) => [entry.id, entry]));
  const today = todayPath(now);
  const out: Tile[] = [];
  for (const key of pins) {
    if (key === TODAY) {
      out.push({
        key,
        kind: 'today',
        title: "Today's note",
        entry: entries.find((entry) => entry.path === today),
      });
      continue;
    }
    const entry = byId.get(key);
    if (entry && (entry.kind === 'note' || entry.kind === 'list'))
      out.push({ key, kind: entry.kind, title: entryTitle(entry), entry });
  }
  return out;
}

/** Pin it at the end, or unpin it. */
export function toggle(pins: string[], key: string): string[] {
  return pins.includes(key)
    ? pins.filter((pin) => pin !== key)
    : [...pins, key];
}

/** Move a pin one place earlier (-1) or later (1). */
export function move(pins: string[], key: string, by: -1 | 1): string[] {
  const at = pins.indexOf(key);
  const to = at + by;
  if (at < 0 || to < 0 || to >= pins.length) return pins;
  const next = [...pins];
  [next[at], next[to]] = [next[to], next[at]];
  return next;
}
