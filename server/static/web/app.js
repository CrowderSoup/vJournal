// vJournal's page behaviour. Every page works without it: links are links,
// forms post, sheets are <details>. This makes it feel like an app.

// --- one-line text that wraps --------------------------------------------------
// A list item is one line in the file, but a long one is unreadable in a
// one-line field on a phone. textarea[data-oneline] wraps and grows to fit,
// and Enter saves instead of starting a new line. In the add box a pasted
// list keeps its lines: the server adds one item per line.
(() => {
  const fits = window.CSS?.supports?.("field-sizing", "content");
  window.vjournalFit = (box) => {
    if (fits || !box) return;
    box.style.height = "auto";
    if (box.scrollHeight) box.style.height = `${box.scrollHeight + box.offsetHeight - box.clientHeight}px`;
  };
  const isBreak = (type) => type === "insertLineBreak" || type === "insertParagraph";
  const oneline = (target) => target?.matches?.("textarea[data-oneline]") ? target : null;

  document.addEventListener("beforeinput", (event) => {
    const box = oneline(event.target);
    if (!box || !isBreak(event.inputType)) return;
    event.preventDefault();
    if (!event.isComposing) box.form?.requestSubmit();
  });
  document.addEventListener("input", (event) => {
    const box = oneline(event.target);
    if (!box) return;
    if (box.value.includes("\n")) {
      const pasted = event.inputType === "insertFromPaste" || event.inputType === "insertFromDrop";
      if (!(pasted && box.dataset.oneline === "add")) {
        // A keyboard that slipped a line break past beforeinput meant Enter.
        const caret = box.selectionStart;
        box.value = box.value.replace(/\s*\n\s*/g, pasted ? " " : "");
        box.setSelectionRange(Math.min(caret, box.value.length), Math.min(caret, box.value.length));
        if (!pasted) box.form?.requestSubmit();
      }
    }
    window.vjournalFit(box);
  });
  // Desktop browsers without beforeinput on textareas still send keydown.
  document.addEventListener("keydown", (event) => {
    const box = oneline(event.target);
    if (!box || event.key !== "Enter" || event.isComposing || event.defaultPrevented) return;
    event.preventDefault();
    box.form?.requestSubmit();
  });
})();

// --- the frame: drawer, sheets, back, keyboard, "/" ----------------------------
(() => {
  const root = document.documentElement;
  root.classList.add("js");
  const sidebar = document.getElementById("sidebar");

  const openDrawer = () => {
    root.classList.add("drawer-open");
    if (!sidebar) return;
    // Open at the top, or centred on the list or note you're on.
    const current = sidebar.querySelector(".nav-group [aria-current=page]");
    if (current) current.scrollIntoView({ block: "center" }); else sidebar.scrollTop = 0;
    sidebar.querySelector("[data-drawer-close]")?.focus({ preventScroll: true });
  };
  const closeDrawer = () => root.classList.remove("drawer-open");

  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-drawer-open]");
    if (opener && sidebar) { event.preventDefault(); openDrawer(); return; }
    if (event.target.closest("[data-drawer-close]")) { event.preventDefault(); closeDrawer(); return; }
    // The drawer's tabs switch in place. Without JavaScript they're links.
    const tab = event.target.closest("[data-drawer-tab]");
    if (tab && sidebar) {
      event.preventDefault();
      for (const other of sidebar.querySelectorAll("[data-drawer-tab]")) {
        const on = other === tab;
        other.setAttribute("aria-selected", String(on));
        const panel = document.getElementById(other.getAttribute("aria-controls"));
        if (panel) panel.hidden = !on;
      }
      return;
    }

    // Back: go back if we came from here, otherwise follow the link (a fresh tab).
    const back = event.target.closest("[data-back]");
    if (back && history.length > 1 && document.referrer) {
      try {
        if (new URL(document.referrer).origin === location.origin) { event.preventDefault(); history.back(); return; }
      } catch (_) { /* fall through to the link */ }
    }

    // A link inside a sheet (the outline) closes the sheet as it goes.
    const inSheet = event.target.closest("[data-close-sheet]");
    if (inSheet) inSheet.closest("details")?.removeAttribute("open");
  });

  // One sheet at a time.
  document.addEventListener("toggle", (event) => {
    const sheet = event.target;
    if (!sheet.matches?.("details.sheet") || !sheet.open) return;
    document.querySelectorAll("details.sheet[open]").forEach((other) => { if (other !== sheet) other.open = false; });
    // Only a field that asked for it. The note sheet's path box must not take
    // the cursor: typing there, then Enter, moves the note.
    const field = sheet.querySelector(".sheet-panel [data-autofocus]");
    sheet.querySelectorAll("textarea[data-oneline]").forEach(window.vjournalFit);
    if (field && !matchMedia("(pointer: coarse)").matches) {
      field.focus();
      if (field.matches("textarea")) field.setSelectionRange(field.value.length, field.value.length);
    }
  }, true);

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      const open = document.querySelector("details.sheet[open]");
      if (open) { open.open = false; open.querySelector("summary")?.focus(); return; }
      if (root.classList.contains("drawer-open")) closeDrawer();
      return;
    }
    // "/" jumps to search, unless you're typing.
    if (event.key === "/" && !event.metaKey && !event.ctrlKey && !event.altKey) {
      const typing = event.target.closest?.("input, textarea, select, [contenteditable]");
      if (typing) return;
      const box = document.querySelector("[data-live-search] input[name=q], .hero input[name=q]");
      event.preventDefault();
      if (box) { box.focus(); box.select(); } else { location.href = "/search/"; }
    }
  });

  // Typing on a phone: the floating bar would sit on the keyboard, so hide it.
  const typingField = (el) => el && el.matches?.("input[type=text], input[type=search], textarea");
  document.addEventListener("focusin", (event) => { if (typingField(event.target)) root.classList.add("kb"); });
  document.addEventListener("focusout", (event) => {
    // focusout fires before the next focusin. Moving from one field to
    // another must not flash the bar back in between.
    if (typingField(event.target) && !typingField(event.relatedTarget)) root.classList.remove("kb");
  });

  if ("serviceWorker" in navigator && location.protocol === "https:") {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
})();

