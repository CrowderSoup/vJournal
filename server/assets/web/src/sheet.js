// Swipe a sheet down to close it (packages/theme/sheet.ts): the <details>
// sheets, and Browse, the sidebar as a sheet on a phone (static/web/app.js).
import { swipeSheetsClosed } from "@vjournal/theme/sheet.ts";

const root = document.documentElement;
swipeSheetsClosed([
  {
    find: (target) => target.closest("details.sheet[open] > .sheet-panel"),
    close: (panel) => panel.closest("details")?.removeAttribute("open"),
  },
  {
    find: (target) => (root.classList.contains("frame-browse-open") ? target.closest(".frame-sidebar") : null),
    close: () => root.classList.remove("frame-browse-open"),
  },
]);
