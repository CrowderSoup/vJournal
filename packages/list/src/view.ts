// A list on screen, the same in the web app and the native app: sections of
// items, each with a round box to tick, its text to tap and change in place,
// a press-and-hold to drag it somewhere else, and a sheet of the rest (its
// note, its section, removing it). A section's name is tapped to change it
// too, and its ⋯ moves or removes it. "Add a section" is under the items, and
// the add box under that.
//
// The view changes its own copy of the list straight away (format.ts, so as
// the server would) and tells the host what it did. The host keeps it: the
// web app sends the ops to the server, the native app saves the new text.
// The view never touches the network or the disk. Styles are in
// @vjournal/theme (components.css), under the class names used here.

import {
  applyOp,
  clone,
  itemsFromInput,
  ListFormatError,
  sections as sectionsOf,
  type Item,
  type ListDoc,
  type Op,
} from './format';

export interface NoteInfo {
  // The note's first words, or '' for an empty note.
  snippet: string;
}

export interface ListHost {
  // Keep a change. `ops` are what was done, as the server takes them, and
  // `next` the list after them. An item that has no ID yet has id ''. Throw
  // or reject, with a message for the person, and the view puts the list
  // back as it was.
  apply(ops: Op[], next: ListDoc): void | Promise<void>;
  // Open the item's note. When it has none, make one, and call
  // link(name) with the [[name]] the item should link to, if the view is
  // the one to record it (the native app); the server records its own.
  openNote?(item: Item, link: (name: string) => void): void | Promise<void>;
  // The item's note as it shows under the item, or null when it can't be
  // opened (it isn't there, or this person can't read it).
  noteInfo?(item: Item): NoteInfo | null | Promise<NoteInfo | null>;
}

export interface ListOptions {
  readonly?: boolean;
  // Where the add box goes. By default, after the items.
  addBar?: HTMLElement;
  // true (the native app): an item without an ID yet can be changed like any
  // other, as the host saves the whole list. false (the web app): it waits
  // for the server to give it one, as ops name items by ID.
  localIds?: boolean;
}

export interface ListView {
  // The list as the host has it now: someone else's edit, the server's
  // answer, the file read again. Held while the person is in the middle of
  // something, and applied when they're done.
  update(doc: ListDoc, options?: { readonly?: boolean }): void;
  destroy(): void;
}

// A temporary ID for an item that has none yet. Not a valid ^id, so it
// can't be mistaken for one.
const TEMP = '~';
const isTemp = (id: string) => id.startsWith(TEMP);
// "New section…" in a list of sections. A name can't have a line break.
const NEW = '\n';
const HOLD_MS = 420;
const SLOP_PX = 8;