// --- the New page: land in the form the link asked for -------------------------
// The page leads with a note. "New list" and "Make a folder" point at #list
// and #folder. A phone doesn't get the keyboard until the field is tapped.
(() => {
  const ids = ["note", "list", "folder"];
  if (!ids.every((id) => document.getElementById(id))) return;
  const hash = location.hash.slice(1);
  const which = ids.includes(hash) ? hash : "note";
  if (matchMedia("(pointer: coarse)").matches) return;
  document.getElementById(which)?.querySelector("input[type=text]")?.focus();
})();

// --- search as you type ---------------------------------------------------------
(() => {
  const form = document.querySelector("form[data-live-search]");
  const results = document.getElementById("results");
  if (!form || !results) return;
  const input = form.querySelector("input[name=q]");
  let timer, controller;

  const sort = document.querySelector("[data-sort]");
  const tagPicker = document.querySelector(".chip.pick select");

  async function run() {
    // Leave defaults (an empty value) out of the address.
    const params = new URLSearchParams([...new FormData(form)].filter(([key, value]) => key === "q" || value));
    if (sort) sort.hidden = !input.value.trim();
    tagPicker?.parentElement.classList.toggle("on", !!tagPicker.value);
    const url = `${form.action}?${params}`;
    controller?.abort();
    controller = new AbortController();
    try {
      const resp = await fetch(url, { headers: { "X-Requested-With": "fetch" }, credentials: "same-origin", signal: controller.signal });
      if (!resp.ok) return;
      const data = await resp.json();
      results.innerHTML = data.html;
      history.replaceState(null, "", url);
      const q = input.value.trim();
      document.title = `${q ? `${q} · ` : ""}Search · vJournal`;
    } catch (err) {
      if (err.name !== "AbortError") console.warn("search failed", err);
    }
  }

  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(run, 140); });
  // The filters sit outside the form (form="search-form") and apply at once.
  for (const field of form.elements) {
    if (field !== input && field.type !== "hidden") field.addEventListener("change", () => { clearTimeout(timer); run(); });
  }
  form.addEventListener("submit", (event) => { event.preventDefault(); clearTimeout(timer); run(); input.blur(); });
  // Put the cursor at the end of a query carried over from another page.
  if (input.value && document.activeElement === input) input.setSelectionRange(input.value.length, input.value.length);
})();

