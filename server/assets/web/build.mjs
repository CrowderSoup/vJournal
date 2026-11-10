// What the web app serves that is built from the shared packages: the note
// editor (packages/editor) and the theme (packages/theme). The site runs
// without Node, so the results are committed; CI rebuilds them and fails if
// the committed files differ. Run: npm -w vjournal-web-assets run build

import { copyFile, mkdir } from "node:fs/promises";
import { createRequire } from "node:module";
import { dirname } from "node:path";

import * as esbuild from "esbuild";

const require = createRequire(import.meta.url);
const theme = (file) => require.resolve(`@vjournal/theme/${file}`);
const web = "../../static/web";

await esbuild.build({
  entryPoints: ["src/editor.js"],
  bundle: true,
  format: "iife",
  globalName: "vjournalEditor",
  outfile: `${web}/editor.js`,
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

async function copy(from, to) {
  await mkdir(dirname(to), { recursive: true });
  await copyFile(from, to);
}
await copy(theme("fonts/LICENSE.md"), `${web}/fonts/LICENSE.md`);
await copy(theme("logo.svg"), `${web}/icons/logo.svg`);
// The icon sprite is included in every page (templates/base.html).
await copy(theme("icons.svg"), "../../templates/web/_icons.html");
