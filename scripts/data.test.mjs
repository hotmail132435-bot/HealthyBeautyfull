import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";

const projectRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const modules = JSON.parse(await readFile(path.join(projectRoot, "frontend/src/modules.json"), "utf8"));

test("roadmap contains 16 unique modules in the expected tracks", () => {
  assert.equal(modules.length, 16);
  assert.equal(new Set(modules.map((module) => module.id)).size, 16);
  assert.deepEqual(
    Object.fromEntries(["data-engineering", "ai-engineering", "shared"].map((track) => [
      track,
      modules.filter((module) => module.track === track).length,
    ])),
    { "data-engineering": 7, "ai-engineering": 4, shared: 5 },
  );
});

test("each module has a valid status, documentation and at least one skill", () => {
  for (const module of modules) {
    assert.match(module.id, /^M\d{2}$/);
    assert.ok(["draft", "active", "frozen"].includes(module.status));
    assert.ok(module.docs.length > 0);
    assert.ok(module.skills.length > 0);
  }
  assert.equal(modules.reduce((count, module) => count + module.skills.length, 2), 22);
});