// --- a list: background edits, swapped-in items -----------------------------------
// Forms marked data-op post in the background and the re-rendered items are
// swapped in, so tapping an item doesn't reload the page. Without this script
// every form still works as a normal post.
(() => {
  const items = document.getElementById("items");
  if (!items) return;
  const title = document.querySelector("[data-title]");
  const addForm = document.querySelector("form[data-add]");

  function apply(data) {
    items.innerHTML = data.html;
    items.dataset.revision = data.revision;
    if (title && data.title) { title.textContent = data.title; document.title = `${data.title} · vJournal`; }
    if (data.title) {
      document.querySelectorAll("form[data-autosave] input[name=title]").forEach((field) => { field.defaultValue = data.title; field.value = data.title; });
      document.querySelectorAll(".sheet-title").forEach((el) => { if (!el.closest("#items")) el.textContent = data.title; });
    }
    if (addForm && data.sections) syncSections(data.sections);
  }

  // The add bar only has a section picker once a list has sections. Creating
  // the first one (from an item's Move) has to grow that picker in place.
  function syncSections(sections) {
    if (!addForm) return;
    let select = addForm.querySelector("select[name=section]");
    if (!sections.length) { addForm.querySelector(".add-to")?.remove(); return; }
    if (!select) {
      const label = document.createElement("label");
      label.className = "add-to";
      label.append(Object.assign(document.createElement("span"), { textContent: "Add to" }));
      select = document.createElement("select");
      select.name = "section";
      select.setAttribute("aria-label", "Section");
      label.append(select);
      addForm.querySelector(".add-line")?.before(label);
    }
    const current = select.value;
    select.replaceChildren(new Option("No section", ""), ...sections.map((s) => new Option(s, s)));
    select.value = sections.includes(current) ? current : "";
  }

  // Don't let a background refresh wipe an open item editor, or land an
  // older response on top of a newer one.
  let held = false;
  const bump = (delta) => {
    const next = Math.max(0, (Number(items.dataset.pending) || 0) + delta);
    if (next) items.dataset.pending = String(next);
    else delete items.dataset.pending;
  };
  const shouldHold = () => {
    if (items.dataset.pending) return true;
    if (items.querySelector("details.sheet[open]")) return true;
    const active = document.activeElement;
    return Boolean(active && items.contains(active) && active.matches("input, textarea, select"));
  };

  function flash(message) {
    let box = document.querySelector(".messages");
    if (!box) {
      box = document.createElement("div");
      box.className = "messages";
      box.setAttribute("role", "status");
      document.querySelector(".page-head")?.after(box);
    }
    const p = document.createElement("p"); p.className = "error"; p.textContent = message;
    box.replaceChildren(p);
  }

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!form.matches("form[data-op]")) return;
    event.preventDefault();
    if (form.classList.contains("busy")) return;
    bump(1);

    // Tick it straight away; the server's answer replaces this a moment later.
    const toggled = form.matches("form.toggle") && form.closest(".item");
    if (toggled) {
      toggled.classList.toggle("checked");
      navigator.vibrate?.(8);
    }
    form.classList.add("busy");
    try {
      const resp = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        headers: { "X-Requested-With": "fetch" },
        credentials: "same-origin",
      });
      const data = await resp.json().catch(() => null);
      if (!resp.ok || !data) {
        if (toggled) toggled.classList.toggle("checked");
        flash((data && data.error) || "That didn't work. Try again.");
        return;
      }
      apply(data);
      if (form === addForm) {
        // Keep the section: adding several dairy items shouldn't mean picking Dairy each time.
        const text = form.querySelector("[name=text]");
        text.value = "";
        window.vjournalFit(text);
        text.focus();
      }
    } catch (err) {
      form.submit(); // offline or the fetch failed: fall back to a normal post
    } finally {
      form.classList.remove("busy");
      bump(-1);
      if (held) setTimeout(release, 0);
    }
  });

  // For live updates: fetch the current items when someone else edits.
  window.vjournalRefresh = async () => {
    if (shouldHold()) { held = true; return 0; }
    held = false;
    const resp = await fetch(items.dataset.itemsUrl, { headers: { "X-Requested-With": "fetch" }, credentials: "same-origin" });
    if (!resp.ok) return resp.status;
    const data = await resp.json();
    if (Number(data.revision) < Number(items.dataset.revision) || shouldHold()) {
      if (shouldHold()) held = true;
      return resp.status;
    }
    apply(data);
    return resp.status;
  };

  // "+" on a section: the add bar, pointed at that section.
  items.addEventListener("click", (event) => {
    const button = event.target.closest("[data-add-to]");
    if (!button || !addForm) return;
    const select = addForm.querySelector("select[name=section]");
    const label = select?.closest(".add-to");
    if (select && [...select.options].some((o) => o.value === button.dataset.addTo)) {
      select.value = button.dataset.addTo;
      label?.classList.add("picked");
      setTimeout(() => label?.classList.remove("picked"), 900);
    }
    addForm.querySelector("[name=text]")?.focus();
  });

  function release() {
    if (held && !shouldHold()) window.vjournalRefresh();
  }
  // A name changed in a sheet saves when the sheet closes, as Enter does:
  // there's no Save to forget.
  const saveChanged = (sheet) => {
    sheet.querySelectorAll("form[data-autosave]").forEach((form) => {
      const field = form.querySelector("textarea, input[type=text]");
      if (field && field.value.trim() && field.value !== field.defaultValue && !form.classList.contains("busy")) form.requestSubmit();
    });
  };
  document.addEventListener("toggle", (event) => {
    if (!event.target.matches?.("details.sheet") || event.target.open) return;
    saveChanged(event.target);
    release();
  }, true);
  // Leaving with a sheet still open saves what's in it too.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") document.querySelectorAll("details.sheet[open]").forEach(saveChanged);
  });
  items.addEventListener("focusout", () => setTimeout(release, 0));
})();

