// Display/toggle helper only. Authoritative validation/merge stays in vj-model.
export interface ListRow {
  line: number;
  section: string;
  checked: boolean;
  text: string;
  id: string;
}
export function listRows(source: string): ListRow[] {
  const rows: ListRow[] = [];
  let section = '';
  source.split('\n').forEach((raw, line) => {
    const value = raw.replace(/\r$/, '');
    if (/^##(?: |$)/.test(value)) section = value.replace(/^## ?/, '').trim();
    const match = /^- \[( |x|X)\] (.*?)(?: \^([a-z0-9]+))?$/.exec(value);
    if (match)
      rows.push({
        line,
        section,
        checked: match[1] !== ' ',
        text: match[2],
        id: match[3] ?? '',
      });
  });
  return rows;
}
export function toggleListLine(
  source: string,
  line: number,
  checked: boolean,
): string {
  const lines = source.split('\n');
  if (!lines[line] || !/^- \[( |x|X)\] /.test(lines[line]))
    throw new Error('List changed; refresh before toggling');
  lines[line] =
    lines[line].slice(0, 3) + (checked ? 'x' : ' ') + lines[line].slice(4);
  return lines.join('\n');
}
/** Add an unchecked item at the end of `section` ('' for the items before
 * any heading). It has no ID yet: the server assigns one when it syncs. */
export function addListItem(
  source: string,
  section: string,
  text: string,
): string {
  const item = text.replace(/[\r\n]+/g, ' ').trim();
  if (!item) return source;
  const lines = source.split('\n');
  const cr = source.includes('\r\n') ? '\r' : '';
  let current = '';
  let heading = -1;
  let firstHeading = -1;
  let last = -1;
  lines.forEach((raw, index) => {
    const value = raw.replace(/\r$/, '');
    if (/^##(?: |$)/.test(value)) {
      current = value.replace(/^## ?/, '').trim();
      if (firstHeading < 0) firstHeading = index;
      if (current === section && heading < 0) heading = index;
    } else if (current === section && /^- \[( |x|X)\] /.test(value))
      last = index;
  });
  let at: number;
  if (last >= 0) at = last + 1;
  else if (section && heading >= 0) at = heading + 1;
  else if (section) {
    // A new section goes at the end, after a blank line.
    const end = lines.at(-1) === '' ? lines.length - 1 : lines.length;
    const gap = end > 0 && lines[end - 1].replace(/\r$/, '') !== '' ? [cr] : [];
    lines.splice(end, 0, ...gap, `## ${section}${cr}`, `- [ ] ${item}${cr}`);
    return lines.join('\n');
  } else if (firstHeading >= 0) at = firstHeading;
  else at = lines.at(-1) === '' ? lines.length - 1 : lines.length;
  lines.splice(at, 0, `- [ ] ${item}${cr}`);
  return lines.join('\n');
}
export function wikiCandidates(
  entries: { path: string; kind: string }[],
  query: string,
): string[] {
  return entries
    .filter((entry) => entry.kind === 'note')
    .map((entry) => entry.path.replace(/\.md$/i, ''))
    .filter((path) =>
      path.toLocaleLowerCase().includes(query.toLocaleLowerCase()),
    )
    .slice(0, 50);
}
export function ftsQuery(text: string): string {
  return text
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map((word) => `"${word.replaceAll('"', '""')}"*`)
    .join(' AND ');
}
/** A new, empty list file, written as the server's listfmt.serialize writes
 * one: the title quoted where a YAML reader would misread it (_quote). */
export function newListText(title: string): string {
  const clean = title.trim();
  const quoted = /[:#[\]{}&*!|>'"%@`]|^[-?\s]|\s$/.test(clean)
    ? '"' + clean.replace(/\\/g, '\\\\').replace(/"/g, '\\"') + '"'
    : clean;
  return `---\ntype: list\ntitle: ${quoted}\n---\n`;
}
