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

function makeClassList(element) {
  const tokens = () =>
    element._className ? element._className.trim().split(/\s+/).filter(Boolean) : [];
  return {
    contains(name) {
      return tokens().includes(name);
    },
    toggle(name, force) {
      const set = new Set(tokens());
      const shouldAdd = force === undefined ? !set.has(name) : Boolean(force);
      if (shouldAdd) set.add(name);
      else set.delete(name);
      element._className = [...set].join(" ");
    },
  };
}

function createDomStub({ demoMode = false, hasDemoSummary = false } = {}) {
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
    element.classList = makeClassList(element);
    nodesByTag.push(element);
    return element;
  }

  for (const filter of ["all", "data-engineering", "ai-engineering", "shared"]) {
    const filterButton = makeElement("button");
    filterButton.className = filter === "all" ? "filter selected" : "filter";
    filterButton.dataset.filter = filter;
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
      "pipeline-summary",
      "module-count",
      "skill-count",
      "active-count",
      "progress-bar",
      "search",
      "theme-toggle",
    ].map((id) => {
      const element = makeElement(id === "pipeline-summary" ? "section" : "div");
      if (id === "notice" || id === "pipeline-summary") element.hidden = true;
      return [id, element];
    }),
  );

  return {
    byId,
    document: {
      documentElement: { dataset: {} },
      querySelector(selector) {
        if (selector === 'meta[name="healthbeauty-demo"][content="true"]') {
          return demoMode ? { content: "true" } : null;
        }
        if (selector === 'meta[name="healthbeauty-demo-summary"][content="true"]') {
          return demoMode && hasDemoSummary ? { content: "true" } : null;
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

  const moduleM01 = document
    .querySelectorAll(".module-node")
    .find((node) => node.dataset.id === "M01");
  assert.ok(moduleM01, "Expected M01 module node");
  moduleM01.listeners.click();
  const m01DetailText = collectNodeText(byId["module-detail"]);
  assert.match(m01DetailText, /skills\/data-engineering\/M01\//);
  assert.match(m01DetailText, /\bplanned\b/i);
  const m01TreeLines = byId["doc-tree"].textContent.split("\n");
  assert.equal(m01TreeLines[0], "docs/modules/M01/");
  assert.ok(!m01TreeLines.some((line) => line.includes("notes/")));
  assert.ok(m01TreeLines.some((line) => line.endsWith("source-catalog.md") && !line.includes("planned")));
  assert.ok(m01TreeLines.some((line) => line.includes("spec.md (planned)")));

  const m01TopicButton = getFileButtons().find((item) => item.textContent === "module docs");
  assert.ok(m01TopicButton, "Expected module docs button in Structure Guide");
  m01TopicButton.listeners.click();
  assert.equal(byId["file-detail"].children[1].textContent, "docs/modules/M01/source-catalog.md");

  const moduleM08 = document
    .querySelectorAll(".module-node")
    .find((node) => node.dataset.id === "M08");
  assert.ok(moduleM08, "Expected M08 module node");
  moduleM08.listeners.click();
  const m08DetailText = collectNodeText(byId["module-detail"]);
  assert.match(m08DetailText, /skills\/ai-engineering\/M08\//);
  assert.match(m08DetailText, /\bplanned\b/i);
  assert.equal(byId["doc-tree"].textContent.split("\n")[0], "docs/modules/M08/");

  const specButton = getFileButtons().find((item) => item.textContent === "spec.md");
  assert.ok(specButton, "Expected spec.md button in Structure Guide");
  specButton.listeners.click();
  assert.equal(byId["file-detail"].children[1].textContent, "docs/modules/M08/spec.md (planned)");

  const workflowsButton = getFileButtons().find((item) => item.textContent === ".github/workflows/");
  assert.ok(workflowsButton, "Expected .github/workflows/ button in Structure Guide");
  workflowsButton.listeners.click();
  const workflowsDetailText = collectNodeText(byId["file-detail"]);
  assert.match(workflowsDetailText, /dbt-evals/);
  assert.match(workflowsDetailText, /deploy-demo/);

  const html = await readFile(path.join(frontendDir, "index.html"), "utf8");
  const repoTreeMatch = html.match(/<pre class="repo-tree">([\s\S]*?)<\/pre>/);
  assert.ok(repoTreeMatch, "Expected repo-tree block in frontend/index.html");
  const repoTreeText = repoTreeMatch[1]
    .replace(/<[^>]+>/g, "")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
  for (const requiredEntry of [
    "src/",
    "backend/",
    "frontend/",
    "dbt/",
    "evals/",
    "ops/",
    "scripts/",
    "docs/modules/M01/",
    "skills/<track>/",
    "tests/",
    "Dockerfile.orchestrator",
  ]) {
    assert.ok(repoTreeText.includes(requiredEntry), `Missing ${requiredEntry} in repo-tree`);
  }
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

function collectNodeText(node) {
  if (!node) return "";
  const parts = [];
  if (typeof node.textContent === "string" && node.textContent.length > 0) {
    parts.push(node.textContent);
  }
  for (const child of node.children || []) {
    const childText = collectNodeText(child);
    if (childText) parts.push(childText);
  }
  return parts.join(" ");
}

function makeSampleDemoSummary({
  overallStatus = "WARN",
  warnTests = ["warn_malformed_raw_json_lines", "warn_unparsed_effective_time"],
  unparsedEffectiveDateCount = 1,
  checks,
  warningSummary,
} = {}) {
  return {
    schema_version: 1,
    dataset_label: "fixture",
    overall_status: overallStatus,
    generated_at: "2027-01-01T15:55:00Z",
    commit_sha: "a810fd1",
    raw_summary: {
      raw_nonempty_lines: 14,
      raw_valid_json_lines: 13,
      raw_malformed_json_lines: 1,
      raw_distinct_set_id_count: 11,
    },
    warehouse_metrics: {
      stg_row_count: 13,
      stg_distinct_set_id_count: 11,
      mart_row_count: 11,
      missing_openfda_count: 3,
      missing_warnings_count: 3,
      unparsed_effective_date_count: unparsedEffectiveDateCount,
    },
    dbt_run_summary: {
      found: true,
      total_tests: 43,
      passed: 41,
      warned: warnTests.length,
      failed: 0,
      errored: 0,
      skipped: 0,
      not_executed: 0,
      warn_tests: warnTests,
    },
    golden_set: {
      passed_cases: 8,
      total_cases: 8,
    },
    checks: checks || [
      {
        check_id: "jsonl_reconciliation",
        category: "reconciliation",
        status: "WARN",
        message: "Counts match (stg=13, mart=11); 1 malformed JSON line(s) skipped",
      },
      {
        check_id: "missing_openfda_rate",
        category: "completeness",
        status: "WARN",
        message: "Missing openfda metadata (mart): 3/11 (27.3%)",
      },
      {
        check_id: "missing_warnings_rate",
        category: "completeness",
        status: "WARN",
        message: "Missing warnings section (mart): 3/11 (27.3%)",
      },
      {
        check_id: "unparsed_effective_date_rate",
        category: "completeness",
        status: "WARN",
        message: "Unparsed effective_time (staging): 1/13 (7.7%)",
      },
      {
        check_id: "golden_set_cases",
        category: "golden_set",
        status: "PASS",
        message: "Golden set passed 8/8 case(s)",
      },
      {
        check_id: "dbt_test_results",
        category: "dbt_tests",
        status: "WARN",
        message: "dbt tests: total=43, pass=41, warn=2",
      },
    ],
    warning_summary: warningSummary || {
      kind: "expected_fixture_warnings",
      unexpected_checks: [],
      note: "Fixture dataset intentionally includes malformed JSON and missing-field rows to verify pipeline checks.",
    },
    disclaimer: "Sample offline fixture from openFDA drug labels; for pipeline demonstration only, not medical advice.",
  };
}

test("demo build --summary validates schema cleanly and rejects missing or invalid summary files", async () => {
  const tempRoot = await mkdtemp(path.join(os.tmpdir(), "hb-demo-summary-build-"));
  try {
    const outNoSummary = path.join(tempRoot, "dist-no-summary");
    await execFileAsync(
      process.execPath,
      [path.join(projectRoot, "scripts/build.mjs"), "--demo"],
      { cwd: projectRoot },
    );

    const buildModule = await import("./build.mjs");
    const noSummaryResult = await buildModule.buildFrontend({ demo: true, outputDir: outNoSummary });
    assert.equal(noSummaryResult.fileCount, 5);
    await assert.rejects(
      access(path.join(outNoSummary, "pipeline-summary.json")),
      { code: "ENOENT" },
    );

    const validSummaryPath = path.join(tempRoot, "valid-summary.json");
    await writeFile(validSummaryPath, JSON.stringify(makeSampleDemoSummary()), "utf8");
    const outWithSummary = path.join(tempRoot, "dist-with-summary");
    const summaryResult = await buildModule.buildFrontend({
      demo: true,
      outputDir: outWithSummary,
      summaryPath: validSummaryPath,
    });
    assert.equal(summaryResult.fileCount, 6);
    const bundledSummary = JSON.parse(
      await readFile(path.join(outWithSummary, "pipeline-summary.json"), "utf8"),
    );
    assert.equal(bundledSummary.commit_sha, "a810fd1");
    const bundledHtml = await readFile(path.join(outWithSummary, "index.html"), "utf8");
    assert.match(bundledHtml, /<meta\s+name="healthbeauty-demo-summary"\s+content="true"\s*\/?>/);

    // Invalid CLI flags / files must exit non-zero
    for (const [label, args] of [
      ["missing file", ["--demo", "--summary", path.join(tempRoot, "missing.json")]],
      ["corrupt json", ["--demo", "--summary", path.join(tempRoot, "corrupt.json")]],
      ["extra field schema", ["--demo", "--summary", path.join(tempRoot, "bad-schema.json")]],
      ["missing key schema", ["--demo", "--summary", path.join(tempRoot, "missing-key.json")]],
      ["non-utc timestamp", ["--demo", "--summary", path.join(tempRoot, "bad-time.json")]],
    ]) {
      if (label === "corrupt json") {
        await writeFile(path.join(tempRoot, "corrupt.json"), "{not json", "utf8");
      }
      if (label === "extra field schema") {
        const bad = makeSampleDemoSummary();
        bad.unexpected_field = "leak";
        await writeFile(path.join(tempRoot, "bad-schema.json"), JSON.stringify(bad), "utf8");
      }
      if (label === "missing key schema") {
        const missingKey = makeSampleDemoSummary();
        delete missingKey.disclaimer;
        await writeFile(path.join(tempRoot, "missing-key.json"), JSON.stringify(missingKey), "utf8");
      }
      if (label === "non-utc timestamp") {
        const badTime = makeSampleDemoSummary();
        badTime.generated_at = "2027-01-01T15:55:00";
        await writeFile(path.join(tempRoot, "bad-time.json"), JSON.stringify(badTime), "utf8");
      }
      await assert.rejects(
        () =>
          execFileAsync(process.execPath, [path.join(projectRoot, "scripts/build.mjs"), ...args], {
            cwd: projectRoot,
          }),
        (err) => err && typeof err.code === "number" && err.code !== 0,
        `Expected build --demo --summary with ${label} to exit non-zero`,
      );
    }

    await assert.rejects(
      () =>
        buildModule.buildFrontend({
          demo: true,
          outputDir: path.join(tempRoot, "dist-unexpected-summary"),
          onBeforeVerify: async (dir) => {
            await writeFile(path.join(dir, "pipeline-summary.json"), "{}", "utf8");
          },
        }),
      /allowlist|unexpected/i,
    );
  } finally {
    await rm(tempRoot, { recursive: true, force: true });
  }
});

test("demo UI renders summary fallback, known WARN note, unexpected warning with check name, UTC time, and short SHA", async () => {
  const [appCode, modulesJson] = await Promise.all([
    readFile(path.join(frontendDir, "src/app.js"), "utf8"),
    readFile(path.join(frontendDir, "src/modules.json"), "utf8"),
  ]);
  const modules = JSON.parse(modulesJson);

  async function runAppWithSummary({ hasDemoSummary, summaryPayload, summaryStatus = 200 }) {
    const stub = createDomStub({ demoMode: true, hasDemoSummary });
    const fetchCalls = [];
    vm.runInNewContext(appCode, {
      document: stub.document,
      localStorage: { getItem: () => null, setItem: () => {} },
      fetch: async (url, options = {}) => {
        fetchCalls.push({ url, method: options.method || "GET" });
        if (url === "/src/modules.json") {
          return { ok: true, status: 200, json: async () => modules };
        }
        if (url === "/pipeline-summary.json") {
          if (summaryStatus !== 200) {
            return { ok: false, status: summaryStatus, json: async () => ({}) };
          }
          return { ok: true, status: 200, json: async () => summaryPayload };
        }
        throw new Error(`Unexpected fetch: ${url}`);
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
    for (let tick = 0; tick < 25; tick += 1) {
      await new Promise((resolve) => setImmediate(resolve));
    }
    return { ...stub, fetchCalls };
  }

  // Case 1: built without --summary -> heading + subtitle + "summary not bundled"
  const unbundled = await runAppWithSummary({ hasDemoSummary: false });
  assert.equal(unbundled.byId["pipeline-summary"].hidden, false);
  const unbundledText = collectNodeText(unbundled.byId["pipeline-summary"]);
  assert.match(unbundledText, /Pipeline Quality Summary/);
  assert.match(unbundledText, /openFDA sample → dbt → quality checks, re-run on every merge to main\./);
  assert.match(unbundledText, /summary not bundled/i);
  assert.deepEqual(unbundled.fetchCalls, [{ url: "/src/modules.json", method: "GET" }]);

  // Case 2: known fixture WARN checks -> heading above panel, Missing fields, WARN · expected, intentional note
  const knownWarn = await runAppWithSummary({
    hasDemoSummary: true,
    summaryPayload: makeSampleDemoSummary(),
  });
  const summarySection = knownWarn.byId["pipeline-summary"];
  assert.equal(summarySection.hidden, false);
  assert.equal(summarySection.children[0].className.includes("section-heading"), true);
  assert.equal(summarySection.children[1].className.includes("summary-panel"), true);
  assert.match(collectNodeText(summarySection.children[0]), /Pipeline Quality Summary/);
  assert.match(
    collectNodeText(summarySection.children[0]),
    /openFDA sample → dbt → quality checks, re-run on every merge to main\./,
  );
  const knownText = collectNodeText(summarySection);
  assert.match(knownText, /Missing fields/);
  assert.match(knownText, /openfda: 3 of 11/);
  assert.match(knownText, /warnings: 3 of 11/);
  assert.match(knownText, /1 unparsed date\b/);
  assert.doesNotMatch(knownText, /Missing \/ Unparsed/i);
  assert.match(knownText, /2027-01-01T15:55:00Z/);
  assert.match(knownText, /a810fd1/);
  assert.match(knownText, /openFDA/);
  assert.match(knownText, /not medical advice/i);
  assert.match(knownText, /fixture/i);
  assert.match(knownText, /malformed/i);
  assert.doesNotMatch(knownText, /unexpected warning/i);

  const knownRows = knownWarn.document.querySelectorAll(".summary-check-row");
  const findRowByCheckId = (rows, checkId) =>
    rows.find((row) => collectNodeText(row).includes(checkId));
  for (const checkId of [
    "jsonl_reconciliation",
    "missing_openfda_rate",
    "missing_warnings_rate",
    "unparsed_effective_date_rate",
    "dbt_test_results",
  ]) {
    const row = findRowByCheckId(knownRows, checkId);
    assert.ok(row, `Expected check row for ${checkId}`);
    assert.equal(row.children[0].textContent, "WARN · expected");
    assert.equal(row.children[0].classList.contains("warn-expected"), true);
    assert.equal(row.children[0].classList.contains("warn-unexpected"), false);
  }

  // Pluralization check for 0 and 2 unparsed dates
  const zeroUnparsed = await runAppWithSummary({
    hasDemoSummary: true,
    summaryPayload: makeSampleDemoSummary({ unparsedEffectiveDateCount: 0 }),
  });
  assert.match(collectNodeText(zeroUnparsed.byId["pipeline-summary"]), /0 unparsed dates\b/);
  const twoUnparsed = await runAppWithSummary({
    hasDemoSummary: true,
    summaryPayload: makeSampleDemoSummary({ unparsedEffectiveDateCount: 2 }),
  });
  assert.match(collectNodeText(twoUnparsed.byId["pipeline-summary"]), /2 unparsed dates\b/);

  // Case 3: unexpected WARN check -> shows "WARN" (prominent), while known checks keep "WARN · expected"
  const unexpectedSummary = makeSampleDemoSummary({
    checks: [
      ...makeSampleDemoSummary().checks,
      {
        check_id: "unexpected_schema_drift",
        category: "schema",
        status: "WARN",
        message: "Column variance observed",
      },
    ],
    warningSummary: {
      kind: "unexpected_warning",
      unexpected_checks: ["unexpected_schema_drift"],
      note: "Fixture run reported an unexpected warning in check(s): unexpected_schema_drift.",
    },
  });
  const unexpectedWarn = await runAppWithSummary({
    hasDemoSummary: true,
    summaryPayload: unexpectedSummary,
  });
  const unexpectedText = collectNodeText(unexpectedWarn.byId["pipeline-summary"]);
  assert.match(unexpectedText, /unexpected warning/i);
  assert.match(unexpectedText, /unexpected_schema_drift/);
  assert.doesNotMatch(unexpectedText, /intentionally includes malformed/i);
  const unexpectedRows = unexpectedWarn.document.querySelectorAll(".summary-check-row");
  const extraWarnRow = findRowByCheckId(unexpectedRows, "unexpected_schema_drift");
  assert.ok(extraWarnRow, "Expected row for unexpected_schema_drift");
  assert.equal(extraWarnRow.children[0].textContent, "WARN");
  assert.equal(extraWarnRow.children[0].classList.contains("warn-unexpected"), true);
  assert.equal(extraWarnRow.children[0].classList.contains("warn-expected"), false);
  const knownInMixedRow = findRowByCheckId(unexpectedRows, "missing_openfda_rate");
  assert.equal(knownInMixedRow.children[0].textContent, "WARN · expected");
  assert.equal(knownInMixedRow.children[0].classList.contains("warn-expected"), true);

  // Case 4: UI checks warn_tests allowlist directly -> dbt_test_results renders prominent "WARN"
  const unexpectedDbtWarn = await runAppWithSummary({
    hasDemoSummary: true,
    summaryPayload: makeSampleDemoSummary({
      warnTests: ["warn_malformed_raw_json_lines", "warn_unexpected_drift"],
    }),
  });
  const unexpectedDbtText = collectNodeText(unexpectedDbtWarn.byId["pipeline-summary"]);
  assert.match(unexpectedDbtText, /unexpected warning/i);
  assert.match(unexpectedDbtText, /warn_unexpected_drift/);
  assert.doesNotMatch(unexpectedDbtText, /intentionally includes malformed/i);
  const dbtMixedRows = unexpectedDbtWarn.document.querySelectorAll(".summary-check-row");
  const dbtRow = findRowByCheckId(dbtMixedRows, "dbt_test_results");
  assert.equal(dbtRow.children[0].textContent, "WARN");
  assert.equal(dbtRow.children[0].classList.contains("warn-unexpected"), true);

  // Case 5: bundled summary fetch returns 500 -> graceful fallback, modules still render
  const failedFetch = await runAppWithSummary({
    hasDemoSummary: true,
    summaryStatus: 500,
  });
  assert.equal(failedFetch.byId["pipeline-summary"].hidden, false);
  assert.match(collectNodeText(failedFetch.byId["pipeline-summary"]), /unavailable/i);
  assert.equal(failedFetch.byId.notice.hidden, true);
});

test("toolbar sits directly above Roadmap and filters/search work in both local and demo modes", async () => {
  const [html, css, appCode, modulesJson] = await Promise.all([
    readFile(path.join(frontendDir, "index.html"), "utf8"),
    readFile(path.join(frontendDir, "style.css"), "utf8"),
    readFile(path.join(frontendDir, "src/app.js"), "utf8"),
    readFile(path.join(frontendDir, "src/modules.json"), "utf8"),
  ]);
  const modules = JSON.parse(modulesJson);

  const statsPos = html.indexOf('class="stats"');
  const summaryPos = html.indexOf('id="pipeline-summary"');
  const toolbarPos = html.indexOf('class="toolbar"');
  const roadmapPos = html.indexOf("01 / ROADMAP");
  assert.ok(statsPos >= 0 && summaryPos > statsPos, "Expected #pipeline-summary after .stats");
  assert.ok(toolbarPos > summaryPos, "Expected .toolbar after #pipeline-summary");
  assert.ok(roadmapPos > toolbarPos, "Expected 01 / ROADMAP directly after .toolbar");

  // Narrow 375px and badge-column safeguards in CSS
  assert.match(css, /\.toolbar\s*\+\s*section\s*\{/);
  assert.match(css, /@media\s*\(max-width:\s*760px\)/);
  assert.match(css, /\.summary-check-row\s*\{[^}]*minmax\(0,\s*1fr\)/);

  for (const demoMode of [false, true]) {
    const stub = createDomStub({ demoMode, hasDemoSummary: demoMode });
    vm.runInNewContext(appCode, {
      document: stub.document,
      localStorage: { getItem: () => null, setItem: () => {} },
      fetch: async (url) => {
        if (url === "/src/modules.json") {
          return { ok: true, status: 200, json: async () => modules };
        }
        if (url === "/api/modules") {
          return { ok: true, status: 200, json: async () => ({ statuses: {} }) };
        }
        if (url === "/pipeline-summary.json") {
          return { ok: true, status: 200, json: async () => makeSampleDemoSummary() };
        }
        throw new Error(`Unexpected fetch: ${url}`);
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
    for (let tick = 0; tick < 25; tick += 1) {
      await new Promise((resolve) => setImmediate(resolve));
    }

    const filterButtons = stub.document.querySelectorAll(".filter");
    const moduleNodes = stub.document.querySelectorAll(".module-node");
    assert.equal(filterButtons.length, 4);
    assert.equal(moduleNodes.length, 16);

    const aiFilter = filterButtons.find((btn) => btn.dataset.filter === "ai-engineering");
    aiFilter.listeners.click();
    const visibleAfterAiFilter = moduleNodes
      .filter((node) => !node.classList.contains("dimmed"))
      .map((node) => node.dataset.id);
    assert.deepEqual(visibleAfterAiFilter, ["M08", "M09", "M10", "M11"]);

    const allFilter = filterButtons.find((btn) => btn.dataset.filter === "all");
    allFilter.listeners.click();
    stub.byId.search.listeners.input({ target: { value: "M01" } });
    const visibleAfterSearch = moduleNodes
      .filter((node) => !node.classList.contains("dimmed"))
      .map((node) => node.dataset.id);
    assert.deepEqual(visibleAfterSearch, ["M01"]);

    stub.byId.search.listeners.input({ target: { value: "" } });
    assert.equal(
      moduleNodes.filter((node) => !node.classList.contains("dimmed")).length,
      16,
    );
  }
});
