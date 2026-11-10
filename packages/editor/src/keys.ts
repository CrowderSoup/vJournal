// Typing shortcuts. The note stays Markdown; these only wrap a selection
// or continue a list the way a notes editor should.

import {
  EditorSelection,
  type EditorState,
  type StateCommand,
} from '@codemirror/state';
import { syntaxTree } from '@codemirror/language';
import type { SyntaxNode } from '@lezer/common';

const LIST = /^(\s*)([-*+]|\d+[.)])(\s+)(\[[ xX]\][ \t]+)?(.*)$/;
const WORD = /[\p{L}\p{N}_]/u;

// An empty cursor wraps the word it sits in, so Cmd+B on "peas" bolds peas.
function wordAt(state: EditorState, pos: number) {
  const line = state.doc.lineAt(pos);
  const text = line.text;
  const rel = pos - line.from;
  if (
    !(rel > 0 && WORD.test(text[rel - 1])) &&
    !(rel < text.length && WORD.test(text[rel]))
  )
    return null;
  let from = rel;
  let to = rel;
  while (from > 0 && WORD.test(text[from - 1])) from -= 1;
  while (to < text.length && WORD.test(text[to])) to += 1;
  return from < to ? { from: line.from + from, to: line.from + to } : null;
}

function inside(state: EditorState, pos: number, names: Set<string>) {
  let node: SyntaxNode | null = syntaxTree(state).resolveInner(pos, -1);
  while (node) {
    if (names.has(node.name)) return true;
    node = node.parent;
  }
  return false;
}

function toggleWrap(marker: string, nodeName: string): StateCommand {
  return ({ state, dispatch }) => {
    const spec = state.changeByRange((range) => {
      if (range.empty && nodeName) {
        let node: SyntaxNode | null = syntaxTree(state).resolveInner(
          range.from,
          -1,
        );
        while (node && node.name !== nodeName) node = node.parent;
        if (
          node &&
          state.sliceDoc(node.from, node.from + marker.length) === marker &&
          state.sliceDoc(node.to - marker.length, node.to) === marker &&
          node.to - node.from >= marker.length * 2
        ) {
          return {
            changes: [
              { from: node.from, to: node.from + marker.length },
              { from: node.to - marker.length, to: node.to },
            ],
            range: EditorSelection.cursor(
              Math.max(node.from, range.from - marker.length),
            ),
          };
        }
      }
      const word = range.empty ? wordAt(state, range.from) : null;
      const from = word ? word.from : range.from;
      const to = word ? word.to : range.to;
      const longer =
        marker === '*' &&
        state.sliceDoc(from - 2, from) === '**' &&
        state.sliceDoc(to, to + 2) === '**';
      const around =
        !longer &&
        state.sliceDoc(from - marker.length, from) === marker &&
        state.sliceDoc(to, to + marker.length) === marker;
      if (around) {
        return {
          changes: [
            { from: from - marker.length, to: from },
            { from: to, to: to + marker.length },
          ],
          range: EditorSelection.range(
            from - marker.length,
            to - marker.length,
          ),
        };
      }
      const selected = state.sliceDoc(from, to);
      return {
        changes: { from, to, insert: marker + selected + marker },
        range: EditorSelection.range(from + marker.length, to + marker.length),
      };
    });
    dispatch(state.update(spec, { scrollIntoView: true, userEvent: 'input' }));
    return true;
  };
}

export const toggleBold = toggleWrap('**', 'StrongEmphasis');
export const toggleItalic = toggleWrap('*', 'Emphasis');
export const toggleCode = toggleWrap('`', 'InlineCode');

export const continueList: StateCommand = ({ state, dispatch }) => {
  const range = state.selection.main;
  if (!range.empty) return false;
  if (
    inside(
      state,
      range.from,
      new Set(['FencedCode', 'CodeBlock', 'Frontmatter']),
    )
  )
    return false;
  const line = state.doc.lineAt(range.from);
  const match = LIST.exec(line.text);
  if (!match) return false;
  const [, indent, marker, space, task = '', rest] = match;
  if (rest === '' && range.from === line.to) {
    dispatch(
      state.update({
        changes: { from: line.from, to: line.to, insert: '' },
        selection: EditorSelection.cursor(line.from),
        userEvent: 'input',
      }),
    );
    return true;
  }
  const num = /^(\d+)([.)])$/.exec(marker);
  const next = num ? String(Number(num[1]) + 1) + num[2] : marker;
  const box = task ? task.replace(/\[[xX]\]/, '[ ]') : '';
  // The note's own line break, so a CRLF note stays CRLF. In the document
  // a line break is one position, however many characters it is written as.
  const start = `${indent}${next}${space}${box}`;
  dispatch(
    state.update({
      changes: {
        from: range.from,
        to: range.from,
        insert: state.lineBreak + start,
      },
      selection: EditorSelection.cursor(range.from + 1 + start.length),
      userEvent: 'input',
    }),
  );
  return true;
};

function listLines(state: EditorState) {
  const lines = [];
  for (const range of state.selection.ranges) {
    const from = state.doc.lineAt(range.from);
    const to = state.doc.lineAt(range.to);
    for (let n = from.number; n <= to.number; n++)
      lines.push(state.doc.line(n));
  }
  return lines;
}

function indentLines(out: boolean): StateCommand {
  return ({ state, dispatch }) => {
    if (
      inside(
        state,
        state.selection.main.from,
        new Set(['FencedCode', 'CodeBlock']),
      )
    ) {
      if (!out) {
        dispatch(
          state.update(state.replaceSelection('  '), {
            scrollIntoView: true,
            userEvent: 'input',
          }),
        );
        return true;
      }
      const line = state.doc.lineAt(state.selection.main.from);
      const spaces = /^ {1,2}/.exec(line.text);
      if (spaces) {
        dispatch(
          state.update({
            changes: { from: line.from, to: line.from + spaces[0].length },
            userEvent: 'input',
          }),
        );
      }
      return true;
    }
    const lines = listLines(state);
    if (
      !lines.length ||
      !lines.every(
        (line) => LIST.test(line.text) || (out && /^ {1,2}/.test(line.text)),
      )
    )
      return false;
    const changes = lines.map((line) => {
      if (out) {
        const spaces = /^ {1,2}/.exec(line.text);
        return {
          from: line.from,
          to: line.from + (spaces ? spaces[0].length : 0),
          insert: '',
        };
      }
      return { from: line.from, to: line.from, insert: '  ' };
    });
    dispatch(state.update({ changes, userEvent: 'input' }));
    return true;
  };
}

export const indentList = indentLines(false);
export const outdentList = indentLines(true);