// --- live updates: when someone else changes the list, fetch the new items ---------
(() => {
  const items = document.getElementById("items");
  const badge = document.querySelector("[data-live]");
  if (!items || !items.dataset.eventsUrl || !window.EventSource) return;
  const label = badge?.querySelector("[data-live-text]");

  // connecting --open/revision--> live --error--> reconnecting --open/revision--> live
  // connecting/reconnecting --error, given up--> closed --tab visible again--> connecting
  // any --gone--> gone, for good: access was taken away, so stop asking.
  const states = {
    connecting: null, // the badge stays as it was until there's news
    live: { badge: "live", text: "Live" },
    reconnecting: { badge: "offline", text: "Reconnecting…" },
    closed: { badge: "offline", text: "Reconnecting…" },
    gone: { badge: "offline", text: "You no longer have access" },
  };
  let state = "connecting";
  let source;

  const enter = (next) => {
    if (state === "gone") return;
    state = next;
    const shown = states[next];
    if (!badge || !shown) return;
    badge.hidden = false;
    badge.dataset.state = shown.badge;
    if (label) label.textContent = shown.text;
  };

  function connect() {
    enter("connecting");
    source = new EventSource(items.dataset.eventsUrl);
    source.addEventListener("open", () => enter("live"));
    source.addEventListener("revision", (event) => {
      enter("live");
      if (Number(event.data) > Number(items.dataset.revision)) window.vjournalRefresh();
    });
    source.addEventListener("gone", () => {
      source.close();
      enter("gone");
    });
    // EventSource reconnects on its own; just say so while it does. CLOSED
    // means it gave up (a 404, say): only coming back to the tab retries.
    source.addEventListener("error", () => {
      if (source.readyState === EventSource.CLOSED) enter("closed");
      else if (source.readyState !== EventSource.OPEN) enter("reconnecting");
    });
  }

  connect();
  // Phones suspend background tabs. Coming back, catch up straight away.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || state === "gone") return;
    // A suspended tab's stream can be closed without an error event.
    if (state === "closed" || source.readyState === EventSource.CLOSED) connect();
    window.vjournalRefresh();
  });
})();

// --- keep the add bar above the on-screen keyboard -------------------------------
// Android Chrome shrinks the layout for the keyboard (interactive-widget=
// resizes-content in base.html), but iOS Safari only shrinks the visual
// viewport and leaves fixed elements behind the keyboard, so lift the bar by
// however much is covered.
(() => {
  const bar = document.querySelector(".add-bar");
  const vv = window.visualViewport;
  if (!bar) return;
  // The bar grows with a long item and with the section line. Keep the
  // list's bottom padding in step so the last item can scroll clear of it.
  if (window.ResizeObserver) {
    new ResizeObserver(() => document.documentElement.style.setProperty("--add-h", `${bar.offsetHeight}px`)).observe(bar);
  }
  if (!vv) return;
  const fixed = () => getComputedStyle(bar).position === "fixed";
  const place = () => {
    if (!fixed()) { bar.style.transform = ""; return; }
    const covered = Math.max(0, window.innerHeight - vv.height - vv.offsetTop);
    bar.style.transform = covered ? `translateY(-${covered}px)` : "";
    bar.classList.toggle("keyboard", covered > 0);
  };
  vv.addEventListener("resize", place);
  vv.addEventListener("scroll", place);
  place();
})();

// --- editing a note ------------------------------------------------------------
// The note page is the editor, as in the native app: the server renders the
// note, and this mounts the live editor over it (form[data-inline]), read-only
// for readers. The note saves itself as you write (a pause, leaving the page,
// the phone hiding it), and the bar says Saving… or Saved where Save was. Without this script the page is the rendered note, and Edit is a
// textarea that posts, at /edit. A direct visit to /edit (a new tab, or a
// conflict) still works that way, and a save replaces that history entry with
// the note. editor.js draws the markdown as you type. The textarea stays in
// the form and is what gets saved.
let editorLoader = null;
function loadEditor(src) {
  if (window.vjournalEditor) return Promise.resolve(window.vjournalEditor);
  if (!editorLoader) {
    editorLoader = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = src;
      script.onload = () => (window.vjournalEditor ? resolve(window.vjournalEditor) : reject(new Error("editor")));
      script.onerror = () => reject(new Error("editor"));
      document.head.appendChild(script);
    });
  }
  return editorLoader;
}

