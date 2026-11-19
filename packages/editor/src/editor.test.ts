import { assert, test } from 'vitest';

import { ensureSyntaxTree, syntaxTree } from '@codemirror/language';
import {
  EditorSelection,
  EditorState,
  type Extension,
  type StateCommand,
  type Transaction,
} from '@codemirror/state';

import { continueList, indentList, toggleBold, toggleItalic } from './keys';
import { journalMarkdown } from './markdown';
import {
  ImageWidget,
  buildDecorations,
  livePreview,
  previewField,
} from './preview';

// Decorations keep their widget on an untyped field.
const widgetOf = (value: unknown) => (value as { widget?: object }).widget;

type Painted = {
  doc: string;
  out: {
    from: number;
    to: number;
    class: string;
    widget: string;
    point: boolean;
  }[];
};

function state(doc: string, cursor = 0) {
  return EditorState.create({
    doc,
    selection: EditorSelection.cursor(cursor),
    extensions: [journalMarkdown()],
  });
}

function paint(doc: string, cursor = 0): Painted {
  const editor = state(doc, cursor);
  const set = buildDecorations(editor);
  const out: Painted['out'] = [];
  set.between(0, editor.doc.length, (from, to, value) => {
    out.push({
      from,
      to,
      class: value.spec.class || '',
      widget: widgetOf(value)?.constructor.name ?? '',
      point: Boolean(value.point),
    });
  });
  return { doc, out };
}

function classesAt(painted: Painted, index: number) {
  return painted.out
    .filter((item) => item.class && item.from <= index && item.to > index)
    .map((item) => item.class);
}

function replaces(painted: Painted) {
  return painted.out
    .filter((item) => item.point && item.from < item.to)
    .sort((a, b) => a.from - b.from || a.to - b.to);
}

function hidden(painted: Painted, text: string) {
  const at = painted.doc.indexOf(text);
  assert.notEqual(at, -1, text);
  return replaces(painted).some(
    (item) => item.from <= at && item.to >= at + text.length,
  );
}

function shown(painted: Painted, text: string) {
  return !hidden(painted, text);
}

function assertNoOverlap(painted: Painted) {
  const ranges = replaces(painted);
  for (let i = 1; i < ranges.length; i++) {
    assert.ok(
      ranges[i].from >= ranges[i - 1].to,
      `${ranges[i - 1].from}-${ranges[i - 1].to} overlaps ${ranges[i].from}-${ranges[i].to}`,
    );
  }
}

function names(doc: string) {
  const found = new Set<string>();
  syntaxTree(state(doc, 0)).iterate({
    enter(node) {
      found.add(node.name);
    },
  });
  return found;
}

const sample = `---
title: Garden
---

# Plan

Grow **tomatoes** and *basil*.

- [ ] seeds
- [x] beds
  - nested

> [!tip] Start early
> Frost is over.

See [[Tomatoes|the plants]] and #garden.

| Crop | When |
| --- | --- |
| Peas | March |

\`\`\`
water
\`\`\`

A line
====

<https://example.com>

![plot](https://example.com/a.png)
`;

test('frontmatter, wikilinks, and tags parse as their own nodes', () => {
  const found = names(sample);
  assert.ok(found.has('Frontmatter'));
  assert.ok(found.has('WikiLink'));
  assert.ok(found.has('Tag'));
  assert.ok(!found.has('SetextHeading2') || sample.includes('===='));
  assert.equal(
    names('---\ntitle: Hi\n---\n\n# Plan\n').has('ATXHeading1'),
    true,
  );
  assert.equal(
    names('---\ntitle: Hi\n---\n\n# Plan\n').has('HorizontalRule'),
    false,
  );
});

test('a rule at the top stays a rule when it is not frontmatter', () => {
  assert.equal(names('---\n\nNot properties\n').has('Frontmatter'), false);
  assert.equal(names('---\n\nNot properties\n').has('HorizontalRule'), true);
});

