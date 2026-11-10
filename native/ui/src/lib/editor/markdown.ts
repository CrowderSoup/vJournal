// Markdown, the way a note is stored, with the bits vJournal reads:
// YAML frontmatter, [[wikilinks]], and #tags. CommonMark plus tables,
// task lists, and strikethrough. Bare URLs stay plain text, matching
// the web app's note page (it does not linkify).
// From the web app's editor (vJournal assets/editor/src/markdown.js).

import { markdown } from '@codemirror/lang-markdown';
import type { Input } from '@lezer/common';
import {
  Strikethrough,
  Table,
  TaskList,
  type MarkdownConfig,
} from '@lezer/markdown';

export function frontmatterEnd(text: string): number {
  const firstBreak = text.indexOf('\n');
  const first = (firstBreak < 0 ? text : text.slice(0, firstBreak)).replace(
    /\r$/,
    '',
  );
  if (!/^---[ \t]*$/.test(first) || firstBreak < 0) return -1;
  let i = firstBreak + 1;
  while (i < text.length) {
    const nl = text.indexOf('\n', i);
    const line = text.slice(i, nl < 0 ? text.length : nl).replace(/\r$/, '');
    if (/^---[ \t]*$/.test(line)) return i + line.length;
    if (nl < 0) return -1;
    i = nl + 1;
  }
  return -1;
}

// At the top of a note, --- fences are properties, not a rule and a heading.
const frontmatter: MarkdownConfig = {
  defineNodes: [{ name: 'Frontmatter', block: true }],
  parseBlock: [
    {
      name: 'Frontmatter',
      before: 'HorizontalRule',
      parse(cx, line) {
        if (cx.lineStart !== 0 || line.pos !== 0) return false;
        if (!/^---[ \t]*$/.test(line.text)) return false;
        // The whole document. `input` is internal to @lezer/markdown's types,
        // but it is the parse input the context reads from.
        const input = (cx as unknown as { input: Input }).input;
        const end = frontmatterEnd(input.read(0, input.length));
        if (end < 0) return false;
        while (cx.lineStart < end) {
          if (!cx.nextLine()) break;
        }
        cx.addElement(cx.elt('Frontmatter', 0, end));
        return true;
      },
    },
  ],
};

const wikiLink: MarkdownConfig = {
  defineNodes: ['WikiLink', 'WikiLinkMark'],
  parseInline: [
    {
      name: 'WikiLink',
      before: 'Link',
      parse(cx, next, pos) {
        const embed =
          next === 33 && cx.char(pos + 1) === 91 && cx.char(pos + 2) === 91;
        if (!embed && !(next === 91 && cx.char(pos + 1) === 91)) return -1;
        const open = embed ? 3 : 2;
        for (let i = pos + open; i < cx.end - 1; i++) {
          const ch = cx.char(i);
          if (ch === 10 || ch === 13) return -1;
          if (ch === 92) {
            i += 1;
            continue;
          }
          if (ch === 93 && cx.char(i + 1) === 93) {
            return cx.addElement(
              cx.elt('WikiLink', pos, i + 2, [
                cx.elt('WikiLinkMark', pos, pos + open),
                cx.elt('WikiLinkMark', i, i + 2),
              ]),
            );
          }
        }
        return -1;
      },
    },
  ],
};

// Same shape as the tag scanner in the server's apps/web/markdown.py.
const tagText = /^#([^\s!"#$%&'()*+,.:;<=>?@[\\\]^`{|}~]+)/;

const tag: MarkdownConfig = {
  defineNodes: ['Tag'],
  parseInline: [
    {
      name: 'Tag',
      before: 'Link',
      parse(cx, next, pos) {
        if (next !== 35) return -1;
        if (pos > cx.offset) {
          const prev = cx.char(pos - 1);
          if (prev !== 32 && prev !== 9 && prev !== 10 && prev !== 13)
            return -1;
        }
        const match = tagText.exec(cx.slice(pos, cx.end));
        if (!match || /^\d+$/.test(match[1])) return -1;
        return cx.addElement(cx.elt('Tag', pos, pos + match[0].length));
      },
    },
  ],
};

export function journalMarkdown() {
  return markdown({
    extensions: [frontmatter, Table, TaskList, Strikethrough, wikiLink, tag],
  });
}
