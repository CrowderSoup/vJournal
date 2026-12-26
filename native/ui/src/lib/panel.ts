// What a note's side panel shows besides its backlinks: its properties
// (frontmatter) and the notes it links to. The web works these out on the
// server (views.note_detail); these follow the same rules.

import { frontmatterEnd } from '@vjournal/editor';
import { LinkResolver } from './links';
import { plainSnippet } from './search';

// Shown elsewhere: the title is the heading, tags are chips.
const HIDDEN = new Set(['title', 'tags', 'tag', 'aliases']);

/** The frontmatter's "key: value" pairs, a list as "a, b". Simple YAML
 * only, as people write it by hand; anything else shows as written. */
export function properties(text: string): [string, string][] {
  const end = frontmatterEnd(text);
  if (end < 0) return [];
  const lines = text.slice(0, end).split(/\r?\n/).slice(1, -1);
  const out: [string, string][] = [];
  for (const line of lines) {
    const item = /^\s+-\s+(.*)$/.exec(line);
    if (item && out.length) {
      const last = out[out.length - 1];
      last[1] = last[1] ? `${last[1]}, ${item[1].trim()}` : item[1].trim();
      continue;
    }
    const m = /^([A-Za-z0-9_][\w -]*):\s*(.*)$/.exec(line);
    if (!m) continue;
    const value = m[2]
      .trim()
      .replace(/^\[(.*)\]$/, '$1')
      .replace(/^["'](.*)["']$/, '$1');
    out.push([m[1].trim(), value]);
  }
  return out.filter(([key]) => !HIDDEN.has(key.toLowerCase()));
}

/** The notes a note links to, resolved as links are, in the order first
 * linked, without itself or embeds of files. */
export function linksOut(
  text: string,
  source: string,
  paths: string[],
): string[] {
  const resolver = new LinkResolver(paths);
  const out: string[] = [];
  for (const m of text.matchAll(/(!?)\[\[([^\]\n]+)\]\]/g)) {
    const target = m[2]
      .replace(/\\\|/g, '|')
      .split('|')[0]
      .split('#')[0]
      .trim();
    if (!target) continue;
    const path = resolver.resolve(target, source);
    if (path && path !== source && path.endsWith('.md') && !out.includes(path))
      out.push(path);
  }
  return out;
}

// A link's line, no longer than this around it (reading.CONTEXT_CHARS).
const CONTEXT_CHARS = 200;

/** The first two lines of `text` (the note at `source`) that link to
 * `target`, as "Linked from" shows them on the web (reading._context). */
export function linkContexts(
  text: string,
  source: string,
  target: string,
  resolver: LinkResolver,
): string[] {
  const out: string[] = [];
  for (const m of text.matchAll(/\[\[([^\]\n]+)\]\]/g)) {
    const name = m[1].replace(/\\\|/g, '|').split('|')[0].split('#')[0].trim();
    if (!name || resolver.resolve(name, source) !== target) continue;
    const start = text.lastIndexOf('\n', m.index) + 1;
    const end = text.indexOf('\n', m.index);
    let line = text.slice(start, end < 0 ? text.length : end);
    if (line.trim().length > CONTEXT_CHARS) {
      const from = Math.max(0, m.index - start - CONTEXT_CHARS / 2);
      const to = from + CONTEXT_CHARS;
      line =
        (from ? '…' : '') +
        line.slice(from, to).trim() +
        (to < line.length ? '…' : '');
    }
    out.push(plainSnippet(line));
    if (out.length === 2) break;
  }
  return out;
}
