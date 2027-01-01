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

const BASE_DEMO_ALLOWLIST = [
  "_headers",
  "index.html",
  "src/app.js",
  "src/modules.json",
  "style.css",
];

export const DEMO_ALLOWLIST = [
  "_headers",
  "index.html",
  "pipeline-summary.json",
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

const SUMMARY_TOP_KEYS = [
  "schema_version",
  "dataset_label",
  "overall_status",
  "generated_at",
  "commit_sha",
  "raw_summary",
  "warehouse_metrics",
  "dbt_run_summary",
  "golden_set",
  "checks",
  "warning_summary",
  "disclaimer",
];

const RAW_SUMMARY_KEYS = [
  "raw_nonempty_lines",
  "raw_valid_json_lines",
  "raw_malformed_json_lines",
  "raw_distinct_set_id_count",
];

const WAREHOUSE_METRIC_KEYS = [
  "stg_row_count",
  "stg_distinct_set_id_count",
  "mart_row_count",
  "missing_openfda_count",
  "missing_warnings_count",
  "unparsed_effective_date_count",
];

const DBT_SUMMARY_KEYS = [
  "found",
  "total_tests",
  "passed",
  "warned",
  "failed",
  "errored",
  "skipped",
  "not_executed",
  "warn_tests",
];

const GOLDEN_SET_KEYS = ["passed_cases", "total_cases"];
const CHECK_KEYS = ["check_id", "category", "status", "message"];
const WARNING_SUMMARY_KEYS = ["kind", "unexpected_checks", "note"];

function assertExactKeys(obj, expectedKeys, label) {
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) {
    throw new Error(`Expected object for ${label}`);
  }
  const actual = Object.keys(obj).sort();
  const expected = [...expectedKeys].sort();
  if (actual.length !== expected.length || actual.some((key, idx) => key !== expected[idx])) {
    throw new Error(
      `Invalid schema keys for ${label}: expected [${expected.join(", ")}], got [${actual.join(", ")}]`,
    );
  }
}

function assertNonNegInt(value, label) {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) {
    throw new Error(`Expected non-negative integer for ${label}`);
  }
}

function assertStringArray(value, label) {
  if (!Array.isArray(value) || value.some((item) => typeof item !== "string" || !item.trim())) {
    throw new Error(`Expected array of non-empty strings for ${label}`);
  }
}

export function validateDemoSummary(payload) {
  assertExactKeys(payload, SUMMARY_TOP_KEYS, "pipeline-summary");
  if (payload.schema_version !== 1) {
    throw new Error(`Unsupported pipeline-summary schema_version: ${payload.schema_version}`);
  }
  if (typeof payload.dataset_label !== "string" || !/^[A-Za-z0-9._-]+$/.test(payload.dataset_label)) {
    throw new Error("Invalid pipeline-summary dataset_label");
  }
  if (!["PASS", "WARN", "FAIL"].includes(payload.overall_status)) {
    throw new Error(`Invalid pipeline-summary overall_status: ${payload.overall_status}`);
  }
  if (
    typeof payload.generated_at !== "string" ||
    !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(payload.generated_at)
  ) {
    throw new Error(`Invalid UTC generated_at in pipeline-summary: ${payload.generated_at}`);
  }
  if (
    typeof payload.commit_sha !== "string" ||
    !(payload.commit_sha === "unknown" || /^[0-9a-f]{7,12}$/.test(payload.commit_sha))
  ) {
    throw new Error(`Invalid short commit_sha in pipeline-summary: ${payload.commit_sha}`);
  }
  if (typeof payload.disclaimer !== "string" || !payload.disclaimer.trim()) {
    throw new Error("Invalid pipeline-summary disclaimer");
  }

  assertExactKeys(payload.raw_summary, RAW_SUMMARY_KEYS, "raw_summary");
  for (const key of RAW_SUMMARY_KEYS) {
    assertNonNegInt(payload.raw_summary[key], `raw_summary.${key}`);
  }

  assertExactKeys(payload.warehouse_metrics, WAREHOUSE_METRIC_KEYS, "warehouse_metrics");
  for (const key of WAREHOUSE_METRIC_KEYS) {
    assertNonNegInt(payload.warehouse_metrics[key], `warehouse_metrics.${key}`);
  }

  assertExactKeys(payload.dbt_run_summary, DBT_SUMMARY_KEYS, "dbt_run_summary");
  if (typeof payload.dbt_run_summary.found !== "boolean") {
    throw new Error("Expected boolean for dbt_run_summary.found");
  }
  for (const key of DBT_SUMMARY_KEYS.slice(1, -1)) {
    assertNonNegInt(payload.dbt_run_summary[key], `dbt_run_summary.${key}`);
  }
  assertStringArray(payload.dbt_run_summary.warn_tests, "dbt_run_summary.warn_tests");

  assertExactKeys(payload.golden_set, GOLDEN_SET_KEYS, "golden_set");
  for (const key of GOLDEN_SET_KEYS) {
    assertNonNegInt(payload.golden_set[key], `golden_set.${key}`);
  }

  if (!Array.isArray(payload.checks)) {
    throw new Error("Expected array for checks");
  }
  for (const [idx, check] of payload.checks.entries()) {
    assertExactKeys(check, CHECK_KEYS, `checks[${idx}]`);
    for (const key of CHECK_KEYS) {
      if (typeof check[key] !== "string" || !check[key].trim()) {
        throw new Error(`Expected non-empty string for checks[${idx}].${key}`);
      }
    }
    if (!["PASS", "WARN", "FAIL", "SKIP"].includes(check.status)) {
      throw new Error(`Invalid status in checks[${idx}]: ${check.status}`);
    }
  }

  assertExactKeys(payload.warning_summary, WARNING_SUMMARY_KEYS, "warning_summary");
  if (!["none", "expected_fixture_warnings", "unexpected_warning"].includes(payload.warning_summary.kind)) {
    throw new Error(`Invalid warning_summary.kind: ${payload.warning_summary.kind}`);
  }
  assertStringArray(
    payload.warning_summary.unexpected_checks,
    "warning_summary.unexpected_checks",
  );
  if (typeof payload.warning_summary.note !== "string") {
    throw new Error("Expected string for warning_summary.note");
  }

  return payload;
}

