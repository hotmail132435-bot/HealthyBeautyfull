import { copyFile, mkdir, rm } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";

const projectRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const frontend = path.join(projectRoot, "frontend");
const sourceFiles = [
  ["index.html", "index.html"],
  ["style.css", "style.css"],
  ["src/app.js", "src/app.js"],
  ["src/modules.json", "src/modules.json"],
];
const output = path.join(frontend, "dist");

await rm(output, { recursive: true, force: true });
await mkdir(output, { recursive: true });
for (const [source, destination] of sourceFiles) {
  const destinationPath = path.join(output, destination);
  await mkdir(path.dirname(destinationPath), { recursive: true });
  await copyFile(path.join(frontend, source), destinationPath);
}
console.log(`Built ${sourceFiles.length} frontend files into ${path.relative(projectRoot, output)}.`);