(() => {
  const main = document.getElementById("main");
  let controller = null;
  // What the page is showing:
  //   viewing --Edit--> opening --editor arrives--> editing --Cancel--> viewing
  //   opening --fetch fails--> (follows the link to /edit)
  //   editing --conflict or invalid--> editing (the server's editor, re-mounted)
  //   editing --saved--> (the note reloads)
  // A direct visit to /edit is standalone: there's no note to go back to, so
  // Cancel follows its link. body.editing is set exactly when not viewing or opening.
  let mode = document.querySelector("body.editing form[data-editor]")
    ? "standalone"
    : document.querySelector("form[data-inline]") ? "inline" : "viewing";
  const enter = (next) => {
    mode = next;
    document.body.classList.toggle("editing", next === "editing" || next === "standalone");
  };
  // The note, as it was before Edit; only kept while editing.
  let savedView = null;
  let savedTitle = "";
  let savedScroll = 0;

  function closeInPlace() {
    if (mode !== "editing" || !main) return false;
    const html = savedView;
    const title = savedTitle;
    const scroll = savedScroll;
    savedView = null;
    controller?.abort();
    controller = null;
    main.innerHTML = html;
    enter("viewing");
    if (title) document.title = title;
    window.scrollTo(0, scroll);
    return true;
  }

  function mountEditor(form) {
    if (!form) return;
    controller?.abort();
    controller = new AbortController();
    const { signal } = controller;
    const text = form.querySelector("[data-text]");
    const preview = document.querySelector("[data-preview]");
    const tabs = document.querySelector("[data-tabs]");
    const draftNote = document.querySelector("[data-draft-note]");
    const key = `vjournal:draft:${form.dataset.editor}`;
    let revision = form.dataset.revision;
    let serverText = text.value;
    const inline = form.hasAttribute("data-inline");
    const readonly = form.hasAttribute("data-readonly");
    const saveButton = inline ? document.querySelector("[data-save]") : null;
    const conflict = form.hasAttribute("data-conflict");
    const baseInput = form.querySelector("[name=base_revision]");
    const draftText = draftNote?.querySelector("[data-draft-text]");
    const noteUrl = form.dataset.noteUrl;
    let submitting = false;
    let live = null;
    const norm = (value) => (value || "").replace(/\r\n/g, "\n");
    // On a conflict, what's saved is their version. Everywhere else it's the
    // text the editor opened with.
    const savedText = () => conflict ? (document.querySelector("[data-theirs]")?.textContent ?? serverText) : serverText;

    // Swap the rendered note for the live editor once it has mounted.
    const showEditor = () => {
      if (!inline) return;
      form.hidden = false;
      document.querySelector("[data-rendered]")?.setAttribute("hidden", "");
      // The note opens with its title as a heading: don't show it twice.
      document.querySelector("[data-title-in-text]")?.setAttribute("hidden", "");
      document.querySelector("[data-edit]")?.setAttribute("hidden", "");
      if (saveButton) saveButton.hidden = false;
    };
    if (readonly) {
      loadEditor(form.dataset.editorScript).then((api) => {
        if (signal.aborted) return;
        try { live = api.mount(text, { readonly: true, inline: true }); } catch (_) { return; }
        showEditor();
        live.placeEnd(); // off the title, which would show its #
      }).catch(() => {});
      signal.addEventListener("abort", () => { live?.destroy(); live = null; });
      return;
    }

    const store = {
      get() { try { return JSON.parse(localStorage.getItem(key) || "null"); } catch (_) { return null; } },
      set(value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* private mode: no drafts */ } },
      clear() { try { localStorage.removeItem(key); } catch (_) { /* nothing to clear */ } },
    };

    const remember = () => {
      if (norm(text.value) === norm(savedText())) { store.clear(); return; }
      store.set({ revision: baseInput?.value || revision, text: text.value });
    };

    // A killed tab must not lose what was typed. A draft from an older
    // revision is brought back too, and saving it asks you to compare first
    // instead of quietly replacing the note.
    const draft = store.get();
    if (conflict) {
      remember();
    } else if (draft && norm(draft.text) !== norm(serverText)) {
      text.value = draft.text;
      if (String(draft.revision) !== String(revision) && baseInput) {
        baseInput.value = draft.revision;
        if (draftText) draftText.textContent = "Brought back what you hadn't saved. This note changed since then, so saving will ask you to compare first.";
      }
      if (draftNote) draftNote.hidden = false;
    } else if (draft) {
      store.clear();
    }
    let timer;
    const flush = () => { clearTimeout(timer); remember(); };
    let saving = false;
    // The last save couldn't reach the server: say so, and retry on a tap,
    // the next change, or the connection coming back.
    let failed = false;
    let autosave;
    const isDirty = () => norm(text.value) !== norm(serverText) || String(baseInput?.value) !== String(revision);
    // Saving… or Saved, as in the native app; Not saved · Retry after a failure.
    const showDirty = () => {
      if (!saveButton) return;
      const dirty = isDirty();
      saveButton.classList.toggle("failed", failed && !saving);
      saveButton.disabled = !(failed && !saving);
      saveButton.textContent = saving || (dirty && !failed) ? "Saving…" : failed ? "Not saved · Retry" : "Saved";
    };
    // On the note page, a change saves itself after a pause in the typing.
    const scheduleSave = (delay = 900) => {
      if (!inline) return;
      clearTimeout(autosave);
      autosave = setTimeout(() => { if (isDirty()) send({}); }, delay);
    };
    saveButton?.addEventListener("click", (event) => {
      event.preventDefault();
      failed = false;
      send({});
    }, { signal });
    window.addEventListener("online", () => { if (failed) { failed = false; send({}); } }, { signal });
    document.querySelector("[data-discard-draft]")?.addEventListener("click", () => {
      text.value = serverText;
      live?.setValue(serverText);
      if (baseInput) baseInput.value = revision;
      store.clear();
      draftNote.hidden = true;
      showDirty();
      if (live) live.focusEnd(); else text.focus();
    }, { signal });
    document.querySelector("[data-keep-theirs]")?.addEventListener("click", (event) => {
      text.value = savedText();
      store.clear();
      submitting = true;
      event.preventDefault();
      location.replace(event.currentTarget.href);
    }, { signal });
    document.querySelector("[data-cancel]")?.addEventListener("click", (event) => {
      event.preventDefault();
      flush();
      if (closeInPlace()) return;
      submitting = true;
      location.replace(event.currentTarget.href);
    }, { signal });
    text.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(remember, 400);
      failed = false;
      showDirty();
      scheduleSave();
    }, { signal });
    // A phone can kill a hidden tab before the pauses above have run: keep
    // the draft, and send the note on its way (keepalive outlives the page).
    const leaving = () => {
      flush();
      if (inline && isDirty() && !saving) send({ keepalive: text.value.length < 60000 });
    };
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") leaving(); }, { signal });
    window.addEventListener("pagehide", leaving, { signal });

    const showSavedNote = () => {
      submitting = true;
      // Same history entry. /edit becomes the note; the note page just reloads.
      location.replace(noteUrl || location.pathname);
    };
    let again = false;
    async function send({ keepalive = false }) {
      clearTimeout(autosave);
      if (inline && saving) { again = true; return; }
      submitting = true;
      live?.flush();
      flush();
      saving = true;
      showDirty();
      // What this save sends; typing meanwhile is saved by the next one.
      const sent = text.value;
      let resp;
      try {
        resp = await fetch(form.action, {
          method: "POST",
          body: new FormData(form),
          headers: { "X-Requested-With": "fetch" },
          credentials: "same-origin",
          redirect: "manual",
          keepalive,
          signal: keepalive ? undefined : signal,
        });
      } catch (err) {
        if (err.name === "AbortError") return;
        submitting = false;
        saving = false;
        if (inline) {
          // The draft is kept in this browser; say so and try again later.
          failed = true;
          again = false;
          showDirty();
          return;
        }
        form.submit(); // the request never landed; a normal post still works
        return;
      }
      saving = false;
      if (resp.status === 204 && inline && resp.headers.get("X-Revision")) {
        // Saved: keep editing, from the revision the server now holds.
        submitting = false;
        failed = false;
        revision = resp.headers.get("X-Revision");
        form.dataset.revision = revision;
        if (baseInput) baseInput.value = revision;
        serverText = sent;
        if (norm(text.value) === norm(sent)) store.clear();
        else remember();
        if (draftNote) draftNote.hidden = true;
        showDirty();
        if (again || isDirty()) { again = false; scheduleSave(0); }
        return;
      }
      if (resp.status === 204) { showSavedNote(); return; }
      if ((resp.status === 409 || resp.status === 400) && main) {
        const html = await resp.text();
        if (html.includes("data-editor")) {
          submitting = false;
          main.innerHTML = html;
          // From the note page: compare on the editor page's terms. Cancel
          // then reloads the note.
          enter(mode === "inline" ? "standalone" : mode); // refresh body.editing
          const title = main.querySelector("[data-editor-title]")?.getAttribute("data-editor-title");
          if (title) document.title = title;
          window.scrollTo(0, 0);
          mountEditor(main.querySelector("form[data-editor]"));
          return;
        }
      }
      if (inline && resp.status >= 500) {
        submitting = false;
        failed = true;
        showDirty();
        return;
      }
      // Login expired, or something else we don't swap in place.
      showSavedNote();
    }
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      send({});
    }, { signal });
    window.addEventListener("beforeunload", (event) => {
      flush();
      const unsaved = !submitting && norm(text.value) !== norm(savedText());
      if (unsaved || window.vjournalUploading > 0) { event.preventDefault(); event.returnValue = ""; }
    }, { signal });
    document.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        if (inline) { failed = false; send({}); } else form.requestSubmit();
      }
    }, { signal });

    // Conflict: start over from their version, keeping yours one undo away.
    const useTheirs = document.querySelector("[data-use-theirs]");
    if (useTheirs) {
      useTheirs.hidden = false;
      useTheirs.addEventListener("click", () => {
        const theirs = document.querySelector("[data-theirs]").textContent;
        if (live) live.setValue(theirs);
        else {
          text.focus();
          text.select();
          document.execCommand?.("insertText", false, theirs) || (text.value = theirs);
        }
        clearTimeout(timer);
        store.clear();
        if (draftNote) draftNote.hidden = true;
        if (live) live.focusEnd();
      }, { signal });
    }

    // Desktop: start typing where a journal entry goes, at the end. On a
    // phone, don't throw the keyboard up until they tap. Wait for the live
    // editor so the keyboard doesn't open on the textarea and then move.
    const coarse = matchMedia("(pointer: coarse)").matches;
    // The note page opens to read: the cursor goes in on a tap, or straight
    // away for a note just made (?edit=1).
    const wantsFocus = !inline || new URLSearchParams(location.search).get("edit") === "1";
    const focusWriting = () => {
      if (signal.aborted) return;
      showEditor();
      showDirty();
      // Off the title, which would show its # while the cursor is in it.
      if (!wantsFocus) { live?.placeEnd(); return; }
      if (coarse) {
        live?.placeEnd();
        return;
      }
      if (live) live.focusEnd();
      else {
        text.focus({ preventScroll: true });
        text.setSelectionRange(text.value.length, text.value.length);
      }
    };
    if (form.dataset.editorScript) {
      loadEditor(form.dataset.editorScript).then((api) => {
        if (signal.aborted) return;
        try { live = api.mount(text, { inline }); }
        catch (_) { live = null; }
        if (!live && inline) return; // keep the rendered note; Edit still works
        if (signal.aborted) { live?.destroy(); live = null; return; }
        focusWriting();
      }).catch(() => { if (!inline) focusWriting(); });
    } else if (!inline) focusWriting();
    signal.addEventListener("abort", () => { live?.destroy(); live = null; });

    if (!tabs || !preview) return;
    tabs.hidden = false;
    const [writeTab, previewTab] = tabs.querySelectorAll("[data-tab]");
    const show = async (which) => {
      writeTab.setAttribute("aria-selected", String(which === "write"));
      previewTab.setAttribute("aria-selected", String(which === "preview"));
      form.hidden = which !== "write";
      preview.hidden = which !== "preview";
      if (which === "write") {
        if (live) live.focus(); else text.focus({ preventScroll: true });
        return;
      }
      const body = new FormData();
      body.append("text", text.value);
      body.append("csrfmiddlewaretoken", form.querySelector("[name=csrfmiddlewaretoken]").value);
      try {
        const resp = await fetch(previewTab.dataset.previewUrl, { method: "POST", body, headers: { "X-Requested-With": "fetch" }, credentials: "same-origin" });
        if (!resp.ok) throw new Error("preview failed");
        const data = await resp.json();
        preview.querySelector(".note").innerHTML = data.html;
      } catch (_) {
        preview.querySelector(".note").textContent = "Couldn't show a preview. Your text is safe; switch back to Write.";
      }
    };
    writeTab.addEventListener("click", () => show("write"), { signal });
    previewTab.addEventListener("click", () => show("preview"), { signal });
  }

  async function openEditor(url) {
    if (!main || mode !== "viewing") return;
    enter("opening");
    try {
      const resp = await fetch(url, { headers: { "X-Requested-With": "fetch" }, credentials: "same-origin", redirect: "manual" });
      if (resp.type === "opaqueredirect" || !resp.ok) { location.href = url; return; }
      savedView = main.innerHTML;
      savedTitle = document.title;
      savedScroll = window.scrollY;
      main.innerHTML = await resp.text();
      const form = main.querySelector("form[data-editor]");
      if (!form) { location.href = url; return; }
      enter("editing");
      const title = main.querySelector("[data-editor-title]")?.getAttribute("data-editor-title");
      if (title) document.title = title;
      window.scrollTo(0, 0);
      mountEditor(form);
    } catch (_) {
      location.href = url;
    } finally {
      if (mode === "opening") enter("viewing");
    }
  }

  // Edit stays on this page. The link still goes to /edit without this script.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("[data-edit]");
    if (!link || mode !== "viewing" || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    openEditor(link.href);
  });

  if (mode === "standalone") mountEditor(document.querySelector("form[data-editor]"));
  if (mode === "inline") {
    mountEditor(document.querySelector("form[data-inline]"));
    // A new note lands on ?edit=1 (focused above). Drop the query, so a
    // reload doesn't bring the keyboard up again.
    if (new URLSearchParams(location.search).get("edit") === "1") history.replaceState(null, "", location.pathname);
  }

  // A new note lands on ?edit=1. Drop the query before opening, so Back from
  // the note returns to where it was created, not to the editor.
  const editLink = document.querySelector("[data-edit]");
  if (mode === "viewing" && editLink && new URLSearchParams(location.search).get("edit") === "1") {
    history.replaceState(null, "", location.pathname);
    openEditor(editLink.href);
  }
})();