export function mountList(
  root: HTMLElement,
  initial: ListDoc,
  host: ListHost,
  options: ListOptions = {},
): ListView {
  let readonly = Boolean(options.readonly);
  const localIds = options.localIds ?? false;
  let tempCount = 0;
  // working: what's on screen. incoming: the host's newer list, held while
  // the person is busy.
  let working = withTempIds(clone(initial), null);
  let incoming: ListDoc | null = null;
  let pending = 0;
  let editing: string | null = null;
  // The section whose name is being typed: null for one being made.
  let naming: { section: string | null } | null = null;
  /** Keep the name being typed, as leaving its box does. */
  let keepName: (() => void) | null = null;
  let dragging = false;
  let sheet: HTMLDialogElement | null = null;
  let addSection = '';
  const notes = new Map<string, NoteInfo | null | 'loading'>();

  root.classList.add('list-view');
  const body = el('div', 'list-body');
  const problem = el('p', 'error list-error');
  problem.setAttribute('role', 'alert');
  const bar = options.addBar ?? el('div', 'list-add');
  root.replaceChildren(problem, body);
  if (!options.addBar) root.append(bar);

  function withTempIds(doc: ListDoc, previous: ListDoc | null): ListDoc {
    // Keep a temporary ID across the host's echo of the list, so the same
    // item keeps its place in the DOM (focus, a drag in progress).
    const old = previous ? previous.items.filter((i) => isTemp(i.id)) : [];
    let n = 0;
    for (const item of doc.items) {
      if (item.id) continue;
      const before = old[n++];
      item.id =
        before && before.text === item.text ? before.id : TEMP + ++tempCount;
    }
    return doc;
  }

  function exported(doc: ListDoc): ListDoc {
    const out = clone(doc);
    for (const item of out.items) if (isTemp(item.id)) item.id = '';
    return out;
  }

  const busy = () =>
    Boolean(editing || naming || dragging || sheet || pending || holdTimer);

  function adopt() {
    if (!incoming || busy()) return;
    working = incoming;
    incoming = null;
    render();
  }

  /** Make a change: on screen now, then the host's to keep. */
  function commit(ops: Op[]) {
    // Built on the host's latest list when nothing of ours is in flight, so
    // an edit someone else made meanwhile isn't undone by this one.
    const base = incoming && !pending ? incoming : working;
    if (!pending) incoming = null;
    const before = working;
    const next = clone(base);
    try {
      for (const op of ops) applyOp(next, op, { newId: () => '' });
    } catch (cause) {
      show(message(cause));
      render();
      return;
    }
    working = withTempIds(next, base);
    show('');
    render();
    if (!localIds) ops = ops.filter((op) => !('id' in op) || !isTemp(op.id));
    pending++;
    let result: void | Promise<void>;
    try {
      result = host.apply(ops, exported(working));
    } catch (cause) {
      failed(cause);
      return;
    }
    if (result && typeof result.then === 'function')
      result.then(settled, failed);
    else settled();

    function settled() {
      pending--;
      adopt();
    }
    function failed(cause: unknown) {
      pending--;
      working = before;
      show(message(cause));
      render();
      adopt();
    }
  }

  function show(text: string) {
    problem.textContent = text;
    problem.hidden = !text;
    // It's above the items, which may be a long way up.
    if (text) problem.scrollIntoView({ block: 'center' });
  }

  // --- drawing ----------------------------------------------------------

  function render() {
    // Put the focus back where it was: on the same item's same control.
    const active = document.activeElement as HTMLElement | null;
    const focusKey = active?.closest<HTMLElement>('[data-key]')?.dataset.key;
    const focusRole = active?.dataset.role;
    const inBar = active ? bar.contains(active) : false;

    const sections = sectionsOf(working);
    const groups: [string | null, Item[]][] = [
      [null, working.items.filter((i) => i.section === null)],
      ...sections.map((name): [string, Item[]] => [
        name,
        working.items.filter((i) => i.section === name),
      ]),
    ];
    const shown = groups.filter(
      ([name, items]) => name !== null || items.length,
    );
    const out: Node[] = [];
    shown.forEach(([name, items]) => {
      const group = el('div', 'group');
      group.dataset.section = name ?? '';
      if (name !== null) group.append(sectionHead(name));
      const ul = el('ul', 'plain card items');
      for (const item of items) ul.append(row(item));
      group.append(ul);
      out.push(group);
    });
    if (!shown.length)
      out.push(
        el(
          'p',
          'empty',
          readonly
            ? 'Nothing on this list yet.'
            : 'Nothing on this list yet. Add the first item below.',
        ),
      );
    if (naming && naming.section === null) {
      const group = el('div', 'group');
      const head = el('div', 'group-head');
      head.append(nameBox(null));
      group.append(head);
      out.push(group);
    }
    const done = working.items.filter((i) => i.checked).length;
    const foot = el('div', 'list-foot');
    if (!readonly) {
      const fresh = icon('button', 'btn quiet', 'plus', 'Add a section');
      fresh.dataset.action = 'new-section';
      foot.append(fresh);
      out.push(foot);
    }
    if (!readonly && done) {
      const clear = icon(
        'button',
        'btn quiet',
        'sweep',
        `Clear ${done} checked`,
      );
      clear.dataset.action = 'clear';
      foot.append(clear);
    }
    body.replaceChildren(...out);
    drawBar(sections, inBar ? active : null);

    if (focusKey && focusRole) {
      const again = body.querySelector<HTMLElement>(
        `[data-key="${CSS.escape(focusKey)}"] [data-role="${focusRole}"]`,
      );
      again?.focus({ preventScroll: true });
    }
  }

  const sectionKey = (name: string) => `section:${name}`;

  function sectionHead(name: string): HTMLElement {
    const head = el('div', 'group-head');
    head.dataset.key = sectionKey(name);
    if (naming?.section === name) {
      head.append(nameBox(name));
      return head;
    }
    const label = el('span', 'label', name);
    head.append(label);
    if (readonly) return head;
    label.dataset.role = 'text';
    label.tabIndex = 0;
    label.setAttribute('role', 'button');
    label.setAttribute('aria-label', `Rename section ${name}`);
    label.title = 'Rename';
    const add = icon('button', 'add-here', 'plus');
    add.setAttribute('aria-label', `Add to ${name}`);
    add.title = `Add to ${name}`;
    add.dataset.addTo = name;
    const more = icon('button', 'add-here section-more', 'more-h');
    more.dataset.role = 'more';
    more.setAttribute('aria-label', `More for section ${name}`);
    more.setAttribute('aria-haspopup', 'dialog');
    head.append(add, more);
    return head;
  }

  /** The box a section's name is typed in, in its heading's place. */
  function nameBox(section: string | null): HTMLInputElement {
    const box = el('input', 'section-edit');
    box.type = 'text';
    box.value = section ?? '';
    box.maxLength = 100;
    box.placeholder = 'Section name, like Produce';
    box.autocomplete = 'off';
    box.enterKeyHint = 'done';
    box.setAttribute(
      'aria-label',
      section === null ? 'New section' : 'Section name',
    );
    let done = false;
    const finish = (keep: boolean, entered = false) => {
      if (done) return;
      done = true;
      naming = null;
      keepName = null;
      const name = box.value.split(/\s+/).filter(Boolean).join(' ');
      const change = keep && name && name !== section;
      if (section === null && change) {
        // Made, or there already: either way it's where items go next.
        addSection = name;
        if (sectionsOf(working).includes(name)) {
          render();
          adopt();
        } else commit([{ op: 'add_section', section: name }]);
        // On to its first item, unless they tapped somewhere else.
        if (entered) addTo(name);
      } else if (section !== null && change) {
        const taken = sectionsOf(working).includes(name);
        if (addSection === section && !taken) addSection = name;
        commit([{ op: 'rename_section', section, name }]);
        if (entered) focusIn(sectionKey(taken ? section : name), 'text');
      } else {
        render();
        adopt();
        if (section !== null) focusIn(sectionKey(section), 'text');
      }
    };
    box.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && !event.isComposing) {
        event.preventDefault();
        finish(true, true);
      } else if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        finish(false);
      }
    });
    box.addEventListener('blur', () => finish(true));
    keepName = () => finish(true);
    return box;
  }

  function startNaming(section: string | null) {
    if (readonly) return;
    keepName?.();
    naming = { section };
    render();
    const box = body.querySelector<HTMLInputElement>('.section-edit');
    box?.focus({ preventScroll: true });
    box?.select();
    box?.scrollIntoView({ block: 'center' });
  }

  function focusIn(key: string, role: string) {
    body
      .querySelector<HTMLElement>(
        `[data-key="${CSS.escape(key)}"] [data-role="${role}"]`,
      )
      ?.focus({ preventScroll: true });
  }

  /** What's typed next goes in this section. */
  function addTo(name: string) {
    addSection = name;
    const picker = bar.querySelector<HTMLLabelElement>('.add-to');
    const select = picker?.querySelector('select');
    if (select) select.value = name;
    picker?.classList.add('picked');
    setTimeout(() => picker?.classList.remove('picked'), 900);
    bar.querySelector<HTMLTextAreaElement>('textarea[name=text]')?.focus();
  }

  function row(item: Item): HTMLLIElement {
    const li = el('li', 'item');
    li.dataset.key = item.id;
    li.classList.toggle('checked', item.checked);
    const waiting = !localIds && isTemp(item.id);
    li.classList.toggle('pending', waiting);
    const check = el('button', 'item-check');
    check.type = 'button';
    check.dataset.role = 'check';
    check.setAttribute('role', 'checkbox');
    check.setAttribute('aria-checked', String(item.checked));
    check.setAttribute('aria-label', item.text);
    check.disabled = readonly || waiting;
    check.append(el('span', 'box'));
    li.append(check);

    if (editing === item.id) li.append(editor(item));
    else {
      const text = el('span', 'text', item.text);
      text.dataset.role = 'text';
      if (!readonly && !waiting) {
        text.tabIndex = 0;
        text.setAttribute('role', 'button');
        text.setAttribute('aria-label', `Change ${item.text}`);
      }
      li.append(text);
    }
    if (!readonly && !waiting) {
      const more = icon('button', 'item-more', 'more-h');
      more.dataset.role = 'more';
      more.setAttribute('aria-label', `More for ${item.text}`);
      more.setAttribute('aria-haspopup', 'dialog');
      li.append(more);
    }
    const note = noteLine(item);
    if (note) {
      li.classList.add('has-note');
      li.append(note);
    }
    return li;
  }

  function noteLine(item: Item): HTMLElement | null {
    if (!item.note || !host.noteInfo) return null;
    const key = `${item.id}\n${item.note}`;
    let info = notes.get(key);
    if (info === undefined) {
      const found = host.noteInfo(item);
      if (found && typeof (found as Promise<unknown>).then === 'function') {
        notes.set(key, 'loading');
        (found as Promise<NoteInfo | null>).then(
          (value) => {
            notes.set(key, value);
            refreshNote(item.id);
          },
          () => notes.set(key, null),
        );
        return null;
      }
      info = found as NoteInfo | null;
      notes.set(key, info);
    }
    if (!info || info === 'loading') return null;
    const link = icon('button', 'item-note', 'note');
    link.dataset.role = 'note';
    link.setAttribute('aria-label', `Note: ${item.note}`);
    link.append(el('span', '', info.snippet || 'Empty note'));
    return link;
  }

  function refreshNote(id: string) {
    const li = body.querySelector<HTMLLIElement>(
      `li[data-key="${CSS.escape(id)}"]`,
    );
    const item = working.items.find((i) => i.id === id);
    if (!li || !item || li.querySelector('.item-note')) return;
    const note = noteLine(item);
    if (note) {
      li.classList.add('has-note');
      li.append(note);
    }
  }

  function editor(item: Item): HTMLTextAreaElement {
    const box = el('textarea', 'item-edit');
    box.value = item.text;
    box.rows = 1;
    box.maxLength = 500;
    box.enterKeyHint = 'done';
    box.dataset.role = 'edit';
    box.setAttribute('aria-label', 'Item text');
    let done = false;
    const finish = (keep: boolean) => {
      if (done) return;
      done = true;
      editing = null;
      // The box wraps, so a line break can only be a slip.
      const text = box.value.split(/\s+/).filter(Boolean).join(' ');
      if (keep && text && text !== item.text)
        commit([{ op: 'rename', id: item.id, text }]);
      else {
        render();
        adopt();
      }
      body
        .querySelector<HTMLElement>(
          `[data-key="${CSS.escape(item.id)}"] [data-role="text"]`,
        )
        ?.focus({ preventScroll: true });
    };
    box.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        finish(true);
      } else if (event.key === 'Escape') {
        event.preventDefault();
        finish(false);
      }
    });
    box.addEventListener('blur', () => finish(true));
    box.addEventListener('input', () => fit(box));
    return box;
  }

  function startEdit(id: string) {
    if (readonly) return;
    editing = id;
    render();
    const box = body.querySelector<HTMLTextAreaElement>(
      `[data-key="${CSS.escape(id)}"] textarea.item-edit`,
    );
    if (box) {
      fit(box);
      box.focus();
      box.setSelectionRange(box.value.length, box.value.length);
    }
  }

  function drawBar(sections: string[], active: HTMLElement | null) {
    if (readonly) {
      bar.replaceChildren();
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    let form = bar.querySelector<HTMLFormElement>('form.add-form');
    if (!form) {
      form = el('form', 'add-form');
      const line = el('div', 'add-line');
      const text = el('textarea');
      text.name = 'text';
      text.rows = 1;
      text.placeholder = 'Add an item';
      text.autocomplete = 'off';
      text.enterKeyHint = 'done';
      text.setAttribute('aria-label', 'New item');
      text.addEventListener('input', () => fit(text));
      const go = icon('button', '', 'plus');
      go.type = 'submit';
      go.setAttribute('aria-label', 'Add');
      line.append(text, go);
      form.append(line);
      form.addEventListener('submit', (event) => {
        event.preventDefault();
        add();
      });
      text.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
          event.preventDefault();
          add();
        }
      });
      bar.replaceChildren(form);
    }
    // The section picker shows once the list has sections.
    let picker = form.querySelector<HTMLLabelElement>('.add-to');
    if (!sections.length) {
      picker?.remove();
      addSection = '';
    } else {
      if (!picker) {
        picker = el('label', 'add-to');
        picker.append(el('span', '', 'Add to'), el('select'));
        const select = picker.querySelector('select')!;
        select.setAttribute('aria-label', 'Section');
        select.addEventListener('change', () => {
          if (select.value !== NEW) {
            addSection = select.value;
            return;
          }
          select.value = addSection;
          startNaming(null);
        });
        form.prepend(picker);
      }
      const select = picker.querySelector('select')!;
      if (!sections.includes(addSection)) addSection = '';
      const wanted = ['', ...sections, NEW];
      const have = [...select.options].map((o) => o.value);
      if (wanted.join('\n') !== have.join('\n'))
        select.replaceChildren(
          new Option('No section', ''),
          ...sections.map((name) => new Option(name, name)),
          new Option('New section…', NEW),
        );
      select.value = addSection;
    }
    if (active && !bar.contains(active)) active.focus();
  }

  function add() {
    const text = bar.querySelector<HTMLTextAreaElement>('textarea[name=text]');
    if (!text) return;
    const lines = itemsFromInput(text.value);
    if (!lines.length) return;
    const section = addSection || null;
    // Keep the section: adding several dairy items shouldn't mean picking
    // Dairy each time.
    text.value = '';
    fit(text);
    commit(lines.map((line) => ({ op: 'add', text: line, section })));
    text.focus();
  }

  // --- the sheet of the rest --------------------------------------------

  function openSheet(item: Item) {
    const dialog = el('dialog', 'sheet item-sheet');
    dialog.setAttribute('aria-label', item.text);
    dialog.append(el('p', 'sheet-title', item.text));

    if (host.openNote) {
      const noteRow = el('div', 'item-sheet-row');
      const open = icon(
        'button',
        'btn quiet',
        'note',
        item.note ? 'Open note' : 'Add a note',
      );
      open.addEventListener('click', () => {
        close();
        openNote(item);
      });
      noteRow.append(open);
      if (item.note) {
        const unlink = el('button', 'btn quiet', 'Unlink');
        unlink.type = 'button';
        unlink.title = 'The note itself stays where it is';
        unlink.addEventListener('click', () => {
          close();
          commit([{ op: 'set_note', id: item.id, note: null }]);
        });
        noteRow.append(unlink);
      }
      dialog.append(noteRow);
    }

    const peers = working.items.filter((i) => i.section === item.section);
    const at = peers.indexOf(item);
    const order = el('div', 'item-sheet-row');
    const up = icon('button', 'btn quiet', 'up', 'Move up');
    up.disabled = at <= 0;
    up.addEventListener('click', () => {
      close();
      commit([
        { op: 'move', id: item.id, section: item.section, position: at - 1 },
      ]);
    });
    const down = icon('button', 'btn quiet', 'down', 'Move down');
    down.disabled = at >= peers.length - 1;
    down.addEventListener('click', () => {
      close();
      commit([
        { op: 'move', id: item.id, section: item.section, position: at + 1 },
      ]);
    });
    order.append(up, down);
    // Alone in its section, it has nowhere to go up or down to.
    if (peers.length > 1) dialog.append(order);

    const move = el('form', 'item-sheet-move');
    move.append(el('span', 'label', 'Section'));
    const line = el('div', 'item-sheet-row');
    const select = el('select');
    select.setAttribute('aria-label', 'Section');
    select.append(new Option('No section', ''));
    for (const name of sectionsOf(working))
      select.append(new Option(name, name));
    select.append(new Option('New section…', NEW));
    select.value = item.section ?? '';
    const fresh = el('input');
    fresh.type = 'text';
    fresh.placeholder = 'Section name';
    fresh.maxLength = 100;
    fresh.hidden = true;
    fresh.setAttribute('aria-label', 'New section');
    select.addEventListener('change', () => {
      fresh.hidden = select.value !== NEW;
      if (!fresh.hidden) fresh.focus();
    });
    line.append(select);
    const go = icon('button', 'btn quiet', 'move', 'Move');
    go.type = 'submit';
    move.append(line, fresh, go);
    move.addEventListener('submit', (event) => {
      event.preventDefault();
      const isNew = select.value === NEW;
      const section = (isNew ? fresh.value.trim() : select.value) || null;
      if (isNew && !section) {
        fresh.focus();
        return;
      }
      close();
      if (section !== item.section)
        commit([{ op: 'move', id: item.id, section }]);
    });
    dialog.append(move);

    const remove = icon('button', 'btn danger', 'trash', 'Remove item');
    remove.addEventListener('click', () => {
      close();
      commit([{ op: 'remove', id: item.id }]);
    });
    dialog.append(remove);

    present(dialog, item.id);

    function close() {
      if (dialog.open) dialog.close();
    }
  }

  function openSectionSheet(name: string) {
    const all = sectionsOf(working);
    const at = all.indexOf(name);
    const count = working.items.filter((i) => i.section === name).length;
    const dialog = el('dialog', 'sheet item-sheet');
    dialog.setAttribute('aria-label', name);
    dialog.append(el('p', 'sheet-title', name));
    const act = (button: HTMLButtonElement, then: () => void) => {
      button.addEventListener('click', () => {
        dialog.close();
        then();
      });
      return button;
    };
    dialog.append(
      act(icon('button', 'btn quiet', 'edit', 'Rename'), () =>
        startNaming(name),
      ),
    );
    if (all.length > 1) {
      const order = el('div', 'item-sheet-row');
      const to = (position: number) => () =>
        commit([{ op: 'move_section', section: name, position }]);
      const up = act(icon('button', 'btn quiet', 'up', 'Move up'), to(at - 1));
      up.disabled = at <= 0;
      const down = act(
        icon('button', 'btn quiet', 'down', 'Move down'),
        to(at + 1),
      );
      down.disabled = at >= all.length - 1;
      order.append(up, down);
      dialog.append(order);
    }
    dialog.append(
      act(icon('button', 'btn danger', 'trash', 'Remove section'), () => {
        if (addSection === name) addSection = '';
        commit([{ op: 'remove_section', section: name }]);
      }),
    );
    if (count)
      dialog.append(
        el(
          'p',
          'muted sheet-hint',
          count === 1
            ? 'Its item stays on the list, in no section.'
            : `Its ${count} items stay on the list, in no section.`,
        ),
      );
    present(dialog, sectionKey(name));
  }

  /** Show a sheet. When it closes, the focus goes back to the ⋯ it's from. */
  function present(dialog: HTMLDialogElement, key: string) {
    sheet = dialog;
    // A tap on the backdrop closes it, as the sheets elsewhere do.
    dialog.addEventListener('click', (event) => {
      if (event.target !== dialog) return;
      const box = dialog.getBoundingClientRect();
      const inside =
        event.clientX >= box.left &&
        event.clientX <= box.right &&
        event.clientY >= box.top &&
        event.clientY <= box.bottom;
      if (!inside) dialog.close();
    });
    dialog.addEventListener('close', () => {
      dialog.remove();
      if (sheet === dialog) sheet = null;
      // Unless what it did has put it somewhere, like a name to type.
      if (!naming) focusIn(key, 'more');
      adopt();
    });
    document.body.append(dialog);
    dialog.showModal();
    // Not the first field: on a phone that would bring up the keyboard.
    dialog.querySelector('button')?.focus();
  }

  function openNote(item: Item) {
    if (!host.openNote) return;
    const id = item.id;
    void Promise.resolve(
      host.openNote(item, (name) =>
        commit([{ op: 'set_note', id, note: name }]),
      ),
    ).catch((cause) => show(message(cause)));
  }

  // --- pointers: tap, hold and drag -------------------------------------

  let holdTimer: ReturnType<typeof setTimeout> | null = null;
  let press: {
    id: string;
    li: HTMLLIElement;
    pointer: number;
    x: number;
    y: number;
    onText: boolean;
  } | null = null;
  let drag: {
    li: HTMLLIElement;
    grab: number;
    from: { section: string | null; position: number };
    scroller: HTMLElement | Window;
    y: number;
    frame: number;
  } | null = null;

  function onPointerDown(event: PointerEvent) {
    if (readonly || event.button !== 0 || dragging) return;
    const target = event.target as HTMLElement;
    const li = target.closest<HTMLLIElement>('li.item');
    if (!li || li.classList.contains('pending')) return;
    if (target.closest('button.item-check, .item-more, .item-note, textarea'))
      return;
    press = {
      id: li.dataset.key!,
      li,
      pointer: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      onText: Boolean(target.closest('.text')),
    };
    holdTimer = setTimeout(() => {
      holdTimer = null;
      if (press) beginDrag(press.li, press.y, press.pointer);
    }, HOLD_MS);
  }

  function cancelPress() {
    if (holdTimer) clearTimeout(holdTimer);
    holdTimer = null;
    press = null;
  }

  function onPointerMove(event: PointerEvent) {
    if (drag) {
      event.preventDefault();
      drag.y = event.clientY;
      follow();
      return;
    }
    if (!press || event.pointerId !== press.pointer) return;
    if (
      Math.abs(event.clientX - press.x) > SLOP_PX ||
      Math.abs(event.clientY - press.y) > SLOP_PX
    ) {
      // Moving before the hold is a scroll, not a drag.
      cancelPress();
      adopt();
    }
  }

  function onPointerUp(event: PointerEvent) {
    if (drag) {
      endDrag();
      return;
    }
    if (!press || event.pointerId !== press.pointer) return;
    const { id, onText } = press;
    cancelPress();
    if (onText) startEdit(id);
    else adopt();
  }

  function onPointerCancel() {
    if (drag) endDrag();
    cancelPress();
    adopt();
  }

  function position(li: HTMLLIElement) {
    const group = li.closest<HTMLElement>('.group')!;
    const name = group.dataset.section!;
    const peers = [...group.querySelectorAll('li.item')];
    return {
      section: name === '' ? null : name,
      position: peers.indexOf(li),
    };
  }

  function beginDrag(li: HTMLLIElement, y: number, pointer: number) {
    press = null;
    dragging = true;
    const box = li.getBoundingClientRect();
    drag = {
      li,
      grab: y - box.top,
      from: position(li),
      scroller: scrollParent(root),
      y,
      frame: 0,
    };
    root.classList.add('sorting');
    li.classList.add('dragging');
    try {
      li.setPointerCapture(pointer);
    } catch {
      // The pointer may already be gone; the drag ends on pointerup anyway.
    }
    navigator.vibrate?.(10);
    const scroll = () => {
      if (!drag) return;
      const edge = 64;
      const view =
        drag.scroller instanceof Window
          ? { top: 0, bottom: window.innerHeight }
          : drag.scroller.getBoundingClientRect();
      const speed =
        drag.y < view.top + edge
          ? -Math.ceil((view.top + edge - drag.y) / 6)
          : drag.y > view.bottom - edge
            ? Math.ceil((drag.y - (view.bottom - edge)) / 6)
            : 0;
      if (speed) {
        drag.scroller.scrollBy(0, speed);
        follow();
      }
      drag.frame = requestAnimationFrame(scroll);
    };
    drag.frame = requestAnimationFrame(scroll);
    follow();
  }

  /** Put the dragged item where the pointer is, among the others. */
  function follow() {
    if (!drag) return;
    const { li } = drag;
    const y = drag.y - drag.grab + li.offsetHeight / 2;
    const others = [...body.querySelectorAll<HTMLLIElement>('li.item')].filter(
      (other) => other !== li,
    );
    let before: HTMLLIElement | null = null;
    let after: HTMLLIElement | null = null;
    for (const other of others) {
      const box = other.getBoundingClientRect();
      if (y < box.top + box.height / 2) {
        before = other;
        break;
      }
      after = other;
    }
    // Between two sections, it joins the one it's nearer to the end of.
    if (before && after && before.parentElement !== after.parentElement) {
      const below = before.getBoundingClientRect().top;
      const above = after.getBoundingClientRect().bottom;
      if (y - above < below - y) before = null;
      else after = null;
    }
    // A section with nothing in it has no items to go among.
    const empty = [...body.querySelectorAll<HTMLElement>('ul.items')].find(
      (ul) => {
        if (ul.querySelector('li.item:not(.dragging)')) return false;
        const box = ul.getBoundingClientRect();
        return y >= box.top - 24 && y <= box.bottom;
      },
    );
    if (empty) {
      if (li.parentElement !== empty) empty.append(li);
    } else if (before && before.previousElementSibling !== li)
      before.parentElement!.insertBefore(li, before);
    else if (!before && after && after.nextElementSibling !== li)
      after.parentElement!.insertBefore(li, after.nextElementSibling);
    li.style.transform = '';
    const natural = li.getBoundingClientRect().top;
    li.style.transform = `translateY(${drag.y - drag.grab - natural}px)`;
  }

  function endDrag() {
    if (!drag) return;
    const { li, from, frame } = drag;
    cancelAnimationFrame(frame);
    const to = position(li);
    drag = null;
    dragging = false;
    root.classList.remove('sorting');
    li.classList.remove('dragging');
    li.style.transform = '';
    const id = li.dataset.key!;
    if (to.section === from.section && to.position === from.position) {
      render();
      adopt();
      return;
    }
    commit([{ op: 'move', id, section: to.section, position: to.position }]);
  }

  // A held finger mustn't scroll the page, select the text or bring up the
  // phone's menu while it's dragging an item.
  function onTouchMove(event: TouchEvent) {
    if (drag || holdTimer) {
      if (drag) event.preventDefault();
    }
  }
  function onContextMenu(event: Event) {
    if (drag || holdTimer || press) event.preventDefault();
  }

  // --- clicks and keys --------------------------------------------------

  function onClick(event: MouseEvent) {
    const target = event.target as HTMLElement;
    const li = target.closest<HTMLLIElement>('li.item');
    const item = li
      ? working.items.find((i) => i.id === li.dataset.key)
      : undefined;
    const section =
      target.closest<HTMLElement>('.group')?.dataset.section || undefined;
    if (target.closest('button.item-check') && item && !readonly) {
      navigator.vibrate?.(8);
      commit([{ op: item.checked ? 'uncheck' : 'check', id: item.id }]);
    } else if (target.closest('.item-more') && item) openSheet(item);
    else if (target.closest('.item-note') && item) openNote(item);
    else if (target.closest('[data-action="clear"]'))
      commit([{ op: 'clear_checked' }]);
    else if (target.closest<HTMLElement>('[data-add-to]'))
      addTo(target.closest<HTMLElement>('[data-add-to]')!.dataset.addTo!);
    else if (target.closest('[data-action="new-section"]')) startNaming(null);
    else if (section !== undefined && target.closest('.section-more'))
      openSectionSheet(section);
    else if (section !== undefined && target.closest('.group-head .label'))
      startNaming(section);
    // Nothing in it yet: a tap where the items would be is to add one.
    else if (section !== undefined && !readonly && target.matches('ul:empty'))
      addTo(section);
  }

  function onKeyDown(event: KeyboardEvent) {
    const target = event.target as HTMLElement;
    if (
      (event.key === 'Enter' || event.key === ' ') &&
      target.matches('.text[role=button]')
    ) {
      event.preventDefault();
      const key = target.closest<HTMLElement>('[data-key]')?.dataset.key;
      if (key) startEdit(key);
    } else if (
      (event.key === 'Enter' || event.key === ' ') &&
      target.matches('.group-head .label')
    ) {
      event.preventDefault();
      startNaming(target.closest<HTMLElement>('.group')!.dataset.section!);
    }
  }

  // Leaving a name's box redraws the list, which would take the button away
  // from under the tap: the button keeps the name itself (startNaming).
  function onMouseDown(event: MouseEvent) {
    if ((event.target as HTMLElement).closest('[data-action="new-section"]'))
      event.preventDefault();
  }

  body.addEventListener('mousedown', onMouseDown);
  body.addEventListener('pointerdown', onPointerDown);
  body.addEventListener('pointermove', onPointerMove);
  body.addEventListener('pointerup', onPointerUp);
  body.addEventListener('pointercancel', onPointerCancel);
  body.addEventListener('touchmove', onTouchMove, { passive: false });
  body.addEventListener('contextmenu', onContextMenu);
  body.addEventListener('click', onClick);
  body.addEventListener('keydown', onKeyDown);

  show('');
  render();
  // An empty list (one just made, most often) is opened to add to it, so
  // start in the add box instead of making the person find it first.
  if (!readonly && !working.items.length && !working.sections.length) {
    bar
      .querySelector<HTMLTextAreaElement>('textarea[name=text]')
      ?.focus({ preventScroll: true });
  }

  return {
    update(doc, next) {
      if (next && next.readonly !== undefined && next.readonly !== readonly) {
        readonly = next.readonly;
        if (readonly) editing = naming = null;
        incoming = null;
        working = withTempIds(clone(doc), working);
        render();
        return;
      }
      incoming = withTempIds(clone(doc), working);
      adopt();
    },
    destroy() {
      cancelPress();
      if (drag) cancelAnimationFrame(drag.frame);
      sheet?.close();
      body.removeEventListener('mousedown', onMouseDown);
      body.removeEventListener('pointerdown', onPointerDown);
      body.removeEventListener('pointermove', onPointerMove);
      body.removeEventListener('pointerup', onPointerUp);
      body.removeEventListener('pointercancel', onPointerCancel);
      body.removeEventListener('touchmove', onTouchMove);
      body.removeEventListener('contextmenu', onContextMenu);
      body.removeEventListener('click', onClick);
      body.removeEventListener('keydown', onKeyDown);
      root.classList.remove('list-view', 'sorting');
      root.replaceChildren();
      if (options.addBar) options.addBar.replaceChildren();
    },
  };
}

