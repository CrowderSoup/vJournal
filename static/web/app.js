// Upgrades the list page. Forms marked data-op post in the background and the
// re-rendered items are swapped in, so tapping an item doesn't reload the page.
// Without this script every form still works as a normal post.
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
    if (!box) { box = document.createElement("div"); box.className = "messages"; document.querySelector("main").prepend(box); }
    const p = document.createElement("p"); p.className = "error"; p.textContent = message;
    box.replaceChildren(p);
  }

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!form.matches("form[data-op]")) return;
    event.preventDefault();
    if (form.classList.contains("busy")) return;
    form.classList.add("busy");
    try {
      const resp = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        headers: { "X-Requested-With": "fetch" },
        credentials: "same-origin",
      });
      const data = await resp.json().catch(() => null);
      if (!resp.ok || !data) { flash((data && data.error) || "That didn't work. Try again."); return; }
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