test('bold and headings show their formatting, and the marks when the cursor is in them', () => {
  const away = paint('Grow **tomatoes**.\n', 0);
  assert.ok(
    classesAt(away, away.doc.indexOf('tomatoes')).includes('cm-strong'),
  );
  assert.ok(hidden(away, '**'));
  assertNoOverlap(away);

  const inside = paint('Grow **tomatoes**.\n', 'Grow **tom'.length);
  assert.ok(
    classesAt(inside, inside.doc.indexOf('tomatoes')).includes('cm-strong'),
  );
  assert.ok(shown(inside, '**'));
  assert.ok(inside.out.some((item) => item.class === 'cm-formatting'));

  const heading = paint('# Plan\n\nNext\n', 10);
  assert.ok(classesAt(heading, heading.doc.indexOf('Plan')).includes('cm-h1'));
  assert.ok(hidden(heading, '#'));
  const editing = paint('# Plan\n', 2);
  assert.ok(classesAt(editing, editing.doc.indexOf('Plan')).includes('cm-h1'));
  assert.ok(shown(editing, '#'));
});

test('lists, tasks, quotes, links, and wikilinks hide marks until the cursor is there', () => {
  const doc =
    '- [ ] seeds\n- peas\n\n> [!tip] Start early\n> Frost\n\n[[Tomatoes|the plants]] and [site](https://example.com)\n';
  const away = paint(doc, doc.length);
  assert.ok(away.out.some((item) => item.widget === 'CheckWidget'));
  assert.ok(away.out.some((item) => item.widget === 'BulletWidget'));
  assert.ok(hidden(away, '> '));
  assert.ok(hidden(away, '[!tip] '));
  assert.ok(
    classesAt(away, away.doc.indexOf('Start early')).includes(
      'cm-callout-title',
    ),
  );
  assert.ok(away.out.some((item) => item.class.includes('cm-callout-tip')));
  assert.ok(hidden(away, '[[Tomatoes|'));
  assert.ok(
    classesAt(away, away.doc.indexOf('the plants')).includes('cm-wikilink'),
  );
  assert.ok(hidden(away, 'https://example.com'));
  assert.ok(classesAt(away, away.doc.indexOf('site')).includes('cm-link'));
  assertNoOverlap(away);

  const onList = paint('- peas\n', 3);
  assert.ok(shown(onList, '-'));
  assert.equal(
    onList.out.some((item) => item.widget === 'BulletWidget'),
    false,
  );
});

test('tags, code, tables, rules, and images take their reading shape', () => {
  const tagged = paint('Plant #garden and not#this\n', 0);
  assert.ok(
    classesAt(tagged, tagged.doc.indexOf('#garden')).includes('cm-tag'),
  );
  assert.equal(
    classesAt(tagged, tagged.doc.indexOf('not#this')).includes('cm-tag'),
    false,
  );

  const code = paint('Before\n\n```js\nconst x = 1\n```\n', 0);
  assert.ok(hidden(code, '```'));
  assert.ok(code.out.some((item) => item.class === 'cm-code-line'));
  const inCode = paint('```js\nconst x = 1\n```\n', 8);
  assert.ok(shown(inCode, '```'));

  const table = paint('\n| a | b |\n| --- | --- |\n| 1 | 2 |\n', 0);
  assert.ok(table.out.some((item) => item.widget === 'TableWidget'));
  const rule = paint('Before\n\n---\n\nAfter\n', 0);
  assert.ok(rule.out.some((item) => item.widget === 'RuleWidget'));
  const image = paint('See ![plot](https://example.com/a.png)\n', 0);
  assert.ok(image.out.some((item) => item.widget === 'ImageWidget'));
  assertNoOverlap(paint(sample, 0));
  assertNoOverlap(paint(sample, sample.indexOf('tomatoes')));
});

test('properties collapse until the cursor is inside them', () => {
  const doc = '---\ntitle: Garden\n---\n\nBody\n';
  const away = paint(doc, doc.length);
  assert.ok(away.out.some((item) => item.widget === 'PropsWidget'));
  assert.ok(hidden(away, 'title:'));
  const inside = paint(doc, 5);
  assert.equal(
    inside.out.some((item) => item.widget === 'PropsWidget'),
    false,
  );
  assert.ok(inside.out.some((item) => item.class === 'cm-frontmatter'));
});

