// Find and replace in the open note, as code editors do it: a small box over
// the top of the text, every match marked, and a count. CodeMirror's search
// does the searching (@codemirror/search); this is its panel, its keys and
// what they skip. The look is the shared theme's (editor.css, .cm-find).

import {
  closeSearchPanel,
  findNext,
  findPrevious,
  openSearchPanel,
  replaceAll,
  replaceNext,
  search,
  searchPanelOpen,
  SearchQuery,
  setSearchQuery,
} from '@codemirror/search';
import {
  Facet,
  type EditorState,
  type Extension,
  type SelectionRange,
  type Text,
} from '@codemirror/state';
import {
  EditorView,
  ViewPlugin,
  type Panel,
  type ViewUpdate,
} from '@codemirror/view';

import { frontmatterEnd } from './markdown';
import { icon, isMac, mod } from './toolbar';

export interface FindOptions {
  /** The box opened or closed. */
  onToggle?: (open: boolean) => void;
}

const onToggle = Facet.define<(open: boolean) => void>();

export interface FindTerms {
  search: string;
  replace?: string;
  caseSensitive?: boolean;
  wholeWord?: boolean;
  regexp?: boolean;
}

// Where each document's properties end, so typing a query reads them once.
const bodies = new WeakMap<Text, number>();
function bodyStart(doc: Text): number {
  let at = bodies.get(doc);
  if (at === undefined)
    bodies.set(doc, (at = Math.max(0, frontmatterEnd(doc.toString()))));
  return at;
}

// Not in the note's properties: they're folded away, and replacing a word
// there would change its tags or title without you seeing it.
const inBody = (_: string, state: EditorState, from: number) =>
  from >= bodyStart(state.doc);

export function findQuery(terms: FindTerms): SearchQuery {
  return new SearchQuery({
    ...terms,
    // Typed as it reads: a \n is only a line break in a regular expression.
    literal: !terms.regexp,
    test: inBody,
  });
}

/** Past this many the count says "9999+". */
const MOST = 9999;

export function matches(
  state: EditorState,
  query: SearchQuery,
): { from: number; to: number }[] {
  const found: { from: number; to: number }[] = [];
  if (!query.valid) return found;
  const cursor = query.getCursor(state);
  for (
    let next = cursor.next();
    !next.done && found.length <= MOST;
    next = cursor.next()
  )
    found.push({ from: next.value.from, to: next.value.to });
  return found;
}

const touch = () =>
  typeof matchMedia !== 'undefined' && matchMedia('(pointer: coarse)').matches;

// What was last looked for, so opening the box again brings it back.
const terms = new WeakMap<EditorView, Required<FindTerms>>();
const panels = new WeakMap<EditorView, FindPanel>();

type Flag = 'caseSensitive' | 'wholeWord' | 'regexp';
const FLAGS: { flag: Flag; text: string; label: string; code: string }[] = [
  { flag: 'caseSensitive', text: 'Aa', label: 'Match case', code: 'KeyC' },
  { flag: 'wholeWord', text: 'ab', label: 'Whole word', code: 'KeyW' },
  { flag: 'regexp', text: '.*', label: 'Regular expression', code: 'KeyR' },
];

class FindPanel implements Panel {
  readonly top = true;
  readonly dom = document.createElement('div');
  private readonly terms: Required<FindTerms>;
  private readonly field = this.input('Find', 'search');
  private readonly swap = this.input('Replace', 'done');
  private readonly count = document.createElement('span');
  private readonly more = this.button('chevron', '', () =>
    this.expand(!this.expanded, true),
  );
  private readonly flags = FLAGS.map(({ flag, text, label, code }) => {
    const b = this.button('', `${label} (${isMac ? '⌥' : 'Alt+'}${code[3]})`);
    b.className = `cm-find-flag cm-find-${flag}`;
    b.textContent = text;
    b.addEventListener('click', () => this.toggle(flag));
    return b;
  });
  private readonly steps = [
    this.button('up', 'Previous match (Shift+Enter)', () =>
      findPrevious(this.view),
    ),
    this.button('down', 'Next match (Enter)', () => findNext(this.view)),
  ];
  private readonly one = this.button('', 'Replace (Enter)', () =>
    replaceNext(this.view),
  );
  private readonly all = this.button('', `Replace all (${mod}Enter)`, () =>
    this.replaceAll(),
  );
  private expanded = false;
  private found: { from: number; to: number }[] = [];
  /** Where you were when you started: typing finds the first match after. */
  private origin = 0;
  private typing = false;
  private stop = () => {};

