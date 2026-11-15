// The list page: @vjournal/list draws the list, exactly as in the native app.
// This is only the web's side of it: each change goes to the server as ops
// (POST {"ops": [...]} to the list's op URL), and the server's answer, or
// someone else's edit (the live updates in app.js call vjournalRefresh), is
// drawn when the person isn't in the middle of something.

import { mountList } from "@vjournal/list";

const root = document.getElementById("items");
const data = document.getElementById("list-data");

if (root && data) {
  let state = JSON.parse(data.textContent);
  const title = document.querySelector("[data-title]");
  const asDoc = (s) => ({ title: s.title, items: s.items, extra: [] });

  // Ops go one request at a time, in order, so answers can't cross.
  let queue = Promise.resolve();
  let pending = 0;

  async function post(body, contentType) {
    const headers = { "X-Requested-With": "fetch", "X-CSRFToken": root.dataset.csrf };
    if (contentType) headers["Content-Type"] = contentType;
    let resp;
    try {
      resp = await fetch(root.dataset.opUrl, { method: "POST", body, headers, credentials: "same-origin" });
    } catch {
      throw new Error("You're offline, so that wasn't saved. Try again when you're back.");
    }
    const answer = await resp.json().catch(() => null);
    if (!resp.ok || !answer) throw new Error((answer && answer.error) || "That didn't work. Try again.");
    return answer;
  }

  function show(next) {
    if (Number(next.revision) < Number(state.revision)) return;
    state = next;
    root.dataset.revision = String(next.revision);
    if (next.title) {
      if (title) title.textContent = next.title;
      document.title = `${next.title} · vJournal`;
      document.querySelectorAll("form[data-autosave] input[name=title]").forEach((field) => {
        field.defaultValue = next.title;
        field.value = next.title;
      });
      document.querySelectorAll(".topbar .sheet-title").forEach((el) => (el.textContent = next.title));
    }
    view.update(asDoc(next), { readonly: !next.can_edit });
  }

  const host = {
    apply(ops) {
      pending++;
      const run = queue.then(() => post(JSON.stringify({ ops }), "application/json"));
      queue = run.catch(() => {});
      return run
        .then((answer) => {
          pending--;
          show(answer);
        })
        .catch((cause) => {
          pending--;
          throw cause;
        });
    },
    noteInfo(item) {
      return state.notes[item.id] || null;
    },
    openNote(item) {
      const known = state.notes[item.id];
      if (known) {
        window.location.href = known.href;
        return;
      }
      // The server makes the note and opens it in the editor.
      const form = document.createElement("form");
      form.method = "post";
      form.action = root.dataset.opUrl;
      for (const [name, value] of Object.entries({ csrfmiddlewaretoken: root.dataset.csrf, op: "note", id: item.id })) {
        const field = document.createElement("input");
        field.type = "hidden";
        field.name = name;
        field.value = value;
        form.append(field);
      }
      document.body.append(form);
      form.submit();
    },
  };

  root.replaceChildren();
  const view = mountList(root, asDoc(state), host, {
    readonly: !state.can_edit,
    addBar: document.querySelector("[data-add-bar]") || undefined,
    localIds: false,
  });

  // For live updates (app.js): fetch the list when someone else edits it.
  window.vjournalRefresh = async () => {
    if (pending) return 0;
    const resp = await fetch(root.dataset.itemsUrl, {
      headers: { "X-Requested-With": "fetch" },
      credentials: "same-origin",
    });
    if (!resp.ok) return resp.status;
    const next = await resp.json();
    if (!pending) show(next);
    return resp.status;
  };

  // The list's name, in the ⋯ sheet: saved in the background, and when the
  // sheet closes, as Enter does.
  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!form.matches("form[data-op]")) return;
    event.preventDefault();
    if (form.classList.contains("busy")) return;
    form.classList.add("busy");
    try {
      show(await post(new FormData(form)));
    } catch {
      form.submit(); // offline or refused: a normal post says why
    } finally {
      form.classList.remove("busy");
    }
  });
  const saveName = (sheet) => {
    sheet.querySelectorAll("form[data-autosave]").forEach((form) => {
      const field = form.querySelector("input[type=text]");
      if (field && field.value.trim() && field.value !== field.defaultValue && !form.classList.contains("busy")) form.requestSubmit();
    });
  };
  document.addEventListener(
    "toggle",
    (event) => {
      if (event.target.matches?.("details.sheet") && !event.target.open) saveName(event.target);
    },
    true,
  );
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") document.querySelectorAll("details.sheet[open]").forEach(saveName);
  });
}
