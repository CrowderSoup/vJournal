// vJournal's page behaviour. Every page works without it: links are links,
// forms post, sheets are <details>. This makes it feel like an app.

// --- the frame: Browse, sheets, back, keyboard, "/" ----------------------------
// The sidebar (packages/theme/frame.css) is pinned beside the page from
// 900px. On a phone it's the Browse sheet: html.frame-browse-open.
(() => {
  const root = document.documentElement;
  root.classList.add("js");
  const sidebar = document.getElementById("sidebar");

  const openBrowse = () => {
    root.classList.add("frame-browse-open");
    if (!sidebar) return;
    // Open at the top, or centred on the list or note you're on.
    const current = sidebar.querySelector(".frame-section [aria-current=page]");
    if (current) current.scrollIntoView({ block: "center" }); else sidebar.scrollTop = 0;
    sidebar.querySelector("[data-browse-close]")?.focus({ preventScroll: true });
  };
  const closeBrowse = () => root.classList.remove("frame-browse-open");

  // The theme switch in the account menu (static/web/scheme.js).
  const syncTheme = () => {
    const chosen = window.vjournalTheme?.choice() || "system";
    for (const button of document.querySelectorAll("[data-theme-choice]")) {
      button.setAttribute("aria-pressed", String(button.dataset.themeChoice === chosen));
    }
  };
  syncTheme();

  // A section of the sidebar remembers being closed, in this browser.
  const SECTIONS = "vjournal-sidebar-closed";
  const closedSections = () => {
    try { return JSON.parse(localStorage.getItem(SECTIONS) || "[]"); } catch (_) { return []; }
  };
  for (const section of document.querySelectorAll(".frame-section[data-section]")) {
    if (closedSections().includes(section.dataset.section)) section.open = false;
    section.addEventListener("toggle", () => {
      const closed = new Set(closedSections());
      if (section.open) closed.delete(section.dataset.section); else closed.add(section.dataset.section);
      try { localStorage.setItem(SECTIONS, JSON.stringify([...closed])); } catch (_) { /* this page only */ }
    });
  }

  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-browse-open]");
    // Browse is a link to search, for a browser without JavaScript.
    if (opener && sidebar) { event.preventDefault(); openBrowse(); return; }
    if (event.target.closest("[data-browse-close]")) { event.preventDefault(); closeBrowse(); return; }
    // + opens the New sheet. It's a link to the New page without JavaScript.
    const newOpener = event.target.closest("[data-new-open]");
    const newSheet = document.getElementById("new-sheet");
    if (newOpener && newSheet) { event.preventDefault(); newSheet.open = true; return; }
    const theme = event.target.closest("[data-theme-choice]");
    if (theme) { window.vjournalTheme?.set(theme.dataset.themeChoice); syncTheme(); return; }

  // Back: go back if we came from here, otherwise follow the link (a fresh tab).
    const back = event.target.closest("[data-back]");
    if (back && history.length > 1 && document.referrer) {
      try {
        const from = new URL(document.referrer);
        // A note's Back names a page (views._back): only go back in history if it's that one.
        const named = !back.matches(".notebar-back") || from.pathname + from.search === back.pathname + back.search;
        if (from.origin === location.origin && named) { event.preventDefault(); history.back(); return; }
      } catch (_) { /* fall through to the link */ }
    }

    // A link inside a sheet (the outline) closes the sheet as it goes.
    const inSheet = event.target.closest("[data-close-sheet]");
    if (inSheet) inSheet.closest("details")?.removeAttribute("open");

    // Copy buttons (MCP endpoint, agent tokens).
    const copyBtn = event.target.closest("[data-copy]");
    if (copyBtn && navigator.clipboard) {
      const value = copyBtn.dataset.copy;
      const label = copyBtn.querySelector("[data-copy-label]") || copyBtn;
      const prev = label.textContent;
      navigator.clipboard.writeText(value).then(() => {
        label.textContent = "Copied";
        setTimeout(() => { label.textContent = prev; }, 1600);
      }).catch(() => {});
      return;
    }

    // Close anchored popovers when clicking outside them.
    for (const menu of document.querySelectorAll("details.frame-account-menu[open], details.app-switcher[open]")) {
      if (!menu.contains(event.target)) menu.open = false;
    }
  });

  // One sheet/popover at a time.
  document.addEventListener("toggle", (event) => {
    const el = event.target;
    if (el.matches?.("details.frame-account-menu, details.app-switcher") && el.open) {
      document.querySelectorAll("details.frame-account-menu[open], details.app-switcher[open]").forEach((other) => {
        if (other !== el) other.open = false;
      });
      return;
    }
    if (!el.matches?.("details.sheet") || !el.open) return;
    document.querySelectorAll("details.sheet[open]").forEach((other) => { if (other !== el) other.open = false; });
    // Only a field that asked for it. The note sheet's path box must not take
    // the cursor: typing there, then Enter, moves the note.
    const field = el.querySelector(".sheet-panel [data-autofocus]");
    if (field && !matchMedia("(pointer: coarse)").matches) {
      field.focus();
      if (field.matches("textarea")) field.setSelectionRange(field.value.length, field.value.length);
    }
  }, true);

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      const pop = document.querySelector("details.frame-account-menu[open], details.app-switcher[open]");
      if (pop) { pop.open = false; pop.querySelector("summary")?.focus(); return; }
      const open = document.querySelector("details.sheet[open]");
      if (open) { open.open = false; open.querySelector("summary")?.focus(); return; }
      if (root.classList.contains("frame-browse-open")) closeBrowse();
      return;
    }
    // "/" jumps to search, unless you're typing. Ctrl K does anywhere.
    const ctrlK = (event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "k";
    if (ctrlK || (event.key === "/" && !event.metaKey && !event.ctrlKey && !event.altKey)) {
      const typing = event.target.closest?.("input, textarea, select, [contenteditable]");
      if (typing && !ctrlK) return;
      // The page's own search, or the sidebar's where it's showing.
      const box = document.querySelector("[data-live-search] input[name=q], .hero input[name=q]")
        || [...document.querySelectorAll(".frame-search input[name=q]")].find((input) => input.offsetParent);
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

// --- a list: static/web/list.js (built from @vjournal/list) draws and edits it.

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
    live: { badge: "live", text: "" }, // as it should be: says nothing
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
    badge.hidden = next === "live";
    badge.dataset.state = shown.badge;
    if (label) label.textContent = shown.text;
  };

  function connect() {
    enter("connecting");
    source = new EventSource(items.dataset.eventsUrl);
    source.addEventListener("open", () => enter("live"));
    source.addEventListener("revision", (event) => {
      enter("live");
      if (Number(event.data) > Number(items.dataset.revision)) window.vjournalRefresh?.();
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
    window.vjournalRefresh?.();
  });
})();

