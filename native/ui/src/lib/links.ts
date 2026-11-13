// Which file a [[link]] opens, decided the way the server decides it
// (apps.files.notes.LinkResolver), so a link goes to the same place in the
// app, offline, as on the web. links.test.ts holds the two together with
// fixtures the Python computes (server/scripts/link_fixtures.py).

const NOTE = '.md';
const LIST = '.list';

// Case- and accent-insensitive, as the server's casefold() is for the
// names people use; a vault synced from a Mac can have decomposed names.
function fold(text: string) {
  return text.normalize('NFC').toLowerCase();
}

function basename(path: string) {
  return path.slice(path.lastIndexOf('/') + 1);
}

function dirname(path: string) {
  const at = path.lastIndexOf('/');
  return at < 0 ? '' : path.slice(0, at);
}

// posixpath.normpath for a relative path.
function normpath(path: string) {
  const out: string[] = [];
  for (const part of path.split('/')) {
    if (part === '' || part === '.') continue;
    if (part === '..' && out.length && out.at(-1) !== '..') out.pop();
    else out.push(part);
  }
  return out.join('/') || '.';
}

function best(matches: string[], wanted: string, sourceDir: string) {
  const rank = (path: string): (boolean | number | string)[] => [
    !path.endsWith(wanted), // same case as written
    dirname(path) !== sourceDir, // next to the linking note
    path.split('/').length - 1, // closest to the vault root
    path.length,
    path,
  ];
  const less = (a: string, b: string) => {
    const x = rank(a);
    const y = rank(b);
    for (let i = 0; i < x.length; i++) if (x[i] !== y[i]) return x[i] < y[i];
    return false;
  };
  return matches.reduce((a, b) => (less(b, a) ? b : a));
}

export class LinkResolver {
  private byPath = new Map<string, string[]>();
  private byName = new Map<string, string[]>();

  constructor(paths: Iterable<string>) {
    for (const path of paths) {
      const key = fold(path);
      const name = fold(basename(path));
      this.byPath.set(key, [...(this.byPath.get(key) ?? []), path]);
      this.byName.set(name, [...(this.byName.get(name) ?? []), path]);
    }
  }

  // The path a link from `source` opens, or null.
  resolve(target: string, source: string): string | null {
    let wanted = target.replaceAll('\\', '/').trim();
    const sourceDir = dirname(source);
    if (wanted.startsWith('./') || wanted.startsWith('../')) {
      wanted = normpath(sourceDir ? `${sourceDir}/${wanted}` : wanted);
      if (wanted === '..') return null;
      // Above the top: written from a folder the note has since left.
      while (wanted.startsWith('../')) wanted = wanted.slice(3);
    }
    wanted = wanted.replace(/^\/+|\/+$/g, '');
    if (!wanted) return null;
    const candidates = wanted.toLowerCase().endsWith(NOTE)
      ? [wanted]
      : [wanted + NOTE, wanted, wanted + LIST];
    for (const candidate of candidates) {
      const exact = this.byPath.get(fold(candidate));
      if (exact?.length) return best(exact, candidate, sourceDir);
    }
    for (const candidate of candidates) {
      const tail = '/' + fold(candidate);
      const matches = (this.byName.get(fold(basename(candidate))) ?? []).filter(
        (path) => ('/' + fold(path)).endsWith(tail),
      );
      if (matches.length) return best(matches, candidate, sourceDir);
    }
    // A folder the note isn't in any more: names are unique per person, so
    // the name alone finds it, as long as only one file has it.
    for (const candidate of candidates) {
      if (candidate.includes('/')) {
        const matches = this.byName.get(fold(basename(candidate))) ?? [];
        if (matches.length === 1) return matches[0];
      }
    }
    return null;
  }
}
