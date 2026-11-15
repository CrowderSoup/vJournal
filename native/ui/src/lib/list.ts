import { newList, serialize } from '@vjournal/list';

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
/** A new, empty list file, written as the server's listfmt.serialize
 * writes one (@vjournal/list is its port). */
export function newListText(title: string): string {
  return serialize(newList(title));
}
