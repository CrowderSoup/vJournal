// What the web app serves that is built from the shared packages: the note
// editor (packages/editor), the list (packages/list) and the theme
// (packages/theme). The site runs
// without Node, so the results are committed; CI rebuilds them and fails if
// the committed files differ. Run: npm -w vjournal-web-assets run build
//
// Source maps: each script gets a debug ID (sentry-cli sourcemaps inject,
// which derives it from the content, so builds stay reproducible) and its map
// goes to maps/, which is not committed or served. The deploy uploads maps/
// to GlitchTip (project vjournal-web), which matches a browser stack trace
// to its map by that debug ID and shows the original source.

import { execFileSync } from "node:child_process";
import { copyFile, mkdir, readdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { dirname } from "node:path";

import * as esbuild from "esbuild";

const require = createRequire(import.meta.url);
const theme = (file) => require.resolve(`@vjournal/theme/${file}`);
const web = "../../static/web";
const maps = "maps";

await esbuild.build({
  entryPoints: ["src/editor.js"],
  bundle: true,
  format: "iife",
  sourcemap: true,
  globalName: "vjournalEditor",
  outfile: `${web}/editor.js`,
  minify: true,
  legalComments: "none",
  target: ["es2022"],
});

// vsuite-editor.js: the same editor for another vSuite app to mount (vTodo
// copies it for task notes and comments). It isn't served by vJournal.
await esbuild.build({
  entryPoints: ["src/vsuite-editor.js"],
  bundle: true,
  format: "iife",
  sourcemap: true,
  globalName: "vsuiteEditor",
  outfile: `${web}/vsuite-editor.js`,
  minify: true,
  legalComments: "none",
  target: ["es2022"],
});

// list.js: the list page, drawn by @vjournal/list as the native app draws it.
await esbuild.build({
  entryPoints: ["src/list.js"],
  bundle: true,
  format: "iife",
  sourcemap: true,
  outfile: `${web}/list.js`,
  minify: true,
  legalComments: "none",
  target: ["es2022"],
});

// telemetry.js: browser errors and traces to GlitchTip, loaded only when
// SENTRY_BROWSER_DSN is set (templates/base.html).
await esbuild.build({
  entryPoints: ["src/telemetry.js"],
  bundle: true,
  format: "iife",
  sourcemap: true,
  outfile: `${web}/telemetry.js`,
  minify: true,
  legalComments: "none",
  target: ["es2022"],
});

// sheet.js: swipe a sheet down to close it, as the native app does.
await esbuild.build({
  entryPoints: ["src/sheet.js"],
  bundle: true,
  format: "iife",
  sourcemap: true,
  outfile: `${web}/sheet.js`,
  minify: true,
  legalComments: "none",
  target: ["es2022"],
});

// theme.css: fonts, tokens and the editor's look in one request. The fonts
// land beside it under their own names; Django's manifest storage hashes them.
await esbuild.build({
  entryPoints: [theme("theme.css")],
  bundle: true,
  outfile: `${web}/theme.css`,
  loader: { ".woff2": "file" },
  assetNames: "fonts/[name]",
  legalComments: "none",
});

// Debug IDs into the built scripts and their maps (only those: app.js and
// scheme.js are written by hand), then the maps out of static/.
const built = (await readdir(web)).filter((name) => name.endsWith(".js.map")).map((map) => map.slice(0, -4));
execFileSync(
  require.resolve("@sentry/cli/bin/sentry-cli"),
  ["sourcemaps", "inject", "--quiet", ...built.map((name) => `${web}/${name}`)],
  { stdio: "inherit" },
);
await rm(maps, { recursive: true, force: true });
await mkdir(maps, { recursive: true });
for (const name of built) {
  await rename(`${web}/${name}.map`, `${maps}/${name}.map`);
  // No map is served, so don't point browsers at one.
  const code = await readFile(`${web}/${name}`, "utf8");
  await writeFile(`${web}/${name}`, code.replace(/^\/\/# sourceMappingURL=.*\n?/m, ""));
}

async function copy(from, to) {
  await mkdir(dirname(to), { recursive: true });
  await copyFile(from, to);
}
await copy(theme("fonts/LICENSE.md"), `${web}/fonts/LICENSE.md`);
await copy(theme("logo.svg"), `${web}/icons/logo.svg`);
// The icon sprite is included in every page (templates/base.html).
await copy(theme("icons.svg"), "../../templates/web/_icons.html");
