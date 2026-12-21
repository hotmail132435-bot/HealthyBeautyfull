import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { access, readFile } from "node:fs/promises";
import { createServer } from "node:net";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const projectRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const frontendDir = path.join(projectRoot, "frontend");
const distDir = path.join(frontendDir, "dist");

async function extractFrontendAssetPaths() {
  const html = await readFile(path.join(frontendDir, "index.html"), "utf8");
  const appJs = await readFile(path.join(frontendDir, "src/app.js"), "utf8");
  const urls = new Set();
  for (const match of html.matchAll(/(?:href|src)="(\/[^"]+)"/g)) {
    urls.add(match[1]);
  }
  for (const match of appJs.matchAll(/fetch\("(\/[^"]+)"\)/g)) {
    if (!match[1].startsWith("/api/")) urls.add(match[1]);
  }
  return [...urls];
}

function getFreePort() {
  return new Promise((resolve, reject) => {
    const probe = createServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const address = probe.address();
      const port = typeof address === "object" && address ? address.port : 0;
      probe.close((closeError) => (closeError ? reject(closeError) : resolve(port)));
    });
  });
}

async function startDevServer(port) {
  const child = spawn(process.execPath, [path.join(projectRoot, "scripts/dev.mjs")], {
    cwd: projectRoot,
    env: { ...process.env, PORT: String(port), API_PORT: "8000" },
    stdio: ["ignore", "pipe", "pipe"],
  });
  await new Promise((resolve, reject) => {
    let stderr = "";
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error(`Timed out waiting for dev server on port ${port}: ${stderr}`));
    }, 5000);
    child.stdout.on("data", (chunk) => {
      if (chunk.toString("utf8").includes("HealthBeauty UI:")) {
        clearTimeout(timer);
        resolve();
      }
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk.toString("utf8");
    });
    child.once("exit", (code) => {
      clearTimeout(timer);
      reject(new Error(`Dev server exited early with code ${code}: ${stderr}`));
    });
  });
  return child;
}

test("frontend asset URLs match both dev directory and built dist directory", async () => {
  const assetPaths = await extractFrontendAssetPaths();
  assert.ok(assetPaths.includes("/src/modules.json"), `Expected /src/modules.json in ${assetPaths.join(", ")}`);

  await execFileAsync(process.execPath, [path.join(projectRoot, "scripts/build.mjs")], {
    cwd: projectRoot,
  });

  for (const urlPath of assetPaths) {
    const relativePath = urlPath.slice(1);
    await assert.doesNotReject(
      access(path.join(frontendDir, relativePath)),
      `Missing dev asset: frontend/${relativePath}`,
    );
    await assert.doesNotReject(
      access(path.join(distDir, relativePath)),
      `Missing built asset: frontend/dist/${relativePath}`,
    );
  }

  await assert.rejects(
    access(path.join(distDir, "modules.json")),
    { code: "ENOENT" },
    "Stale frontend/dist/modules.json should not remain after build",
  );
});

test("dev server serves all referenced frontend assets without 404", async () => {
  const assetPaths = await extractFrontendAssetPaths();
  const port = await getFreePort();
  const child = await startDevServer(port);
  try {
    for (const urlPath of ["/", ...assetPaths]) {
      const response = await fetch(`http://127.0.0.1:${port}${urlPath}`);
      assert.equal(response.status, 200, `Expected 200 for ${urlPath}, got ${response.status}`);
      if (urlPath.endsWith(".json")) {
        assert.match(response.headers.get("content-type") || "", /application\/json/);
        const modules = await response.json();
        assert.equal(modules.length, 16);
      }
    }
  } finally {
    child.kill();
  }
});
