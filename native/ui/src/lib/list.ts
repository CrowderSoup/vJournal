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
