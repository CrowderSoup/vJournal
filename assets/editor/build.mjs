import * as esbuild from "esbuild";

await esbuild.build({
  entryPoints: ["src/editor.js"],
  bundle: true,
  format: "iife",
  globalName: "vjournalEditor",
  outfile: "../../static/web/editor.js",
  minify: true,
  legalComments: "none",
  target: ["es2022"],
});