function injectDemoMeta(html, { includeSummary = false } = {}) {
  const metaTags = ['<meta name="healthbeauty-demo" content="true" />'];
  if (includeSummary) {
    metaTags.push('<meta name="healthbeauty-demo-summary" content="true" />');
  }
  const missingTags = metaTags.filter((tag) => !html.includes(tag));
  if (missingTags.length === 0) return html;
  if (!html.includes("</head>")) {
    throw new Error("Expected </head> closing tag in frontend/index.html");
  }
  const eol = html.includes("\r\n") ? "\r\n" : "\n";
  const block = missingTags.map((tag) => `  ${tag}`).join(eol);
  return html.replace("</head>", `${block}${eol}  </head>`);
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

async function loadValidatedSummary(summaryPath) {
  const raw = await readFile(summaryPath, "utf8");
  const parsed = JSON.parse(raw);
  return validateDemoSummary(parsed);
}

export async function buildFrontend({
  demo = false,
  outputDir,
  summaryPath,
  onBeforeVerify,
} = {}) {
  if (summaryPath && !demo) {
    throw new Error("summaryPath option requires demo mode (--demo)");
  }

  const validatedSummary = demo && summaryPath ? await loadValidatedSummary(summaryPath) : null;
  const output = outputDir ?? path.join(frontend, demo ? "dist-demo" : "dist");
  await rm(output, { recursive: true, force: true });
  await mkdir(output, { recursive: true });

  for (const [source, destination] of sourceFiles) {
    const sourcePath = path.join(frontend, source);
    const destinationPath = path.join(output, destination);
    await mkdir(path.dirname(destinationPath), { recursive: true });
    if (demo && destination === "index.html") {
      const html = await readFile(sourcePath, "utf8");
      await writeFile(
        destinationPath,
        injectDemoMeta(html, { includeSummary: Boolean(validatedSummary) }),
        "utf8",
      );
    } else {
      await copyFile(sourcePath, destinationPath);
    }
  }

  let fileCount = sourceFiles.length;
  if (demo) {
    await writeFile(path.join(output, "_headers"), DEMO_HEADERS, "utf8");
    if (validatedSummary) {
      await writeFile(
        path.join(output, "pipeline-summary.json"),
        `${JSON.stringify(validatedSummary, null, 2)}\n`,
        "utf8",
      );
    }
    if (onBeforeVerify) {
      await onBeforeVerify(output);
    }
    const allowlist = validatedSummary ? DEMO_ALLOWLIST : BASE_DEMO_ALLOWLIST;
    const verified = await assertAllowedOutputFiles(output, allowlist);
    fileCount = verified.length;
  }

  return { output, fileCount };
}

function parseCliArgs(argv) {
  let demo = false;
  let summaryPath;
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--demo") {
      demo = true;
    } else if (arg === "--summary") {
      const next = argv[i + 1];
      if (!next || next.startsWith("--")) {
        throw new Error("--summary requires a file path");
      }
      summaryPath = next;
      i += 1;
    } else if (arg.startsWith("--summary=")) {
      const value = arg.slice("--summary=".length);
      if (!value) {
        throw new Error("--summary requires a non-empty file path");
      }
      summaryPath = value;
    } else {
      throw new Error(`Unknown build argument: ${arg}`);
    }
  }
  if (summaryPath && !demo) {
    throw new Error("--summary can only be used together with --demo");
  }
  return { demo, summaryPath };
}

const isEntryPoint =
  Boolean(process.argv[1]) &&
  import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href;

if (isEntryPoint) {
  let parsedArgs;
  try {
    parsedArgs = parseCliArgs(process.argv.slice(2));
  } catch (error) {
    console.error(error.message);
    process.exit(2);
  }

  try {
    const { output, fileCount } = await buildFrontend(parsedArgs);
    console.log(
      `Built ${fileCount} frontend files into ${path.relative(projectRoot, output)}.`,
    );
  } catch (error) {
    console.error(error.message);
    process.exit(1);
  }
}
