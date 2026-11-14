import { assert, test } from 'vitest';

import { syntaxTree } from '@codemirror/language';
import {
  EditorSelection,
  EditorState,
  type TransactionSpec,
} from '@codemirror/state';
import type { EditorView } from '@codemirror/view';

import {
  hostedEditor,
  insertFiles,
  isImageName,
  linkTarget,
  wikiParts,
} from './host';
import { journalMarkdown } from './markdown';
import { ImageWidget, livePreview, previewField } from './preview';

const widgetOf = (value: unknown) => (value as { widget?: object }).widget;

function editor(doc: string, cursor = 0, host = {}) {
  return EditorState.create({
    doc,
    selection: EditorSelection.cursor(cursor),
    extensions: [journalMarkdown(), livePreview(), hostedEditor(host)],
  });
}

function images(state: EditorState) {
  const found: ImageWidget[] = [];
  state
    .field(previewField)
    .between(0, state.doc.length, (_from, _to, value) => {
      const widget = widgetOf(value.spec);
      if (widget instanceof ImageWidget) found.push(widget);
    });
  return found;
}

// The link syntax node that covers `at`.
function target(doc: string, at: number) {
  const state = editor(doc, doc.length);
  for (
    let node = syntaxTree(state).resolveInner(at, 1) as ReturnType<
      ReturnType<typeof syntaxTree>['resolveInner']
    > | null;
    node;
    node = node.parent
  ) {
    const found = linkTarget(state, node);
    if (found) return found;
  }
  return null;
}

test('wikiParts splits off the alias, not an escaped pipe', () => {
  assert.deepEqual(wikiParts('Plan#Goals|the plan'), {
    target: 'Plan#Goals',
    alias: 'the plan',
  });
  assert.deepEqual(wikiParts('photo.png|300'), {
    target: 'photo.png',
    alias: '300',
  });
  assert.deepEqual(wikiParts('a\\|b'), { target: 'a', alias: 'b' });
  assert.deepEqual(wikiParts(' Plan '), { target: 'Plan', alias: '' });
});

test('isImageName knows images by their extension', () => {
  assert.ok(isImageName('photo.PNG'));
  assert.ok(isImageName('Trips/beach.jpeg'));
  assert.ok(!isImageName('report.pdf'));
  assert.ok(!isImageName('Plan'));
});

test('a vault image embed draws through the host, sized when asked', () => {
  const imageUrl = (name: string) => `/img/${name}`;
  const doc = 'text\n\n![[Trips/beach.png|300]]\n\n![[photo.jpg]]\n';
  const found = images(editor(doc, 0, { imageUrl }));
  assert.equal(found.length, 2);
  assert.equal(found[0].src, 'Trips/beach.png');
  assert.equal(found[0].width, 300);
  assert.equal(found[0].imageUrl, imageUrl);
  assert.equal(found[1].src, 'photo.jpg');
  assert.equal(found[1].width, null);
});

test('an embed stays text while the cursor is in it, or with no host', () => {
  const doc = 'text\n\n![[photo.jpg]]\n';
  assert.equal(images(editor(doc, doc.indexOf('photo'))).length, 0);
  assert.equal(images(editor(doc, 0)).length, 0);
  assert.equal(
    images(editor(doc, doc.indexOf('photo'), { imageUrl: () => null })).length,
    0,
  );
});

test('a PDF embed is not an image', () => {
  const doc = 'text\n\n![[report.pdf]]\n';
  assert.equal(images(editor(doc, 0, { imageUrl: () => 'x' })).length, 0);
});

test('a relative Markdown image is a vault path the host resolves', () => {
  const doc = 'text\n\n![a cat](My%20cat.png)\n';
  const found = images(editor(doc, 0, { imageUrl: () => 'x' }));
  assert.equal(found.length, 1);
  assert.equal(found[0].src, 'My cat.png');
  assert.equal(found[0].alt, 'a cat');
});

test('linkTarget names what a link points at', () => {
  const doc = [
    'See [[Plan#Goals|the plan]] and ![[photo.png|300]].',
    'A [site](https://example.com) and <https://x.org>.',
    'A [file](Notes/My%20note.md) and #project/vj.',
  ].join('\n');
  assert.deepEqual(target(doc, doc.indexOf('the plan')), {
    kind: 'wiki',
    target: 'Plan#Goals',
    embed: false,
  });
  assert.deepEqual(target(doc, doc.indexOf('photo')), {
    kind: 'wiki',
    target: 'photo.png',
    embed: true,
  });
  assert.deepEqual(target(doc, doc.indexOf('site')), {
    kind: 'url',
    target: 'https://example.com',
    embed: false,
  });
  assert.deepEqual(target(doc, doc.indexOf('x.org')), {
    kind: 'url',
    target: 'https://x.org',
    embed: false,
  });
  assert.deepEqual(target(doc, doc.indexOf('file')), {
    kind: 'wiki',
    target: 'Notes/My note.md',
    embed: false,
  });
  assert.deepEqual(target(doc, doc.indexOf('project')), {
    kind: 'tag',
    target: 'project/vj',
    embed: false,
  });
});

test('files go in as embeds where the cursor is, each on its own line', async () => {
  const upload = async (files: File[]) => files.map((f) => `![[${f.name}]]`);
  const fake = (state: EditorState) => {
    const view = {
      state,
      dispatch(spec: TransactionSpec) {
        view.state = view.state.update(spec).state;
      },
    };
    return view;
  };
  const view = fake(editor('Morning\nwalk', 'Morning'.length, { upload }));
  const files = [new File(['x'], 'a.jpg'), new File(['y'], 'b.pdf')];
  assert.ok(await insertFiles(view as unknown as EditorView, files));
  assert.equal(
    view.state.doc.toString(),
    'Morning\n![[a.jpg]]\n![[b.pdf]]\nwalk',
  );
  assert.equal(
    view.state.selection.main.head,
    'Morning\n![[a.jpg]]\n![[b.pdf]]'.length,
  );
  const none = fake(editor('x', 0));
  assert.equal(await insertFiles(none as unknown as EditorView, files), false);
});
