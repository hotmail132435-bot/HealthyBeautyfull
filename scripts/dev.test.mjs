import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { access, mkdir, mkdtemp, readdir, readFile, rm, stat, writeFile } from "node:fs/promises";
import { createServer as createHttpServer } from "node:http";
import { createServer } from "node:net";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import vm from "node:vm";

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

async function startDevServer(port, { apiPort = 8000, host } = {}) {
  const env = { ...process.env, PORT: String(port), API_PORT: String(apiPort) };
  if (host === undefined) delete env.HOST;
  else env.HOST = host;
  const child = spawn(process.execPath, [path.join(projectRoot, "scripts/dev.mjs")], {
    cwd: projectRoot,
    env,
    stdio: ["ignore", "pipe", "pipe"],
  });
  let stdout = "";
  await new Promise((resolve, reject) => {
    let stderr = "";
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error(`Timed out waiting for dev server on port ${port}: ${stderr}`));
    }, 5000);
    child.stdout.on("data", (chunk) => {
      stdout += chunk.toString("utf8");
      if (stdout.includes("Proxy API:")) {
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
  child.startupStdout = stdout;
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

test("dev server proxies /api requests to loopback upstream, handles 502, and respects HOST", async () => {
  const received = [];
  const upstream = createHttpServer((req, res) => {
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => {
      received.push({
        method: req.method,
        url: req.url,
        host: req.headers.host,
        body: Buffer.concat(chunks).toString("utf8"),
      });
      res.writeHead(200, { "Content-Type": "application/json; charset=utf-8" });
      res.end(JSON.stringify({ ok: true, path: req.url }));
    });
  });
  await new Promise((resolve) => upstream.listen(0, "127.0.0.1", resolve));
  let child;
  try {
    const address = upstream.address();
    const apiPort = typeof address === "object" && address ? address.port : 0;

    const uiPort = await getFreePort();
    child = await startDevServer(uiPort, { apiPort });
    assert.match(child.startupStdout, new RegExp(`HealthBeauty UI: http://127\\.0\\.0\\.1:${uiPort}`));
    assert.match(child.startupStdout, new RegExp(`Proxy API: http://127\\.0\\.0\\.1:${apiPort}`));

    const getResponse = await fetch(`http://127.0.0.1:${uiPort}/api/modules`);
    assert.equal(getResponse.status, 200);
    assert.deepEqual(await getResponse.json(), { ok: true, path: "/api/modules" });

    const putResponse = await fetch(`http://127.0.0.1:${uiPort}/api/modules/M04/status`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: "active" }),
    });
    assert.equal(putResponse.status, 200);
    assert.deepEqual(await putResponse.json(), { ok: true, path: "/api/modules/M04/status" });
    assert.deepEqual(received, [
      { method: "GET", url: "/api/modules", host: `127.0.0.1:${apiPort}`, body: "" },
      {
        method: "PUT",
        url: "/api/modules/M04/status",
        host: `127.0.0.1:${apiPort}`,
        body: JSON.stringify({ status: "active" }),
      },
    ]);

    await new Promise((resolve) => upstream.close(resolve));
    const downResponse = await fetch(`http://127.0.0.1:${uiPort}/api/health`);
    assert.equal(downResponse.status, 502);
    assert.match(downResponse.headers.get("content-type") || "", /application\/json/);
    assert.deepEqual(await downResponse.json(), {
      error: `Python API is not running on port ${apiPort}`,
    });
  } finally {
    if (child) child.kill();
    if (upstream.listening) {
      await new Promise((resolve) => upstream.close(resolve));
    }
  }

  const emptyHostPort = await getFreePort();
  const emptyHostChild = await startDevServer(emptyHostPort, { host: "" });
  try {
    assert.match(
      emptyHostChild.startupStdout,
      new RegExp(`HealthBeauty UI: http://127\\.0\\.0\\.1:${emptyHostPort}`),
    );
    const res = await fetch(`http://127.0.0.1:${emptyHostPort}/`);
    assert.equal(res.status, 200);
  } finally {
    emptyHostChild.kill();
  }

  const overridePort = await getFreePort();
  const overrideChild = await startDevServer(overridePort, { host: "localhost" });
  try {
    assert.match(
      overrideChild.startupStdout,
      new RegExp(`HealthBeauty UI: http://localhost:${overridePort}`),
    );
    const res = await fetch(`http://localhost:${overridePort}/`);
    assert.equal(res.status, 200);
  } finally {
    overrideChild.kill();
  }
});

