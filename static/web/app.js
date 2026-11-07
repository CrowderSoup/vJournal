// vJournal's page behaviour. Every page works without it: links are links,
// forms post, sheets are <details>. This makes it feel like an app.

// --- the frame: drawer, sheets, back, keyboard, "/" ----------------------------
(() => {
  const root = document.documentElement;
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
    const field = sheet.querySelector(".sheet-panel input[type=text]");
    if (field && !matchMedia("(pointer: coarse)").matches) field.focus();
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
  document.addEventListener("focusout", (event) => { if (typingField(event.target)) root.classList.remove("kb"); });

  if ("serviceWorker" in navigator && location.protocol === "https:") {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
})();

// --- search as you type ---------------------------------------------------------
(() => {
  const form = document.querySelector("form[data-live-search]");
  const results = document.getElementById("results");
  if (!form || !results) return;
  const input = form.querySelector("input[name=q]");
  let timer, controller;

  async function run() {
    const params = new URLSearchParams(new FormData(form));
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
    if (addForm && data.sections) syncSections(addForm.querySelector("select[name=section]"), data.sections);
  }

  function syncSections(select, sections) {
    if (!select) return;
    const current = select.value;
    select.replaceChildren(new Option("No section", ""), ...sections.map((s) => new Option(s, s)));
    select.value = sections.includes(current) ? current : "";
  }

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
        const text = form.querySelector("input[name=text]");
        text.value = "";
        text.focus();
      }
    } catch (err) {
      form.submit(); // offline or the fetch failed: fall back to a normal post
    } finally {
      form.classList.remove("busy");
    }
  });

  // For live updates: fetch the current items when someone else edits.
  window.vjournalRefresh = async () => {
    const resp = await fetch(items.dataset.itemsUrl, { headers: { "X-Requested-With": "fetch" }, credentials: "same-origin" });
    if (resp.ok) apply(await resp.json());
    return resp.status;
  };
})();

// --- live updates: when someone else changes the list, fetch the new items ---------
(() => {
  const items = document.getElementById("items");
  const badge = document.querySelector("[data-live]");
  if (!items || !items.dataset.eventsUrl || !window.EventSource) return;
  const label = badge?.querySelector("[data-live-text]");

  const status = (state, text) => {
    if (!badge) return;
    badge.hidden = false;
    badge.dataset.state = state;
    if (label) label.textContent = text;
  };
  let source;

  function connect() {
    source = new EventSource(items.dataset.eventsUrl);
    source.addEventListener("open", () => status("live", "Live"));
    source.addEventListener("revision", (event) => {
      status("live", "Live");
      if (Number(event.data) > Number(items.dataset.revision)) window.vjournalRefresh();
    });
    source.addEventListener("gone", () => {
      source.close();
      status("offline", "You no longer have access");
    });
    // EventSource reconnects on its own; just say so while it does.
    source.addEventListener("error", () => { if (source.readyState !== EventSource.OPEN) status("offline", "Reconnecting…"); });
  }

  connect();
  // Phones suspend background tabs. Coming back, catch up straight away.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    if (source.readyState === EventSource.CLOSED) connect();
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
  if (!bar || !vv) return;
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
// Without this script the editor is a textarea that posts. With it: Write and
// Preview tabs, Ctrl/Cmd+S, a warning before leaving with unsaved changes, and
// a draft kept in this browser so a killed tab on a phone loses nothing.
(() => {
  const form = document.querySelector("form[data-editor]");
  if (!form) return;
  const text = form.querySelector("[data-text]");
  const preview = document.querySelector("[data-preview]");
  const tabs = document.querySelector("[data-tabs]");
  const draftNote = document.querySelector("[data-draft-note]");
  const key = `vjournal:draft:${form.dataset.editor}`;
  const revision = form.dataset.revision;
  const original = text.value;
  let submitting = false;

  const store = {
    get() { try { return JSON.parse(localStorage.getItem(key) || "null"); } catch (_) { return null; } },
    set(value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* private mode: no drafts */ } },
    clear() { try { localStorage.removeItem(key); } catch (_) { /* nothing to clear */ } },
  };

  // A draft from this same revision that differs: bring it back. One from an
  // older revision is stale (the note changed since), so drop it.
  const draft = store.get();
  if (draft && draft.revision === revision && draft.text !== text.value && !form.hasAttribute("data-conflict")) {
    text.value = draft.text;
    draftNote.hidden = false;
  } else if (draft && draft.revision !== revision) {
    store.clear();
  }
  document.querySelector("[data-discard-draft]")?.addEventListener("click", () => {
    text.value = original;
    store.clear();
    draftNote.hidden = true;
    text.focus();
  });

  let timer;
  text.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (text.value === original) store.clear(); else store.set({ revision, text: text.value });
    }, 400);
  });

  form.addEventListener("submit", () => { submitting = true; store.clear(); });
  window.addEventListener("beforeunload", (event) => {
    if (!submitting && text.value !== original) { event.preventDefault(); event.returnValue = ""; }
  });
  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  // Desktop: start typing where a journal entry goes, at the end. On a
  // phone, don't throw the keyboard up until they tap.
  if (!matchMedia("(pointer: coarse)").matches) {
    text.focus({ preventScroll: true });
    text.setSelectionRange(text.value.length, text.value.length);
  }

  // Conflict: start over from their version, keeping yours one undo away.
  const useTheirs = document.querySelector("[data-use-theirs]");
  if (useTheirs) {
    useTheirs.hidden = false;
    useTheirs.addEventListener("click", () => {
      text.focus();
      text.select();
      document.execCommand?.("insertText", false, document.querySelector("[data-theirs]").textContent) ||
        (text.value = document.querySelector("[data-theirs]").textContent);
    });
  }

  if (!tabs || !preview) return;
  tabs.hidden = false;
  const [writeTab, previewTab] = tabs.querySelectorAll("[data-tab]");
  const show = async (which) => {
    writeTab.setAttribute("aria-selected", String(which === "write"));
    previewTab.setAttribute("aria-selected", String(which === "preview"));
    form.hidden = which !== "write";
    preview.hidden = which !== "preview";
    if (which === "write") { text.focus({ preventScroll: true }); return; }
    const body = new FormData();
    body.append("text", text.value);
    body.append("csrfmiddlewaretoken", form.querySelector("[name=csrfmiddlewaretoken]").value);
    try {
      const resp = await fetch(previewTab.dataset.previewUrl, { method: "POST", body, headers: { "X-Requested-With": "fetch" }, credentials: "same-origin" });
      const data = await resp.json();
      preview.querySelector(".note").innerHTML = data.html;
    } catch (_) {
      preview.querySelector(".note").textContent = "Couldn't show a preview. Your text is safe; switch back to Write.";
    }
  };
  writeTab.addEventListener("click", () => show("write"));
  previewTab.addEventListener("click", () => show("preview"));
})();