  constructor(private readonly view: EditorView) {
    this.terms = terms.get(view) ?? {
      search: '',
      replace: '',
      caseSensitive: false,
      wholeWord: false,
      regexp: false,
    };
    terms.set(view, this.terms);
    panels.set(view, this);

    this.dom.className = 'cm-find';
    this.dom.setAttribute('role', 'search');
    this.dom.setAttribute('aria-label', 'Find in this note');
    this.more.classList.add('cm-find-more');
    this.field.classList.add('cm-find-field');
    this.field.setAttribute('main-field', 'true');
    this.swap.classList.add('cm-find-swap');
    this.count.className = 'cm-find-count';
    this.count.setAttribute('role', 'status');
    this.one.textContent = 'Replace';
    this.all.textContent = 'All';
    this.one.className = this.all.className = 'cm-find-do';

    const options = document.createElement('div');
    options.className = 'cm-find-flags';
    options.append(...this.flags);
    const steps = document.createElement('div');
    steps.className = 'cm-find-steps';
    steps.append(
      ...this.steps,
      this.button('close', 'Close (Esc)', () => closeFind(view)),
    );
    const actions = document.createElement('div');
    actions.className = 'cm-find-actions';
    actions.append(this.one, this.all);
    this.dom.append(
      this.more,
      this.field,
      options,
      this.count,
      steps,
      this.swap,
      actions,
    );

    this.field.value = this.terms.search;
    this.swap.value = this.terms.replace;
    this.field.addEventListener('input', () => {
      this.terms.search = this.field.value;
      this.commit(true);
    });
    this.swap.addEventListener('input', () => {
      this.terms.replace = this.swap.value;
      this.commit(false);
    });
    this.dom.addEventListener('keydown', (event) => this.key(event));
    this.expand(false);
  }

  private input(label: string, enter: string) {
    const el = document.createElement('input');
    el.type = 'text';
    el.placeholder = label;
    el.setAttribute('aria-label', label);
    el.autocomplete = 'off';
    el.autocapitalize = 'none';
    el.spellcheck = false;
    el.enterKeyHint = enter;
    return el;
  }

