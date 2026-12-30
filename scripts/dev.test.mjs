import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { access, readFile } from "node:fs/promises";
import { createServer as createHttpServer } from "node:http";
import { createServer } from "node:net";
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

function createDomStub() {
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
