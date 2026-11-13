import { frontmatterEnd } from '@vjournal/editor';

/** Whether a note's text starts with "# <its title>", so the page shouldn't
 * show the title again above the editor. The web's note page does the same
 * (server/apps/web/views.py, _opens_with_title). */
export function opensWithTitle(text: string, title: string): boolean {
  const end = frontmatterEnd(text);
  const body = (end < 0 ? text : text.slice(end + 1)).replace(/^\s+/, '');
  const line = body.split('\n', 1)[0].replace(/\r$/, '');
  const m = /^#[ \t]+(.*?)[ \t#]*$/.exec(line);
  return !!m && m[1].trim().toLowerCase() === title.trim().toLowerCase();
}