  private button(name: string, label: string, press?: () => void) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'cm-find-button';
    b.setAttribute('aria-label', label);
    b.title = label;
    if (name) b.append(icon(name));
    // Keep the cursor, and a phone's keyboard, in the box.
    b.addEventListener('mousedown', (event) => event.preventDefault());
    if (press) b.addEventListener('click', press);
    return b;
  }

  mount() {
    // iOS slides the page under the keyboard and takes what's fixed to its
    // top along; keep the box in sight.
    const seen = window.visualViewport;
    if (seen) {
      const place = () =>
        this.dom.style.setProperty('--find-slide', `${seen.offsetTop}px`);
      seen.addEventListener('resize', place);
      seen.addEventListener('scroll', place);
      place();
      this.stop = () => {
        seen.removeEventListener('resize', place);
        seen.removeEventListener('scroll', place);
      };
    }
    for (const tell of this.view.state.facet(onToggle)) tell(true);
  }

  destroy() {
    this.stop();
    panels.delete(this.view);
    for (const tell of this.view.state.facet(onToggle)) tell(false);
  }

  /** Opened, or asked for again: look for what's selected, if anything. */
  start(replace: boolean) {
    const { main } = this.view.state.selection;
    const picked = this.view.state.sliceDoc(main.from, main.to);
    this.origin = main.from;
    if (replace) this.expand(true);
    const seeded = picked && picked.length <= 200 && !/[\r\n]/.test(picked);
    if (seeded && !this.dom.contains(document.activeElement)) {
      this.terms.search = this.terms.regexp
        ? picked.replace(/[\\^$.*+?()[\]{}|]/g, '\\$&')
        : picked;
      this.field.value = this.terms.search;
    }
    this.commit(false);
    const to = replace && this.field.value ? this.swap : this.field;
    to.focus({ preventScroll: true });
    to.select();
  }

  private expand(open: boolean, focus = false) {
    this.expanded = open;
    this.dom.classList.toggle('expanded', open);
    this.more.setAttribute('aria-expanded', String(open));
    const readonly = this.view.state.readOnly;
    this.dom.classList.toggle('readonly', readonly);
    const label = readonly ? 'Search options' : 'Replace and search options';
    this.more.setAttribute('aria-label', label);
    this.more.title = label;
    if (focus) (open && !readonly ? this.swap : this.field).focus();
  }

  private toggle(flag: Flag) {
    this.terms[flag] = !this.terms[flag];
    this.commit(true);
  }

  /** Search for what the box says now. `go`: and move to the first match. */
  private commit(go: boolean) {
    this.view.dispatch({
      effects: setSearchQuery.of(findQuery(this.terms)),
    });
    if (!go || !this.found.length) return;
    const first =
      this.found.find((match) => match.from >= this.origin) ?? this.found[0];
    this.typing = true;
    this.view.dispatch({
      selection: { anchor: first.from, head: first.to },
      userEvent: 'select.search',
    });
    this.typing = false;
    this.view.dispatch({
      effects: scrollToMatch(this.view.state.selection.main, this.view),
    });
  }

  private replaceAll() {
    const many = this.found.length;
    if (replaceAll(this.view)) this.count.textContent = `${many} replaced`;
  }

  private key(event: KeyboardEvent) {
    if (event.isComposing) return;
    const flag = event.altKey && FLAGS.find(({ code }) => code === event.code);
    if (flag && !event.ctrlKey && !event.metaKey) this.toggle(flag.flag);
    else if (event.key === 'Enter' && event.target === this.field)
      (event.shiftKey ? findPrevious : findNext)(this.view);
    else if (event.key === 'Enter' && event.target === this.swap) {
      if (event.ctrlKey || event.metaKey) this.replaceAll();
      else replaceNext(this.view);
    } else return;
    event.preventDefault();
  }

  update(update: ViewUpdate) {
    const changed = update.transactions.some((tr) =>
      tr.effects.some((effect) => effect.is(setSearchQuery)),
    );
    if (update.startState.readOnly !== update.state.readOnly)
      this.expand(this.expanded);
    if (update.docChanged) this.origin = update.changes.mapPos(this.origin);
    if (changed || update.docChanged) this.look();
    else if (update.selectionSet) {
      // Moved to another match: typing more carries on from there.
      if (!this.typing) this.origin = update.state.selection.main.from;
      this.say();
    }
  }

  private look() {
    const query = findQuery(this.terms);
    this.found = matches(this.view.state, query);
    const bad = !!this.terms.search && !query.valid;
    this.field.setAttribute('aria-invalid', String(bad));
    FLAGS.forEach(({ flag }, i) =>
      this.flags[i].setAttribute('aria-pressed', String(this.terms[flag])),
    );
    for (const b of [...this.steps, this.one, this.all])
      b.disabled = !this.found.length;
    this.say(bad);
  }

  private say(bad = this.field.getAttribute('aria-invalid') === 'true') {
    const { main } = this.view.state.selection;
    const at = this.found.findIndex(
      (match) => match.from === main.from && match.to === main.to,
    );
    const many = this.found.length;
    const total = many > MOST ? `${MOST}+` : String(many);
    this.count.classList.toggle('none', !!this.terms.search && !many);
    this.count.textContent = !this.terms.search
      ? ''
      : bad
        ? 'Not valid'
        : !many
          ? 'No results'
          : at < 0
            ? `${total} found`
            : `${at + 1} of ${total}`;
  }
}