function createDomStub({ demoMode = false } = {}) {
  const nodesByTag = [];
  function makeElement(tagName = "div") {
    const element = {
      tagName: tagName.toUpperCase(),
      children: [],
      _className: "",
      dataset: {},
      style: {},
      attributes: {},
      listeners: {},
      _text: "",
      classList: {
        toggle() {},
      },
      get className() {
        return this._className;
      },
      set className(value) {
        this._className = String(value);
      },
      setAttribute(name, value) {
        this.attributes[name] = String(value);
      },
      addEventListener(eventName, handler) {
        this.listeners[eventName] = handler;
      },
      append(...nodes) {
        for (const node of nodes) {
          if (typeof node === "string") this._text += node;
          else this.children.push(node);
        }
      },
      replaceChildren(...nodes) {
        this.children = [...nodes];
        this._text = "";
      },
      querySelector(selector) {
        if (selector === "i") return this.children.find((child) => child.tagName === "I") || null;
        return null;
      },
      get textContent() {
        return this._text;
      },
      set textContent(value) {
        this._text = String(value);
      },
    };
    nodesByTag.push(element);
    return element;
  }

  const byId = Object.fromEntries(
    [
      "lanes",
      "module-detail",
      "doc-tree",
      "skills",
      "file-list",
      "file-detail",
      "notice",
      "module-count",
      "skill-count",
      "active-count",
      "progress-bar",
      "search",
      "theme-toggle",
    ].map((id) => [id, makeElement("div")]),
  );

  return {
    byId,
    document: {
      documentElement: { dataset: {} },
      querySelector(selector) {
        if (selector === 'meta[name="healthbeauty-demo"][content="true"]') {
          return demoMode ? { content: "true" } : null;
        }
        return byId[selector.slice(1)] || makeElement();
      },
      querySelectorAll(selector) {
        if (selector.startsWith(".")) {
          const className = selector.slice(1);
          return nodesByTag.filter((node) => node.className.split(/\s+/).includes(className));
        }
        return [];
      },
      createElement(tagName) {
        return makeElement(tagName);
      },
      createTextNode(text) {
        return { textContent: String(text) };
      },
    },
  };
}

test("Structure Guide updates file details for every clicked item", async () => {
  const [appCode, modulesJson] = await Promise.all([
    readFile(path.join(frontendDir, "src/app.js"), "utf8"),
    readFile(path.join(frontendDir, "src/modules.json"), "utf8"),
  ]);
  const modules = JSON.parse(modulesJson);
  const { byId, document } = createDomStub();

  vm.runInNewContext(appCode, {
    document,
    localStorage: { getItem: () => null, setItem: () => {} },
    fetch: async (url) => ({
      ok: true,
      status: 200,
      json: async () => (url === "/src/modules.json" ? modules : { statuses: {} }),
    }),
    console,
    String,
    Number,
    Object,
    Array,
    Set,
    JSON,
    Error,
  });

  for (let tick = 0; tick < 20 && byId["file-list"].children.length === 0; tick += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }

  const getFileButtons = () => byId["file-list"].children.filter((node) => node.tagName === "BUTTON");
  const initialButtons = getFileButtons();
  assert.equal(initialButtons.length, 15);

  for (const label of initialButtons.map((button) => button.textContent)) {
    const button = getFileButtons().find((item) => item.textContent === label);
    assert.ok(button, `Missing Structure Guide button: ${label}`);
    button.listeners.click();
    assert.equal(byId["file-detail"].children[0].textContent, label);
    const pressedLabels = getFileButtons()
      .filter((item) => item.attributes["aria-pressed"] === "true")
      .map((item) => item.textContent);
    assert.deepEqual(pressedLabels, [label]);
  }

  const moduleM08 = document
    .querySelectorAll(".module-node")
    .find((node) => node.dataset.id === "M08");
  assert.ok(moduleM08, "Expected M08 module node");
  moduleM08.listeners.click();
  const specButton = getFileButtons().find((item) => item.textContent === "spec.md");
  assert.ok(specButton, "Expected spec.md button in Structure Guide");
  specButton.listeners.click();
  assert.equal(byId["file-detail"].children[1].textContent, "docs/modules/M08-llm-gateway/spec.md");
});

async function collectRelativeFiles(rootDir, prefix = "") {
  const entries = await readdir(rootDir, { withFileTypes: true });
  const results = [];
  for (const entry of entries) {
    const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
    const fullPath = path.join(rootDir, entry.name);
    if (entry.isDirectory()) {
      results.push(...(await collectRelativeFiles(fullPath, rel)));
    } else {
      results.push(rel);
    }
  }
  return results.sort();
}