// --- editing a note ------------------------------------------------------------
// The note page is the editor, as in the native app: the server renders the
// note, and this mounts the live editor over it (form[data-inline]), read-only
// for readers. The note saves itself as you write (a pause, leaving the page,
// the phone hiding it), and says so only when that's slow or fails. Without
// this script the page is the rendered note, and Edit is a textarea that posts, at /edit. A direct visit to /edit (a new tab, or a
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
    const slowSave = inline ? document.querySelector("[data-saving]") : null;
    const saveState = inline ? document.querySelector("[data-save-state]") : null;
    const conflict = form.hasAttribute("data-conflict");
    const baseInput = form.querySelector("[name=base_revision]");
    const draftText = draftNote?.querySelector("[data-draft-text]");
    const noteUrl = form.dataset.noteUrl;
    // Why the last save was refused, where the page has somewhere to say it
    // (a list edited as Markdown): the text stays here either way.
    const problem = document.querySelector("[data-save-problem]");
    const theirs = problem?.querySelector("[data-load-theirs]");
    const explain = (why, changed = false) => {
      if (!problem) return;
      problem.hidden = !why;
      problem.querySelector("[data-save-problem-text]").textContent = why;
      theirs.hidden = !changed;
    };
    let submitting = false;
    let live = null;
    const norm = (value) => (value || "").replace(/\r\n/g, "\n");
    // On a conflict, what's saved is their version. Everywhere else it's the
    // text the editor opened with.
    const savedText = () => conflict ? (document.querySelector("[data-theirs]")?.textContent ?? serverText) : serverText;

    // The menu's Find, once there's an editor to look in.
    const find = document.querySelector("[data-find]");
    find?.addEventListener("click", () => {
      find.closest("[popover]")?.hidePopover();
      live?.find();
    }, { signal });
    // Swap the rendered note for the live editor once it has mounted.
    const showEditor = () => {
      if (!inline) return;
      if (find) find.hidden = !live;
      form.hidden = false;
      document.querySelector("[data-rendered]")?.setAttribute("hidden", "");
      // The note opens with its title as a heading: don't show it twice.
      document.querySelector("[data-title-in-text]")?.setAttribute("hidden", "");
    };
    if (readonly) {
      loadEditor(form.dataset.editorScript).then((api) => {
        if (signal.aborted) return;
        try { live = api.mount(text, { readonly: true }); } catch (_) { return; }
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
    // As in the native app: Saving… only once it's slow (.save-slow), Not
    // saved · Retry after a failure. The ⋯ menu always says which it is.
    const showDirty = () => {
      if (!saveButton) return;
      const dirty = isDirty();
      const lost = failed && !saving;
      saveButton.hidden = !lost;
      if (saveState) saveState.textContent = lost ? "Not saved yet" : saving || dirty ? "Saving…" : "Saved";
      if (slowSave && saving !== !!slowSave.firstChild) {
        const slow = document.createElement("span");
        slow.className = "save-slow";
        slow.textContent = "Saving…";
        slowSave.replaceChildren(...(saving ? [slow] : []));
      }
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
    theirs?.addEventListener("click", () => {
      store.clear();
      text.value = serverText;
      submitting = true;
      location.reload();
    }, { signal });
    // A list edited as Markdown, back to the list: with what was typed saved.
    document.querySelectorAll("[data-back-to-list]").forEach((link) => link.addEventListener("click", async (event) => {
      event.preventDefault();
      clearTimeout(autosave);
      link.closest("[popover]")?.hidePopover();
      if (!saving && isDirty()) await send({});
      while (saving) await new Promise((resolve) => setTimeout(resolve, 50));
      if (signal.aborted || isDirty()) return; // the page says why
      submitting = true;
      location.replace(link.href);
    }, { signal }));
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
        explain("");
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
      if ((resp.status === 409 || resp.status === 400) && resp.headers.get("content-type")?.includes("application/json")) {
        const data = await resp.json().catch(() => null);
        if (data?.error) {
          submitting = false;
          failed = true;
          again = false;
          explain(data.error, data.changed);
          showDirty();
          return;
        }
        if (data?.needs_share_confirm && window.vjournalShareConfirm) {
          submitting = false;
          const ok = await window.vjournalShareConfirm(data.title || "this note", "note", data.collections || []);
          if (ok) {
            let input = form.querySelector('input[name="confirm_share"]');
            if (!input) {
              input = document.createElement("input");
              input.type = "hidden";
              input.name = "confirm_share";
              form.append(input);
            }
            input.value = "1";
            await send({});
            input.value = "";
          } else {
            // Keep unsaved text locally without re-prompting until edited again.
            again = false;
            showDirty();
          }
          return;
        }
      }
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
    // Deleting saves what's typed first, so what Undo brings back is all of it.
    document.querySelector("[data-delete-note]")?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const remove = event.currentTarget;
      if (!saving && isDirty()) await send({});
      while (saving) await new Promise((resolve) => setTimeout(resolve, 50));
      if (signal.aborted) return; // it changed somewhere else: compare first
      if (isDirty()) {
        window.dispatchEvent(new CustomEvent("vjournal:problem", {
          detail: `“${remove.dataset.name}” has changes that aren't saved yet, so it wasn't deleted.`,
        }));
        return;
      }
      clearTimeout(autosave);
      submitting = true;
      remove.elements.base_revision.value = revision;
      remove.submit();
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
    // The editor didn't load: keep the rendered note, and Edit, which goes to /edit.
    const offerEdit = () => document.querySelector("[data-edit]")?.classList.remove("nojs-only");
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
        try { live = api.mount(text); }
        catch (_) { live = null; }
        if (!live && inline) { offerEdit(); return; }
        if (signal.aborted) { live?.destroy(); live = null; return; }
        focusWriting();
      }).catch(() => { if (inline) offerEdit(); else focusWriting(); });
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

  // The same page another way (a list as Markdown): not a step for Back.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a[data-replace]");
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    location.replace(link.href);
  });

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
    (document.querySelector("#main .note-page") || document.getElementById("main"))?.prepend(box);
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
  const item = document.querySelector("[data-panel-open]"); // the menu's
  if (!panel || !toggle) return;
  document.body.classList.add("panelled");
  toggle.hidden = false;
  if (item) item.hidden = false;
  // On a phone the bar has no panel button: go back to the menu's.
  const leave = () => (toggle.offsetParent ? toggle : document.querySelector("[data-menu-button]"))?.focus();
  let asked = false;
  const set = (open) => {
    panel.classList.toggle("open", open);
    toggle.setAttribute("aria-expanded", String(open));
    if (open && !asked && panel.dataset.relatedUrl) {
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
  item?.addEventListener("click", () => set(true));
  panel.querySelector("[data-panel-close]")?.addEventListener("click", () => { set(false); leave(); });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && panel.classList.contains("open") && !document.querySelector(":popover-open")) { set(false); leave(); }
  });
})();