test('moving the cursor collapses properties without changing the note', () => {
  const doc = '---\ntitle: Garden\n---\n\nBody\n';
  const open = EditorState.create({
    doc,
    selection: EditorSelection.cursor(4),
    extensions: [journalMarkdown(), previewField],
  });
  assert.equal(open.field(previewField).size > 0, true);
  const closed = open.update({
    selection: EditorSelection.cursor(doc.length),
  }).state;
  const widgets: string[] = [];
  closed.field(previewField).between(0, doc.length, (_from, _to, value) => {
    const widget = widgetOf(value);
    if (widget) widgets.push(widget.constructor.name);
  });
  assert.ok(widgets.includes('PropsWidget'));
  assert.equal(closed.doc.toString(), doc);
});

test('a collapsed block covers its whole lines, including the line break', () => {
  const rule = paint('Before\n\n---\n\nAfter\n', 0);
  const widget = rule.out.find((item) => item.widget === 'RuleWidget')!;
  const at = rule.doc.indexOf('---');
  assert.ok(widget.from <= at);
  assert.ok(widget.to > rule.doc.indexOf('\n', at));

  const doc = '---\ntitle: Garden\n---\n\nBody\n';
  const props = paint(doc, doc.length).out.find(
    (item) => item.widget === 'PropsWidget',
  )!;
  assert.equal(props.from, 0);
  assert.equal(props.to, doc.indexOf('\n\n') + 1);

  const fence = paint('Before\n\n```js\nconst x = 1\n```\n', 0);
  const marks = fence.out.filter(
    (item) => item.point && fence.doc.slice(item.from, item.to).includes('```'),
  );
  assert.ok(marks.length >= 2);
  for (const mark of marks) assert.equal(fence.doc[mark.to - 1], '\n');
  assertNoOverlap(fence);
});

function apply(command: StateCommand, doc: string, cursor: number) {
  const editor = state(doc, cursor);
  let next: Transaction | null = null as Transaction | null;
  const ran = command({
    state: editor,
    dispatch: (transaction) => {
      next = transaction;
    },
  });
  assert.equal(ran, true);
  return next!.newDoc.toString();
}

test('enter continues a list and ends a blank item', () => {
  assert.equal(apply(continueList, '- peas', '- peas'.length), '- peas\n- ');
  assert.equal(
    apply(continueList, '1. peas', '1. peas'.length),
    '1. peas\n2. ',
  );
  assert.equal(
    apply(continueList, '- [x] peas', '- [x] peas'.length),
    '- [x] peas\n- [ ] ',
  );
  assert.equal(apply(continueList, '- ', 2), '');
  assert.equal(apply(continueList, '- [ ] ', '- [ ] '.length), '');
  const code = '```\n- not a list\n```\n';
  assert.equal(
    continueList({
      state: state(code, 6),
      dispatch() {
        throw new Error('should not edit code');
      },
    }),
    false,
  );
});

test('bold and italic wrap the word, unwrap, and stack', () => {
  assert.equal(apply(toggleBold, 'peas', 2), '**peas**');
  assert.equal(apply(toggleBold, '**peas**', 4), 'peas');
  assert.equal(apply(toggleItalic, 'peas', 2), '*peas*');
  assert.equal(apply(toggleItalic, '**peas**', 4), '***peas***');
  assert.equal(apply(toggleItalic, '***peas***', 5), '**peas**');
});

test('tab indents a list item', () => {
  assert.equal(apply(indentList, '- peas\n', 3), '  - peas\n');
});

test('enter keeps a CRLF note CRLF', () => {
  const crlf = EditorState.create({
    doc: '- peas',
    selection: EditorSelection.cursor('- peas'.length),
    extensions: [journalMarkdown(), EditorState.lineSeparator.of('\r\n')],
  });
  let next: Transaction | undefined;
  continueList({ state: crlf, dispatch: (tr) => (next = tr) });
  assert.equal(next!.newDoc.sliceString(0, undefined, '\r\n'), '- peas\r\n- ');
  // The cursor is after the new marker: the line break counts once.
  assert.equal(next!.newSelection.main.head, next!.newDoc.length);
  // In the middle of a note too, where an off-by-one lands on the next line.
  const middle = EditorState.create({
    doc: '- peas\r\nafter',
    selection: EditorSelection.cursor('- peas'.length),
    extensions: [journalMarkdown(), EditorState.lineSeparator.of('\r\n')],
  });
  continueList({ state: middle, dispatch: (tr) => (next = tr) });
  assert.equal(next!.newDoc.line(2).text, '- ');
  assert.equal(next!.newSelection.main.head, next!.newDoc.line(2).to);
});

