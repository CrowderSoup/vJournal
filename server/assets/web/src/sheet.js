// Sheets, and the page of an open note or list, behaving as in the native app
// (packages/theme/sheet.ts and page.ts): swipe a sheet down to close it (the
// <details> and <dialog popover> sheets, and Browse, the sidebar as a sheet on
// a phone), the bar as you scroll, the ⋯ menu and the Undo after a delete.
import { followScroll, menuKeys, pinAddBar, placeMenu, UNDO_MS } from "@vjournal/theme/page.ts";
import { swipeSheetsClosed } from "@vjournal/theme/sheet.ts";

const root = document.documentElement;
swipeSheetsClosed([
  {
    find: (target) => target.closest("details.sheet[open] > .sheet-panel"),
    close: (panel) => panel.closest("details")?.removeAttribute("open"),
  },
  {
    find: (target) => target.closest("dialog.sheet:popover-open"),
    close: (sheet) => sheet.hidePopover(),
  },
  {
    find: (target) => (root.classList.contains("frame-browse-open") ? target.closest(".frame-sidebar") : null),
    close: () => root.classList.remove("frame-browse-open"),
  },
]);

followScroll();
const addBar = document.querySelector("[data-add-bar]");
if (addBar) pinAddBar(addBar);

const menu = document.getElementById("page-menu");
const button = document.querySelector("[data-menu-button]");
if (menu && button) {
  menu.addEventListener("beforetoggle", (event) => {
    if (event.newState === "open") placeMenu(menu, button);
  });
  menu.addEventListener("toggle", (event) => {
    button.setAttribute("aria-expanded", String(event.newState === "open"));
  });
  menu.addEventListener("keydown", menuKeys);
  // Before what was picked opens (a sheet, the panel): the menu makes way.
  menu.addEventListener("click", (event) => {
    if (event.target.closest("button[type=button]")) menu.hidePopover();
  }, true);
  window.addEventListener("resize", () => menu.matches(":popover-open") && menu.hidePopover());
}

const toast = document.querySelector("[data-toast]");
if (toast) setTimeout(() => toast.remove(), UNDO_MS);