async function snapshotDir(rootDir) {
  const files = await collectRelativeFiles(rootDir);
  const snapshot = {};
  for (const rel of files) {
    const fullPath = path.join(rootDir, rel);
    const info = await stat(fullPath);
    const content = await readFile(fullPath, "utf8");
    snapshot[rel] = { mtimeMs: info.mtimeMs, content };
  }
  return snapshot;
}

function findButtonsByText(root, targetText) {
  const matches = [];
  for (const child of root.children || []) {
    if (child.tagName === "BUTTON" && child.textContent === targetText) matches.push(child);
    matches.push(...findButtonsByText(child, targetText));
  }
  return matches;
}

test("demo build writes clean frontend/dist-demo with _headers and leaves frontend/dist untouched", async () => {
  const demoDir = path.join(projectRoot, "frontend", "dist-demo");
  await execFileAsync(process.execPath, [path.join(projectRoot, "scripts/build.mjs")], {
    cwd: projectRoot,
  });
  const distBefore = await snapshotDir(distDir);

  await mkdir(path.join(demoDir, "nested"), { recursive: true });
  await writeFile(path.join(demoDir, "stale-old-file.txt"), "stale", "utf8");
  await writeFile(path.join(demoDir, "nested", "old.json"), "{}", "utf8");

  await execFileAsync(process.execPath, [path.join(projectRoot, "scripts/build.mjs"), "--demo"], {
    cwd: projectRoot,
  });

  const distAfter = await snapshotDir(distDir);
  assert.deepEqual(distAfter, distBefore, "build --demo must not alter frontend/dist/");

  const demoFiles = await collectRelativeFiles(demoDir);
  assert.deepEqual(demoFiles, [
    "_headers",
    "index.html",
    "src/app.js",
    "src/modules.json",
    "style.css",
  ]);

  const demoHtml = await readFile(path.join(demoDir, "index.html"), "utf8");
  assert.match(demoHtml, /<meta\s+name="healthbeauty-demo"\s+content="true"\s*\/?>/);

  const headersText = await readFile(path.join(demoDir, "_headers"), "utf8");
  assert.match(headersText, /^\/\*\r?\n/m);
  assert.match(headersText, /^\s+X-Content-Type-Options:\s*nosniff$/m);
  assert.match(headersText, /^\s+Referrer-Policy:\s*strict-origin-when-cross-origin$/m);
  assert.match(headersText, /^\s+Content-Security-Policy:\s*.+$/m);
  for (const directive of [
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
  ]) {
    assert.ok(headersText.includes(directive), `Missing CSP directive: ${directive}`);
  }
});

test("demo build allowlist rejects unexpected files in dist-demo", async () => {
  const buildModule = await import("./build.mjs");
  assert.equal(typeof buildModule.buildFrontend, "function");
  assert.equal(typeof buildModule.assertAllowedOutputFiles, "function");

  const tempRoot = await mkdtemp(path.join(os.tmpdir(), "hb-demo-allowlist-"));
  try {
    const outDir = path.join(tempRoot, "dist-demo");
    await assert.rejects(
      () =>
        buildModule.buildFrontend({
          demo: true,
          outputDir: outDir,
          onBeforeVerify: async (dir) => {
            await writeFile(path.join(dir, "unexpected.sqlite3"), "leak", "utf8");
          },
        }),
      /allowlist|unexpected/i,
    );

    const directDir = path.join(tempRoot, "direct-check");
    await mkdir(directDir, { recursive: true });
    for (const rel of buildModule.DEMO_ALLOWLIST) {
      const target = path.join(directDir, rel);
      await mkdir(path.dirname(target), { recursive: true });
      await writeFile(target, "ok", "utf8");
    }
    await assert.doesNotReject(() => buildModule.assertAllowedOutputFiles(directDir, buildModule.DEMO_ALLOWLIST));
    await writeFile(path.join(directDir, "extra.txt"), "bad", "utf8");
    await assert.rejects(
      () => buildModule.assertAllowedOutputFiles(directDir, buildModule.DEMO_ALLOWLIST),
      /allowlist|unexpected/i,
    );
  } finally {
    await rm(tempRoot, { recursive: true, force: true });
  }
});

