// The formatting toolbar, the same tools in both apps: along the top of the
// note while you scroll it or, for a host that asks (`float`), over the foot
// of the page only while you type. On a phone it's always just above the
// keyboard while you type. Its icons are the shared theme's (#i-bold and so
// on), which both apps put on the page. Attach shows when the app can keep
// files (host.upload).

import { type StateCommand } from '@codemirror/state';
import {
  EditorView,
  showPanel,
  ViewPlugin,
  type Panel,
  type ViewUpdate,
} from '@codemirror/view';

import { noteHost } from './host';
import { insertFiles } from './uploads';
import {
  cycleHeading,
  insertLink,
  insertUrlLink,
  toggleBold,
  toggleBullet,
  toggleCode,
  toggleItalic,
  toggleTask,
} from './keys';

const ACCEPT =
  'image/png,image/jpeg,image/gif,image/webp,application/pdf,.png,.jpg,.jpeg,.gif,.webp,.pdf';

interface Tool {
  icon: string;
  label: string;
  run: StateCommand;
}

export const isMac =
  typeof navigator !== 'undefined' &&
  /Mac|iPhone|iPad/.test(navigator.platform);
export const mod = isMac ? '⌘' : 'Ctrl+';

export const TOOLS: Tool[] = [
  { icon: 'bold', label: `Bold (${mod}B)`, run: toggleBold },
  { icon: 'italic', label: `Italic (${mod}I)`, run: toggleItalic },
  { icon: 'heading', label: 'Heading', run: cycleHeading },
  { icon: 'bullets', label: 'Bulleted list', run: toggleBullet },
  { icon: 'checkbox', label: 'Checkbox', run: toggleTask },
  { icon: 'link', label: 'Link to a note', run: insertLink },
  { icon: 'code', label: `Code (${mod}E)`, run: toggleCode },
];

export function icon(name: string) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('class', 'i');
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(ns, 'use');
  use.setAttribute('href', `#i-${name}`);
  svg.append(use);
  return svg;
}

function button(name: string, label: string, onPress: () => void) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'cm-tool';
  b.setAttribute('aria-label', label);
  b.title = label;
  b.append(icon(name));
  // Keep the cursor (and a phone's keyboard) in the note.
  b.addEventListener('mousedown', (event) => event.preventDefault());
  b.addEventListener('click', onPress);
  return b;
}

// On a phone the toolbar rides just above the keyboard: its bottom follows
// the visual viewport, which shrinks when the keyboard opens.
function followKeyboard(dom: HTMLElement) {
  const vv = typeof window !== 'undefined' ? window.visualViewport : null;
  if (!vv) return () => {};
  const place = () => {
    const below = window.innerHeight - vv.height - vv.offsetTop;
    dom.style.setProperty('--keyboard', `${Math.max(0, below)}px`);
  };
  vv.addEventListener('resize', place);
  vv.addEventListener('scroll', place);
  place();
  return () => {
    vv.removeEventListener('resize', place);
    vv.removeEventListener('scroll', place);
  };
}

export interface ToolbarOptions {
  /** What Link inserts: a [[note]] link (vJournal, the default) or a web
   * link, [text](address), for a host with no notes (vTodo). */
  links?: 'notes' | 'urls';
  /** Float over the foot of the page while you type, rather than take a row
   * at the top of the note. */
  float?: boolean;
}

const WEB_LINK: Tool = { icon: 'link', label: 'Link', run: insertUrlLink };

function tools(options: ToolbarOptions): Tool[] {
  if (options.links !== 'urls') return TOOLS;
  return TOOLS.map((tool) => (tool.run === insertLink ? WEB_LINK : tool));
}

const panelFor =
  (options: ToolbarOptions) =>
  (view: EditorView): Panel => ({ dom: bar(view, tools(options)), top: true });

function bar(view: EditorView, list: Tool[]): HTMLElement {
  const dom = document.createElement('div');
  dom.className = 'cm-toolbar';
  dom.setAttribute('role', 'toolbar');
  dom.setAttribute('aria-label', 'Formatting');
  for (const tool of list)
    dom.append(
      button(tool.icon, tool.label, () => {
        tool.run(view);
        view.focus();
      }),
    );
  if (view.state.facet(noteHost).upload) {
    const picker = document.createElement('input');
    picker.type = 'file';
    picker.multiple = true;
    picker.accept = ACCEPT;
    picker.hidden = true;
    picker.addEventListener('change', () => {
      const files = [...(picker.files ?? [])];
      picker.value = '';
      void insertFiles(view, files).then(() => view.focus());
    });
    dom.append(
      button('attach', 'Attach a photo or a file', () => picker.click()),
      picker,
    );
  }
  return dom;
}

/** The space kept between the line you're on and a floating toolbar. */
const CLEAR = 16;

// Over the foot of the page, not a CodeMirror panel: a panel's scroll margin
// is measured from the editor's own edge, so one fixed to the bottom of the
// screen counted nearly the whole screen as covered, and typing scrolled the
// page about. This one covers its own height. (CodeMirror measures from the
// visual viewport, so the keyboard is already allowed for.)
const floating = (options: ToolbarOptions) =>
  ViewPlugin.fromClass(
    class {
      dom: HTMLElement;
      stop: () => void;
      constructor(readonly view: EditorView) {
        this.dom = document.createElement('div');
        this.dom.className = 'cm-float';
        this.dom.append(bar(view, tools(options)));
        this.show();
        view.dom.append(this.dom);
        this.stop = followKeyboard(view.dom);
      }
      show() {
        this.dom.hidden = !this.view.state.facet(EditorView.editable);
      }
      update(update: ViewUpdate) {
        if (
          update.startState.facet(EditorView.editable) !==
          update.state.facet(EditorView.editable)
        )
          this.show();
      }
      destroy() {
        this.stop();
        this.dom.remove();
      }
    },
    {
      provide: (plugin) =>
        EditorView.scrollMargins.of((view) => {
          const dom = view.plugin(plugin)?.dom;
          return dom && !dom.hidden
            ? { bottom: dom.offsetHeight + CLEAR }
            : null;
        }),
    },
  );

const touch = () =>
  typeof matchMedia !== 'undefined' && matchMedia('(pointer: coarse)').matches;

// The toolbar, for an editable note. A read-only note has none.
export function toolbar(options: ToolbarOptions = {}) {
  const make = panelFor(options);
  return [
    options.float || touch()
      ? floating(options)
      : showPanel.compute([EditorView.editable], (state) =>
          state.facet(EditorView.editable) ? make : null,
        ),

    EditorView.updateListener.of((update) => {
      if (update.focusChanged)
        update.view.dom.classList.toggle('cm-typing', update.view.hasFocus);
    }),
  ];
}