// --- something shared from another app (/add?shared=N) -----------------------------
// The service worker (apps/web/pwa.py) kept the shared files in a cache.
// They go into the share page's file input, so its buttons send them like
// files chosen by hand. Thumbnails show what's about to be added.
(async () => {
  const form = document.querySelector("[data-share-form]");
  const input = form?.querySelector("[data-share-files]");
  const count = Number(new URLSearchParams(location.search).get("shared") || 0);
  if (!input || !count || !("caches" in window)) return;
  const cache = await caches.open("vjournal-shared");
  const files = new DataTransfer();
  for (let i = 0; i < count; i++) {
    const hit = await cache.match(`/add/shared/${i}`);
    if (!hit) continue;
    const blob = await hit.blob();
    const name = decodeURIComponent(hit.headers.get("X-Name") || `shared-${i}`);
    files.items.add(new File([blob], name, { type: blob.type }));
  }
  if (!files.files.length) { input.hidden = false; return; }
  input.files = files.files;
  const previews = form.querySelector("[data-share-previews]");
  for (const file of files.files) {
    const item = document.createElement(file.type.startsWith("image/") ? "img" : "span");
    if (item.tagName === "IMG") { item.src = URL.createObjectURL(file); item.alt = file.name; }
    else { item.className = "chip plain"; item.textContent = file.name; }
    previews.append(item);
  }
  previews.hidden = false;
  form.addEventListener("submit", () => { caches.delete("vjournal-shared"); });
})();