test('an image is a label unless the host asks for remote images', () => {
  const doc = 'text\n\n![a cat](https://example.com/cat.png)\n';
  const image = (extensions: Extension[]) => {
    const editor = EditorState.create({
      doc,
      selection: EditorSelection.cursor(0),
      extensions: [journalMarkdown(), ...extensions],
    });
    const found: ImageWidget[] = [];
    editor.field(previewField).between(0, doc.length, (_from, _to, value) => {
      const widget = widgetOf(value.spec);
      if (widget instanceof ImageWidget) found.push(widget);
    });
    assert.equal(found.length, 1);
    return found[0];
  };
  assert.equal(image([livePreview()]).remote, false);
  assert.equal(image([livePreview({ remoteImages: false })]).remote, false);
  const shown = image([livePreview({ remoteImages: true })]);
  assert.equal(shown.remote, true);
  assert.equal(shown.src, 'https://example.com/cat.png');
});

test('the toolbar turns lines into headings, bullets and checkboxes, and back', async () => {
  const { cycleHeading, toggleBullet, toggleTask, insertLink } =
    await import('./keys');
  const run = (cmd: StateCommand, doc: string, from = 0, to = from) => {
    let state = EditorState.create({
      doc,
      selection: EditorSelection.range(from, to),
    });
    cmd({
      state,
      dispatch: (tr: Transaction) => {
        state = tr.state;
      },
    });
    return state;
  };
  const text = (cmd: StateCommand, doc: string, from = 0, to = from) =>
    run(cmd, doc, from, to).doc.toString();
  assert.equal(text(cycleHeading, 'Plan'), '# Plan');
  assert.equal(text(cycleHeading, '# Plan'), '## Plan');
  assert.equal(text(cycleHeading, '### Plan'), 'Plan');
  assert.equal(text(cycleHeading, '- [ ] Plan'), '# Plan');
  assert.equal(text(toggleBullet, 'a\nb', 0, 3), '- a\n- b');
  assert.equal(text(toggleBullet, '- a'), 'a');
  assert.equal(text(toggleBullet, '  - [x] a'), '  - a');
  assert.equal(text(toggleTask, 'milk'), '- [ ] milk');
  assert.equal(text(toggleTask, '- milk'), '- [ ] milk');
  assert.equal(text(toggleTask, '- [x] milk'), 'milk');
  assert.equal(text(insertLink, 'see Plan', 4, 8), 'see [[Plan]]');
  const empty = run(insertLink, 'see ', 4);
  assert.equal(empty.doc.toString(), 'see [[]]');
  assert.equal(empty.selection.main.head, 6);
});

test('a web link wraps the selection and waits for the address', async () => {
  const { insertUrlLink } = await import('./keys');
  const run = (doc: string, from: number, to = from) => {
    let state = EditorState.create({
      doc,
      selection: EditorSelection.range(from, to),
    });
    insertUrlLink({
      state,
      dispatch: (tr: Transaction) => {
        state = tr.state;
      },
    });
    return state;
  };
  const picked = run('see docs', 4, 8);
  assert.equal(picked.doc.toString(), 'see [docs]()');
  assert.equal(picked.selection.main.head, 11);
  const empty = run('see ', 4);
  assert.equal(empty.doc.toString(), 'see []()');
  assert.equal(empty.selection.main.head, 5);
});

test('text past the first parse takes its reading shape when the parse catches up', () => {
  // The first parse stops near the viewport; the rest arrives later as a
  // transaction with a new tree and no edit or cursor move.
  const filler = 'plain line\n\n'.repeat(5000);
  const doc = filler + '**late**\n';
  let editor = EditorState.create({
    doc,
    extensions: [journalMarkdown(), livePreview()],
  });
  const at = filler.length;
  const hidden = () => {
    let found = false;
    editor.field(previewField).between(at, at + 2, (from, to, value) => {
      if (from === at && to === at + 2 && !value.spec.class) found = true;
    });
    return found;
  };
  assert.isFalse(hidden(), 'not parsed yet, so still plain');
  assert.ok(ensureSyntaxTree(editor, editor.doc.length, 5000));
  editor = editor.update({}).state;
  assert.isTrue(hidden(), 'the bold marks hide once the tree reaches them');
});