function message(cause: unknown): string {
  if (cause instanceof ListFormatError) return capitalise(cause.message);
  if (cause instanceof Error && cause.message) return cause.message;
  return "That didn't work. Try again.";
}

function capitalise(text: string) {
  return text.charAt(0).toUpperCase() + text.slice(1) + '.';
}

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className = '',
  text = '',
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  if (node instanceof HTMLButtonElement) node.type = 'button';
  return node;
}

const SVG = 'http://www.w3.org/2000/svg';

/** An element with one of the shared icons (#i-name, @vjournal/theme), then
 * its words, if any. */
function icon<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className: string,
  name: string,
  words = '',
): HTMLElementTagNameMap[K] {
  const node = el(tag, className);
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('class', 'i');
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(SVG, 'use');
  use.setAttribute('href', `#i-${name}`);
  svg.append(use);
  node.append(svg);
  if (words) node.append(words);
  return node;
}

// A textarea grows with its text: CSS does it where field-sizing works.
const FITS =
  typeof CSS !== 'undefined' && CSS.supports?.('field-sizing', 'content');
function fit(box: HTMLTextAreaElement) {
  if (FITS) return;
  box.style.height = 'auto';
  if (box.scrollHeight)
    box.style.height = `${box.scrollHeight + box.offsetHeight - box.clientHeight}px`;
}

function scrollParent(node: HTMLElement): HTMLElement | Window {
  for (let at = node.parentElement; at; at = at.parentElement) {
    const { overflowY } = getComputedStyle(at);
    if (
      (overflowY === 'auto' || overflowY === 'scroll') &&
      at.scrollHeight > at.clientHeight
    )
      return at;
  }
  return window;
}