// Move the page only for a match you can't see: then to the middle, clear of
// the box above and a phone's keyboard below.
function scrollToMatch(range: SelectionRange, view: EditorView) {
  const at = view.coordsAtPos(range.from);
  const top = panels.get(view)?.dom.getBoundingClientRect().bottom ?? 0;
  const seen = window.visualViewport;
  const bottom = seen ? seen.offsetTop + seen.height : window.innerHeight;
  const visible = at && at.top > top && at.bottom < bottom - 24;
  return EditorView.scrollIntoView(range, {
    y: visible ? 'nearest' : 'center',
  });
}

/** Open the box, or go back to it. `replace`: with Replace showing. */
export function openFind(view: EditorView, replace = false): void {
  if (!searchPanelOpen(view.state)) openSearchPanel(view);
  panels.get(view)?.start(replace && !view.state.readOnly);
}

/** Close the box, back to the match you were on. False if it wasn't open. */
export function closeFind(view: EditorView): boolean {
  const panel = panels.get(view);
  if (!panel || !searchPanelOpen(view.state)) return false;
  // On a phone the keyboard goes with the box, so you can read.
  const active = document.activeElement;
  if (touch() && active instanceof HTMLElement && panel.dom.contains(active))
    active.blur();
  return closeSearchPanel(view);
}

export type FindKey = 'find' | 'replace' | 'next' | 'previous' | 'close';

/** What a key asks for: VS Code's keys, on a Mac and off it. */
export function findKey(
  event: Pick<
    KeyboardEvent,
    'key' | 'code' | 'ctrlKey' | 'metaKey' | 'altKey' | 'shiftKey'
  >,
  mac: boolean,
): FindKey | null {
  const key = event.key.toLowerCase();
  const held = mac ? event.metaKey : event.ctrlKey;
  const other = mac ? event.ctrlKey : event.metaKey;
  if (other) return null;
  if (!held && !event.altKey) {
    if (key === 'f3') return event.shiftKey ? 'previous' : 'next';
    return key === 'escape' && !event.shiftKey ? 'close' : null;
  }
  if (!held) return null;
  // Option changes what a Mac's key types (⌥F is ƒ), so go by the key itself.
  if (event.altKey) return mac && event.code === 'KeyF' ? 'replace' : null;
  if (key === 'g') return event.shiftKey ? 'previous' : 'next';
  if (event.shiftKey) return null;
  if (key === 'f') return 'find';
  return key === 'h' && !mac ? 'replace' : null;
}

// The keys work anywhere on the page, not only with the cursor in the note:
// a note you're reading, or can only read, has no cursor in it.
const keys = ViewPlugin.fromClass(
  class {
    constructor(readonly view: EditorView) {
      document.addEventListener('keydown', this.press);
    }
    press = (event: KeyboardEvent) => {
      const { view } = this;
      if (event.defaultPrevented || event.isComposing) return;
      const asked = findKey(event, isMac);
      if (!asked || !view.dom.getClientRects().length) return;
      // A sheet or a menu over the note has the keys.
      if (document.querySelector('dialog[open], dialog:popover-open')) return;
      const open = searchPanelOpen(view.state);
      if (asked === 'close') {
        const from = event.target as Node | null;
        const ours = from === document.body || view.dom.contains(from);
        if (!open || !ours) return;
        closeFind(view);
      } else if (asked === 'find' || asked === 'replace')
        openFind(view, asked === 'replace');
      else if (!open) openFind(view);
      else (asked === 'next' ? findNext : findPrevious)(view);
      event.preventDefault();
      event.stopPropagation();
    };
    destroy() {
      document.removeEventListener('keydown', this.press);
    }
  },
);

/** Find and replace, for a host to add. It opens on its keys, or `openFind`. */
export function findReplace(options: FindOptions = {}): Extension {
  return [
    search({
      top: true,
      createPanel: (view) => new FindPanel(view),
      scrollToMatch,
    }),
    keys,
    options.onToggle ? onToggle.of(options.onToggle) : [],
  ];
}