// --- a list's "Add a tag…": the box for it, under the title ---------------------------
(() => {
  const item = document.querySelector("[data-tag-open]");
  const form = document.querySelector(".tag-add");
  if (!item || !form) return;
  const field = form.querySelector("input[name=add]");
  item.hidden = false;
  item.addEventListener("click", () => {
    form.classList.add("open");
    window.scrollTo(0, 0);
    field.focus();
  });
  field.addEventListener("keydown", (event) => { if (event.key === "Escape") form.classList.remove("open"); });
})();

// --- Collections: section expanders, Make a collection modal, share warning ---
(() => {
  // Expand "Show all N" rows in collection sections.
  document.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-coll-expand]");
    if (!btn) return;
    const card = btn.closest("[data-coll-section]");
    const more = card?.querySelector("[data-coll-more]");
    if (!more) return;
    more.hidden = false;
    btn.remove();
  });

  // "Make #tag a collection" modal on /tags/.
  const mcModal = document.getElementById("make-collection-modal");
  if (mcModal) {
    const tagInput = mcModal.querySelector("[data-mc-tag]");
    const tagLabel = mcModal.querySelector("[data-mc-tag-label]");
    const sub = mcModal.querySelector("[data-mc-sub]");
    const nameInput = mcModal.querySelector("[data-mc-name]");
    const prefixInput = mcModal.querySelector("[data-mc-prefix]");
    const closeMc = () => { mcModal.hidden = true; };

    document.addEventListener("click", (event) => {
      const trigger = event.target.closest("[data-make-collection]");
      if (!trigger) return;
      event.preventDefault();
      const tag = trigger.dataset.tag || "";
      const name = trigger.dataset.name || tag;
      const notes = Number(trigger.dataset.notes || 0);
      const files = Number(trigger.dataset.files || 0);
      const lists = Number(trigger.dataset.lists || 0);
      if (tagInput) tagInput.value = tag;
      if (tagLabel) tagLabel.textContent = tag;
      if (nameInput) nameInput.value = name;
      if (prefixInput) prefixInput.value = trigger.dataset.prefix || "";
      if (sub) {
        const parts = [];
        if (notes) parts.push(`${notes} note${notes === 1 ? "" : "s"}`);
        if (files) parts.push(`${files} file${files === 1 ? "" : "s"}`);
        if (lists) parts.push(`${lists} list${lists === 1 ? "" : "s"}`);
        sub.textContent = parts.length
          ? `${parts.join(" and ")} already ${notes + files + lists === 1 ? "has" : "have"} this tag. They'll all be in it.`
          : "Any note, list or file with this tag will appear here.";
      }
      mcModal.hidden = false;
      nameInput?.focus();
    });
    mcModal.querySelector("[data-mc-cancel]")?.addEventListener("click", closeMc);
    mcModal.addEventListener("click", (event) => { if (event.target === mcModal) closeMc(); });
    document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !mcModal.hidden) closeMc(); });
  }

  // "This will share..." confirmation modal (notes, files, and lists).
  const swModal = document.getElementById("share-warn-modal");
  if (swModal) {
    const titleEl = swModal.querySelector("[data-sw-title]");
    const bodyEl = swModal.querySelector("[data-sw-body]");
    const peopleEl = swModal.querySelector("[data-sw-people]");
    const cancelBtn = swModal.querySelector("[data-sw-cancel]");
    const confirmBtn = swModal.querySelector("[data-sw-confirm]");
    let pendingResolve = null;

    const finish = (answer) => {
      swModal.hidden = true;
      const r = pendingResolve;
      pendingResolve = null;
      r?.(answer);
    };
    cancelBtn?.addEventListener("click", () => finish(false));
    confirmBtn?.addEventListener("click", () => finish(true));
    swModal.addEventListener("click", (event) => { if (event.target === swModal) finish(false); });
    document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !swModal.hidden) finish(false); });

    window.vjournalShareConfirm = (itemTitle, itemKind, colls) => new Promise((resolve) => {
      pendingResolve = resolve;
      if (titleEl) titleEl.textContent = itemTitle;
      const first = colls[0];
      if (bodyEl && first) {
        bodyEl.textContent = colls.length === 1
          ? `#${first.tag} is a shared collection. Adding the tag puts this ${itemKind} in it, and everyone ${first.name} is shared with will see it.`
          : `Adding these tags puts this ${itemKind} in shared collections (${colls.map((c) => c.name).join(", ")}), and everyone they're shared with will see it.`;
      }
      if (peopleEl) {
        peopleEl.innerHTML = "";
        const seen = new Map();
        for (const c of colls) {
          for (const s of c.shares || []) {
            if (!seen.has(s.username)) seen.set(s.username, s);
          }
        }
        const people = [...seen.values()];
        const avatars = document.createElement("div");
        avatars.className = "share-warn-avatars";
        for (const p of people.slice(0, 4)) {
          const av = document.createElement("span");
          av.className = "share-warn-avatar";
          av.textContent = (p.display_name || p.username || "?").slice(0, 1).toUpperCase();
          avatars.append(av);
        }
        const text = document.createElement("span");
        text.className = "share-warn-text";
        const names = people.map((p) => p.display_name || p.username).join(", ");
        text.textContent = `${names} · ${people.length} ${people.length === 1 ? "person" : "people"}`;
        peopleEl.append(avatars, text);
      }
      swModal.hidden = false;
      confirmBtn?.focus();
    });

    // Intercept stored-tag add forms on file and list pages.
    const sharedEl = document.getElementById("shared-collections-data");
    const existingEl = document.getElementById("existing-tags-data");
    const sharedColls = sharedEl ? JSON.parse(sharedEl.textContent || "[]") : [];
    const existingKeys = new Set(existingEl ? JSON.parse(existingEl.textContent || "[]") : []);
    const matchesTag = (k, tk) => k === tk || k.startsWith(tk + "/");

    if (sharedColls.length) {
      document.addEventListener("submit", async (event) => {
        const form = event.target.closest("[data-tag-add-form]");
        if (!form || form.dataset.shareConfirmed === "1") return;
        const raw = form.querySelector('input[name="add"]')?.value || "";
        const newKeys = raw.replace(/,/g, " ").split(/\s+/).map((t) => t.replace(/^#/, "").trim().toLowerCase()).filter(Boolean);
        const triggered = sharedColls.filter((c) => {
          const wasIn = [...existingKeys].some((k) => matchesTag(k, c.tag_key));
          const nowIn = newKeys.some((k) => matchesTag(k, c.tag_key));
          return nowIn && !wasIn;
        });
        if (!triggered.length) return;
        event.preventDefault();
        const ok = await window.vjournalShareConfirm(form.dataset.itemTitle || "this item", "item", triggered);
        if (!ok) return;
        let input = form.querySelector('input[name="confirm_share"]');
        if (!input) {
          input = document.createElement("input");
          input.type = "hidden";
          input.name = "confirm_share";
          form.append(input);
        }
        input.value = "1";
        form.dataset.shareConfirmed = "1";
        form.submit();
      });
    }
  }
})();