test("frontend HTML and app.js satisfy strict CSP rules with no inline styles, handlers, or scripts", async () => {
  const buildModule = await import("./build.mjs");
  const tempDir = await mkdtemp(path.join(os.tmpdir(), "hb-demo-csp-"));
  try {
    await buildModule.buildFrontend({ demo: true, outputDir: tempDir });
    const [sourceHtml, demoHtml, appJs] = await Promise.all([
      readFile(path.join(frontendDir, "index.html"), "utf8"),
      readFile(path.join(tempDir, "index.html"), "utf8"),
      readFile(path.join(frontendDir, "src/app.js"), "utf8"),
    ]);

    for (const [label, html] of [
      ["frontend/index.html", sourceHtml],
      ["frontend/dist-demo/index.html", demoHtml],
    ]) {
      assert.doesNotMatch(html, /\bstyle\s*=/i, `${label} must not use inline style="" attributes`);
      assert.doesNotMatch(html, /\bon[a-z]+\s*=/i, `${label} must not use inline event handlers`);
      assert.doesNotMatch(
        html,
        /<script\b(?![^>]*\bsrc\s*=)/i,
        `${label} must not contain inline <script> tags`,
      );
    }

    assert.doesNotMatch(appJs, /\bstyle\s*=/i, 'app.js must not generate inline style="" strings');
    assert.doesNotMatch(appJs, /\bon[a-z]+\s*=/i, "app.js must not generate inline event handlers");
    assert.doesNotMatch(appJs, /<script\b/i, "app.js must not generate <script> tags");
    assert.doesNotMatch(
      appJs,
      /\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b/,
      "app.js must not use unsafe HTML injection APIs",
    );
  } finally {
    await rm(tempDir, { recursive: true, force: true });
  }
});

test("demo mode disables module status edits and emits 0 PUT and 0 /api requests", async () => {
  const [appCode, modulesJson] = await Promise.all([
    readFile(path.join(frontendDir, "src/app.js"), "utf8"),
    readFile(path.join(frontendDir, "src/modules.json"), "utf8"),
  ]);
  const modules = JSON.parse(modulesJson);
  const { byId, document } = createDomStub({ demoMode: true });
  const fetchCalls = [];

  vm.runInNewContext(appCode, {
    document,
    localStorage: { getItem: () => null, setItem: () => {} },
    fetch: async (url, options = {}) => {
      fetchCalls.push({ url, method: options.method || "GET" });
      if (url === "/src/modules.json") {
        return { ok: true, status: 200, json: async () => modules };
      }
      throw new Error(`Unexpected fetch in demo mode: ${options.method || "GET"} ${url}`);
    },
    console,
    String,
    Number,
    Object,
    Array,
    Set,
    JSON,
    Error,
  });

  for (let tick = 0; tick < 20 && byId["module-detail"].children.length === 0; tick += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }

  assert.deepEqual(fetchCalls, [{ url: "/src/modules.json", method: "GET" }]);
  assert.equal(byId.notice.hidden, true);

  const readOnlyButtons = findButtonsByText(byId["module-detail"], "Read-only demo");
  assert.equal(readOnlyButtons.length, 1);
  assert.equal(readOnlyButtons[0].disabled, true);
  assert.equal(readOnlyButtons[0].dataset.readonly, "true");
  if (typeof readOnlyButtons[0].listeners.click === "function") {
    await readOnlyButtons[0].listeners.click();
  }

  const moduleM08 = document
    .querySelectorAll(".module-node")
    .find((node) => node.dataset.id === "M08");
  assert.ok(moduleM08, "Expected M08 module node");
  moduleM08.listeners.click();
  const m08Buttons = findButtonsByText(byId["module-detail"], "Read-only demo");
  assert.equal(m08Buttons.length, 1);
  assert.equal(m08Buttons[0].disabled, true);

  assert.equal(
    fetchCalls.filter((call) => call.method === "PUT" || call.url.startsWith("/api/")).length,
    0,
  );

  // Local mode continues fetching /api/modules and enabling Cycle status
  const localStub = createDomStub({ demoMode: false });
  const localCalls = [];
  vm.runInNewContext(appCode, {
    document: localStub.document,
    localStorage: { getItem: () => null, setItem: () => {} },
    fetch: async (url, options = {}) => {
      localCalls.push({ url, method: options.method || "GET" });
      if (url === "/src/modules.json") {
        return { ok: true, status: 200, json: async () => modules };
      }
      if (url === "/api/modules") {
        return { ok: true, status: 200, json: async () => ({ statuses: {} }) };
      }
      throw new Error(`Unexpected local fetch: ${url}`);
    },
    console,
    String,
    Number,
    Object,
    Array,
    Set,
    JSON,
    Error,
  });

  for (let tick = 0; tick < 20 && localStub.byId["module-detail"].children.length === 0; tick += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.deepEqual(localCalls, [
    { url: "/src/modules.json", method: "GET" },
    { url: "/api/modules", method: "GET" },
  ]);
  const localButtons = findButtonsByText(localStub.byId["module-detail"], "Cycle status");
  assert.equal(localButtons.length, 1);
  assert.equal(localButtons[0].disabled, false);
});
