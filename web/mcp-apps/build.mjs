import { build } from "vite";
import { viteSingleFile } from "vite-plugin-singlefile";
import { fileURLToPath } from "node:url";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";

const root = fileURLToPath(new URL(".", import.meta.url));
const outDir = fileURLToPath(
  new URL("../../src/pulla/mcp_server/assets/", import.meta.url),
);
for (const name of [
  "order-card",
  "confirm-action",
  "template-card",
  "admin-card",
]) {
  await build({
    configFile: false,
    root,
    plugins: [viteSingleFile()],
    build: {
      outDir,
      emptyOutDir: false,
      target: "es2022",
      rollupOptions: { input: resolve(root, name + ".html") },
    },
  });
  const doc = await readFile(resolve(outDir, name + ".html"));
  if (doc.length >= 100_000)
    throw new Error(name + " exceeds the single-card size limit");
}