// A problem from the editor (a file it couldn't add): shown like the
// server's messages, at the top.
window.addEventListener("vjournal:problem", (event) => {
  let box = document.querySelector(".messages");
  if (!box) {
    box = document.createElement("div");
    box.className = "messages";
    document.getElementById("main")?.prepend(box);
  }
  const line = document.createElement("p");
  line.className = "error";
  line.setAttribute("role", "alert");
  line.textContent = event.detail;
  box.append(line);
});

// --- a note's side panel ------------------------------------------------------------
// Closed until asked for (the panel button, or Escape to close). Notes
// like this one come from the server when it first opens: that asks the
// embedding model, so it isn't done for every page.
(() => {
  const panel = document.querySelector("[data-side-panel]");
  const toggle = document.querySelector("[data-panel-toggle]");
  if (!panel || !toggle) return;
  document.body.classList.add("panelled");
  toggle.hidden = false;
  let asked = false;
  const set = (open) => {
    panel.classList.toggle("open", open);
    toggle.setAttribute("aria-expanded", String(open));
    if (open && !asked) {
      asked = true;
      fetch(panel.dataset.relatedUrl, { headers: { Accept: "application/json" } })
        .then((r) => (r.ok ? r.json() : { similar: [] }))
        .then(({ similar }) => {
          if (!similar.length) return;
          const list = panel.querySelector("[data-related-list]");
          for (const note of similar) {
            const a = document.createElement("a");
            a.className = "row-link";
            a.href = note.url;
            a.innerHTML = '<span class="badge"><svg class="i sm"><use href="#i-note"/></svg></span><span class="text"><span class="title"></span></span>';
            a.querySelector(".title").textContent = note.title;
            list.append(a);
          }
          panel.querySelector("[data-related]").hidden = false;
        })
        .catch(() => {});
    }
    if (open) panel.querySelector("[data-panel-close]")?.focus();
  };
  toggle.addEventListener("click", () => set(!panel.classList.contains("open")));
  panel.querySelector("[data-panel-close]")?.addEventListener("click", () => { set(false); toggle.focus(); });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && panel.classList.contains("open")) { set(false); toggle.focus(); }
  });
})();