// --- Filing: the Inbox and a collection's Select ----------------------------
// Select all, and how many are picked. The bar's button stays usable without
// this: the server says so when nothing is picked.
(() => {
  for (const form of document.querySelectorAll("[data-pick-form]")) {
    const boxes = () => [...form.querySelectorAll("input[data-pick]:not(:disabled)")];
    const all = form.querySelector("[data-pick-all]");
    const count = form.querySelector("[data-pick-count]");
    const submit = form.querySelector('.bulk-bar button[type="submit"]');
    const idle = count?.textContent ?? "";
    const update = () => {
      const picked = boxes().filter((b) => b.checked).length;
      if (count) count.textContent = picked ? `${picked} picked` : idle;
      if (submit) submit.disabled = picked === 0;
      if (all) {
        all.checked = picked > 0 && picked === boxes().length;
        all.indeterminate = picked > 0 && picked < boxes().length;
      }
    };
    all?.addEventListener("change", () => {
      for (const b of boxes()) b.checked = all.checked;
      update();
    });
    form.addEventListener("change", (event) => {
      if (event.target.matches("input[data-pick]")) update();
    });
    // The open arrow inside a row is a link: follow it, don't tick the box.
    form.addEventListener("click", (event) => {
      if (event.target.closest(".pick-row a")) event.stopPropagation();
    });
    update();
  }
})();
