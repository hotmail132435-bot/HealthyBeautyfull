import { copyFile, mkdir, readdir, readFile, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const projectRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const frontend = path.join(projectRoot, "frontend");
const sourceFiles = [
  ["index.html", "index.html"],
  ["style.css", "style.css"],
  ["src/app.js", "src/app.js"],
  ["src/modules.json", "src/modules.json"],
];

export const DEMO_ALLOWLIST = [
  "_headers",
  "index.html",
  "src/app.js",
  "src/modules.json",
  "style.css",
];

export const DEMO_CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self' https://fonts.googleapis.com",
  "font-src 'self' https://fonts.gstatic.com",
  "img-src 'self' data:",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
  "frame-ancestors 'none'",
].join("; ");

const DEMO_HEADERS = [
  "/*",
  "  X-Content-Type-Options: nosniff",
  "  Referrer-Policy: strict-origin-when-cross-origin",
  `  Content-Security-Policy: ${DEMO_CSP}`,
  "",
].join("\n");

function injectDemoMeta(html) {
  const metaTag = '<meta name="healthbeauty-demo" content="true" />';
  if (html.includes(metaTag)) return html;
  if (!html.includes("</head>")) {
    throw new Error("Expected </head> closing tag in frontend/index.html");
  }
  const eol = html.includes("\r\n") ? "\r\n" : "\n";
  return html.replace("</head>", `  ${metaTag}${eol}  </head>`);
}

export async function collectFiles(rootDir, prefix = "") {
  const entries = await readdir(rootDir, { withFileTypes: true });
  const files = [];
  for (const entry of entries) {
    const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
    const fullPath = path.join(rootDir, entry.name);
    if (entry.isDirectory()) {
      files.push(...(await collectFiles(fullPath, rel)));
    } else if (entry.isFile()) {
      files.push(rel);
    } else {
      throw new Error(`Unsupported non-file entry in demo output: ${rel}`);
    }
  }
  return files.sort();
}

export async function assertAllowedOutputFiles(rootDir, allowlist = DEMO_ALLOWLIST) {
  const allowed = new Set(allowlist);
  const actual = await collectFiles(rootDir);
  const unexpected = actual.filter((file) => !allowed.has(file));
  if (unexpected.length > 0) {
    throw new Error(
      `Demo build allowlist violation; unexpected file(s): ${unexpected.join(", ")}`,
    );
  }
  return actual;
}

export async function buildFrontend({ demo = false, outputDir, onBeforeVerify } = {}) {
  const output = outputDir ?? path.join(frontend, demo ? "dist-demo" : "dist");
  await rm(output, { recursive: true, force: true });
  await mkdir(output, { recursive: true });

  for (const [source, destination] of sourceFiles) {
    const sourcePath = path.join(frontend, source);
    const destinationPath = path.join(output, destination);
    await mkdir(path.dirname(destinationPath), { recursive: true });
    if (demo && destination === "index.html") {
      const html = await readFile(sourcePath, "utf8");
      await writeFile(destinationPath, injectDemoMeta(html), "utf8");
    } else {
      await copyFile(sourcePath, destinationPath);
    }
  }

  let fileCount = sourceFiles.length;
  if (demo) {
    await writeFile(path.join(output, "_headers"), DEMO_HEADERS, "utf8");
    if (onBeforeVerify) {
      await onBeforeVerify(output);
    }
    const verified = await assertAllowedOutputFiles(output, DEMO_ALLOWLIST);
    fileCount = verified.length;
  }

  return { output, fileCount };
}

const isEntryPoint =
  Boolean(process.argv[1]) &&
  import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href;

if (isEntryPoint) {
  const args = process.argv.slice(2);
  const unknown = args.filter((arg) => arg !== "--demo");
  if (unknown.length > 0) {
    console.error(`Unknown build argument(s): ${unknown.join(", ")}`);
    process.exit(2);
  }
  const demo = args.includes("--demo");
  const { output, fileCount } = await buildFrontend({ demo });
  console.log(
    `Built ${fileCount} frontend files into ${path.relative(projectRoot, output)}.`,
  );
}
