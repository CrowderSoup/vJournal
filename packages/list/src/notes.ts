// Notes on list items, as the server's apps/files/item_notes.py makes them,
// for an app that makes them itself (the native app, offline).

export const SNIPPET_LENGTH = 140;
const MAX_NAME = 80;

/** A note's name from its item's text: no slashes or link syntax, not too
 * long. As item_notes._safe_name. */
export function itemNoteName(text: string): string {
  let name = [...text]
    .map((c) =>
      '/\\[]|#^:*?"<>'.includes(c) || c.charCodeAt(0) < 32 ? ' ' : c,
    )
    .join('');
  name = name.split(/\s+/).filter(Boolean).join(' ');
  name = name.replace(/^[ .]+|[ .]+$/g, '');
  if ([...name].length > MAX_NAME) {
    const cut = [...name].slice(0, MAX_NAME).join('');
    const space = cut.lastIndexOf(' ');
    name =
      (space >= 0 ? cut.slice(0, space) : cut).replace(/^[ .]+|[ .]+$/g, '') ||
      cut;
  }
  return name || 'Note';
}

/** A new item note's text: frontmatter naming its list, as
 * item_notes.note_for_item writes it. `list` is how a [[link]] names the
 * list: its name without .list. */
export function itemNoteText(list: string): string {
  return `---\nlist: "[[${list}]]"\n---\n`;
}

/** The note's first words, past its frontmatter and a title heading. As
 * item_notes.snippet. */
export function noteSnippet(text: string): string {
  let body = text;
  const lines = text.split('\n');
  if (lines[0]?.trim() === '---') {
    const end = lines.findIndex((line, i) => i > 0 && line.trim() === '---');
    if (end > 0) body = lines.slice(end + 1).join('\n');
  }
  const words = body
    .split(/\r\n|\r|\n/)
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith('# '))
    .join(' ')
    .split(/\s+/)
    .filter(Boolean)
    .join(' ');
  const chars = [...words];
  return chars.length <= SNIPPET_LENGTH
    ? words
    : chars
        .slice(0, SNIPPET_LENGTH - 1)
        .join('')
        .trimEnd() + '…';
}
