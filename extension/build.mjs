import { build } from "esbuild";
import { copyFile, mkdir } from "node:fs/promises";

await mkdir("dist", { recursive: true });
await build({
  entryPoints: ["background.js"],
  outfile: "dist/background.js",
  bundle: true,
  format: "esm",
  platform: "browser",
  target: "chrome120",
  loader: { ".wasm": "file" },
  assetNames: "assets/[name]-[hash]",
});

for (const file of ["manifest.json", "popup.html", "popup.js", "blocked.html"]) {
  await copyFile(file, `dist/${file}`);
}

for (const file of ["ort-wasm-simd-threaded.asyncify.mjs", "ort-wasm-simd-threaded.asyncify.wasm"]) {
  await copyFile(`node_modules/onnxruntime-web/dist/${file}`, `dist/${file}`);
}
