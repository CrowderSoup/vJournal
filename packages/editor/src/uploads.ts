// Files being added to a note. A photo shows straight away, from the copy
// the device already has, under a bar that says how far its upload has got.
// When the app has kept it, the placeholder becomes the ![[embed]] line; if
// it couldn't, the placeholder says so and offers Retry or Remove. The
// placeholder isn't text, so a note saved meanwhile never names a file that
// isn't there yet.

import {
  StateEffect,
  StateField,
  type EditorState,
  type Extension,
} from '@codemirror/state';
import { Decoration, EditorView, WidgetType } from '@codemirror/view';
import { noteHost } from './host';

export interface Pending {
  id: number;
  pos: number;
  name: string;
  // An object URL for a photo's own bytes; null for a PDF.
  preview: string | null;
  // 0 to 1, or null while the app can't say.
  progress: number | null;
  problem: string | null;
}

const add = StateEffect.define<Pending>({
  map: (value, changes) => ({ ...value, pos: changes.mapPos(value.pos, 1) }),
});
const update = StateEffect.define<{
  id: number;
  progress?: number | null;
  problem?: string | null;
}>();
const drop = StateEffect.define<number>();

// The files themselves, for Retry. Ids are unique across views.
const files = new Map<number, File>();
let nextId = 1;

const PREVIEWABLE = /^image\/(png|jpeg|gif|webp)$/;

class UploadWidget extends WidgetType {
  constructor(readonly item: Pending) {
    super();
  }
  eq(other: UploadWidget) {
    const a = this.item;
    const b = other.item;
    return (
      a.id === b.id &&
      a.progress === b.progress &&
      a.problem === b.problem &&
      a.preview === b.preview
    );
  }
  toDOM(view: EditorView) {
    const { item } = this;
    const box = document.createElement('div');
    box.className = item.problem ? 'cm-upload failed' : 'cm-upload';
    box.dataset.upload = String(item.id);
    if (item.preview) {
      const img = document.createElement('img');
      img.src = item.preview;
      img.alt = '';
      box.append(img);
    } else {
      const name = document.createElement('div');
      name.className = 'cm-upload-file';
      name.textContent = item.name;
      box.append(name);
    }
    const state = document.createElement('div');
    state.className = 'cm-upload-state';
    state.setAttribute('role', 'status');
    const words = document.createElement('span');
    if (item.problem) {
      words.textContent = `Couldn't add ${item.name}. ${item.problem}`;
      state.append(words);
      const actions = document.createElement('span');
      actions.className = 'cm-upload-actions';
      const button = (label: string, run: () => void) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.textContent = label;
        b.addEventListener('mousedown', (event) => event.preventDefault());
        b.addEventListener('click', (event) => {
          event.preventDefault();
          run();
        });
        actions.append(b);
      };
      button('Retry', () => void start(view, item.id));
      button('Remove', () => forget(view, item.id));
      state.append(actions);
    } else {
      const pct =
        item.progress === null ? null : Math.round(item.progress * 100);
      words.textContent =
        pct === null || pct >= 100 ? 'Adding…' : `Uploading… ${pct}%`;
      const bar = document.createElement('span');
      bar.className = 'cm-upload-bar';
      const fill = document.createElement('span');
      if (pct === null) bar.classList.add('busy');
      else fill.style.width = `${pct}%`;
      bar.append(fill);
      state.append(words, bar);
    }
    box.append(state);
    return box;
  }
  ignoreEvent() {
    return true;
  }
}

export const uploadField = StateField.define<Pending[]>({
  create: () => [],
  update(list, tr) {
    let next = tr.docChanged
      ? list.map((p) => ({ ...p, pos: tr.changes.mapPos(p.pos, 1) }))
      : list;
    for (const effect of tr.effects) {
      if (effect.is(add)) next = [...next, effect.value];
      else if (effect.is(update)) {
        const { id, ...rest } = effect.value;
        next = next.map((p) => (p.id === id ? { ...p, ...rest } : p));
      } else if (effect.is(drop))
        next = next.filter((p) => p.id !== effect.value);
    }
    return next;
  },
  provide: (field) =>
    EditorView.decorations.from(field, (list) =>
      Decoration.set(
        list.map((item) =>
          Decoration.widget({
            widget: new UploadWidget(item),
            block: true,
            side: 1,
          }).range(item.pos),
        ),
        true,
      ),
    ),
});

/** The files still on their way into the note. */
export function pendingUploads(state: EditorState): Pending[] {
  return state.field(uploadField, false) ?? [];
}

function dispatch(
  view: EditorView,
  spec: Parameters<EditorView['dispatch']>[0],
) {
  // The note may have been closed while the file was on its way.
  if ((view as unknown as { destroyed?: boolean }).destroyed) return false;
  view.dispatch(spec);
  return true;
}

function forget(view: EditorView, id: number) {
  const item = pendingUploads(view.state).find((p) => p.id === id);
  if (item?.preview) URL.revokeObjectURL(item.preview);
  files.delete(id);
  dispatch(view, { effects: drop.of(id) });
}

// Upload one placeholder's file; resolves true once its embed is in.
async function start(view: EditorView, id: number): Promise<boolean> {
  const upload = view.state.facet(noteHost).upload;
  const file = files.get(id);
  if (!upload || !file) return false;
  dispatch(view, { effects: update.of({ id, progress: null, problem: null }) });
  let embed: string;
  try {
    embed = await upload(file, (fraction) => {
      dispatch(view, {
        effects: update.of({
          id,
          progress: Math.max(0, Math.min(1, fraction)),
        }),
      });
    });
  } catch (cause) {
    const why = cause instanceof Error ? cause.message : String(cause);
    dispatch(view, {
      effects: update.of({
        id,
        problem: why || 'Check your connection and try again.',
      }),
    });
    return false;
  }
  const item = pendingUploads(view.state).find((p) => p.id === id);
  if (!item) return false; // removed meanwhile
  const at = Math.min(item.pos, view.state.doc.length);
  const line = view.state.doc.lineAt(at);
  const before = at > line.from ? '\n' : '';
  const after = at < line.to ? '\n' : '';
  const insert = before + embed + after;
  const head = view.state.selection.main.head;
  if (item.preview) URL.revokeObjectURL(item.preview);
  files.delete(id);
  dispatch(view, {
    changes: { from: at, insert },
    effects: drop.of(id),
    // Keep the cursor after what was added when it was where the file went.
    selection: head === at ? { anchor: at + insert.length } : undefined,
    userEvent: 'input.paste',
  });
  return true;
}

// Add the files at `pos` (the cursor, or where they were dropped): each
// shows at once and becomes its own ![[embed]] line when the app has it.
// Resolves when every file has gone in or failed; true if any went in.
export async function insertFiles(
  view: EditorView,
  list: File[],
  pos = view.state.selection.main.head,
): Promise<boolean> {
  if (!view.state.facet(noteHost).upload || !list.length) return false;
  const at = Math.min(pos, view.state.doc.length);
  const ids = list.map((file) => {
    const id = nextId++;
    files.set(id, file);
    const preview =
      PREVIEWABLE.test(file.type) && typeof URL.createObjectURL === 'function'
        ? URL.createObjectURL(file)
        : null;
    dispatch(view, {
      effects: add.of({
        id,
        pos: at,
        name: file.name,
        preview,
        progress: null,
        problem: null,
      }),
      scrollIntoView: true,
    });
    return id;
  });
  // One at a time, in the order they were picked, so the lines keep it.
  let any = false;
  for (const id of ids) any = (await start(view, id)) || any;
  return any;
}

export function uploads(): Extension {
  return uploadField;
}
