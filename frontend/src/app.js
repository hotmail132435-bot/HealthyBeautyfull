const TRACKS = {
  "data-engineering": { label: "Data Engineer", subtitle: "Data flows into the warehouse" },
  "ai-engineering": { label: "AI Engineer", subtitle: "Knowledge retrieval and verification" },
  shared: { label: "Shared", subtitle: "Foundation, analytics, safety, operations" },
};
const STATUS_ORDER = ["draft", "active", "frozen"];
const STATUS_LABELS = { draft: "Draft", active: "Active", frozen: "Frozen" };
const META_SKILLS = ["write-docs", "write-adr"];
const EXISTING_MODULE_DOCS = new Set(["docs/modules/M01/source-catalog.md"]);
const DEMO_SUMMARY_URL = "/pipeline-summary.json";
const KNOWN_FIXTURE_WARN_CHECKS = new Set([
  "jsonl_reconciliation",
  "missing_openfda_rate",
  "missing_warnings_rate",
  "unparsed_effective_date_rate",
  "dbt_test_results",
]);
const KNOWN_FIXTURE_DBT_WARN_TESTS = new Set([
  "warn_malformed_raw_json_lines",
  "warn_unparsed_effective_time",
]);
const DEMO_SUMMARY_SUBTITLE =
  "openFDA sample → dbt → quality checks, re-run on every merge to main.";
const FIXTURE_INTENTIONAL_WARN_NOTE =
  "Fixture dataset intentionally includes malformed JSON and missing-field rows to verify pipeline checks.";
const DEFAULT_SAMPLE_DISCLAIMER =
  "Sample offline fixture derived from openFDA drug labels; for pipeline demonstration only, not medical advice.";
const ROOT_FILES = [
  {
    group: "Repo root",
    name: "src/ · backend/",
    path: "src/ and backend/",
    summary: "Python source code and API server.",
    details: "src/ is organized into domain, application, infrastructure, and interfaces layers. Business rules stay out of the UI layer.",
    audience: "Developers",
  },
  {
    group: "Repo root",
    name: "frontend/",
    path: "frontend/",
    summary: "Web UI built with Node.js.",
    details: "Contains HTML, CSS, JavaScript, and roadmap metadata. Node.js serves dev mode and builds the static dist bundle.",
    audience: "Frontend developers",
  },
  {
    group: "Repo root",
    name: "dbt/",
    path: "dbt/",
    summary: "Warehouse transformation models.",
    details: "Follows raw -> staging -> marts with schema and singular tests.",
    audience: "Data Engineers",
  },
  {
    group: "Repo root",
    name: "evals/",
    path: "evals/",
    summary: "Golden sets and evaluation checks.",
    details: "Compares model or data quality outputs against golden sets; eval gates block regressions.",
    audience: "AI Engineers, CI",
  },
  {
    group: "Repo root",
    name: "ops/ · tests/",
    path: "ops/ and tests/",
    summary: "Operations and test suites.",
    details: "ops holds runbooks and monitoring; tests holds unit, integration, and UI checks.",
    audience: "DevOps, developers",
  },
  {
    group: "Repo root",
    name: ".github/workflows/",
    path: ".github/workflows/",
    summary: "CI/CD pipeline on GitHub Actions.",
    details: "Runs validate (lint, stdlib Python & Node tests, frontend/Docker builds), dbt-evals (DuckDB tests, dbt build, strict evals), publish (GHCR), and deploy-demo (static Workers demo on main).",
    audience: "Contributors, operators",
  },
  {
    group: "Shared structure",
    name: "docs/ · skills/",
    path: "docs/ and skills/",
    summary: "Separates explanatory docs from execution procedures (mostly planned).",
    details:
      "docs/modules/M01/source-catalog.md exists today alongside skills/meta/ placeholders (write-docs, write-adr); other module docs and skills/<track>/<module-id>/ folders are planned.",
    audience: "Everyone",
  },
];

const $ = (selector) => document.querySelector(selector);
const lanesElement = $("#lanes");
const detailElement = $("#module-detail");
const treeElement = $("#doc-tree");
const skillGroupsElement = $("#skills");
const fileListElement = $("#file-list");
const fileDetailElement = $("#file-detail");
const noticeElement = $("#notice");
const summaryElement = $("#pipeline-summary");
const isDemoMode = Boolean(
  document.querySelector('meta[name="healthbeauty-demo"][content="true"]'),
);
const hasDemoSummary = Boolean(
  document.querySelector('meta[name="healthbeauty-demo-summary"][content="true"]'),
);
let modules = [];
let selectedId = "M04";
let activeFilter = "all";
let query = "";
let apiReady = false;
let statuses = {};
let selectedFileKey = "root:0";

function showNotice(message) {
  noticeElement.textContent = message;
  noticeElement.hidden = false;
}

function clearNotice() {
  noticeElement.textContent = "";
  noticeElement.hidden = true;
}

function getUnexpectedDbtWarnTests(summary) {
  const warnTests = Array.isArray(summary.dbt_run_summary?.warn_tests)
    ? summary.dbt_run_summary.warn_tests
    : [];
  return warnTests.filter((name) => !KNOWN_FIXTURE_DBT_WARN_TESTS.has(name));
}

function isExpectedWarnCheck(check, summary) {
  if (!KNOWN_FIXTURE_WARN_CHECKS.has(check.check_id)) {
    return false;
  }
  if (check.check_id === "dbt_test_results") {
    const dbtWarnedCount = Number(summary.dbt_run_summary?.warned ?? 0);
    if (dbtWarnedCount === 0 || getUnexpectedDbtWarnTests(summary).length > 0) {
      return false;
    }
  }
  if (
    summary.warning_summary?.kind === "unexpected_warning" &&
    Array.isArray(summary.warning_summary.unexpected_checks) &&
    summary.warning_summary.unexpected_checks.some(
      (entry) =>
        typeof entry === "string" &&
        (entry === check.check_id || entry.startsWith(`${check.check_id} (`)),
    )
  ) {
    return false;
  }
  return true;
}

function classifySummaryWarnings(summary) {
  const checks = Array.isArray(summary.checks) ? summary.checks : [];
  const warnChecks = checks.filter((check) => check.status === "WARN");
  const unexpected = [];

  for (const check of warnChecks) {
    if (!isExpectedWarnCheck(check, summary)) {
      if (check.check_id === "dbt_test_results") {
        const unknownDbtTests = getUnexpectedDbtWarnTests(summary);
        unexpected.push(
          unknownDbtTests.length > 0
            ? `dbt_test_results (${unknownDbtTests.join(", ")})`
            : "dbt_test_results",
        );
      } else {
        unexpected.push(check.check_id);
      }
    }
  }

  if (
    summary.warning_summary?.kind === "unexpected_warning" &&
    Array.isArray(summary.warning_summary.unexpected_checks)
  ) {
    for (const extraName of summary.warning_summary.unexpected_checks) {
      if (typeof extraName === "string" && extraName.trim() && !unexpected.includes(extraName)) {
        unexpected.push(extraName);
      }
    }
  }

  if (unexpected.length > 0) {
    return {
      kind: "unexpected_warning",
      note: `Fixture run reported an unexpected warning in check(s): ${unexpected.join(", ")}.`,
    };
  }
  if (summary.overall_status === "WARN" || warnChecks.length > 0) {
    return {
      kind: "expected_fixture_warnings",
      note: FIXTURE_INTENTIONAL_WARN_NOTE,
    };
  }
  return { kind: "none", note: "" };
}

function formatUnparsedDateCount(count) {
  return `${count} unparsed ${count === 1 ? "date" : "dates"}`;
}

function makeSummaryHeading(badgeClass, badgeText) {
  const heading = document.createElement("div");
  heading.className = "section-heading summary-heading";
  const titleWrap = document.createElement("div");
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = "DEMO / PIPELINE EVAL";
  const title = document.createElement("h2");
  title.textContent = "Pipeline Quality Summary";
  const subtitle = document.createElement("p");
  subtitle.className = "muted summary-subtitle";
  subtitle.textContent = DEMO_SUMMARY_SUBTITLE;
  titleWrap.append(eyebrow, title, subtitle);

  const badge = document.createElement("span");
  badge.className = `summary-badge ${badgeClass}`;
  badge.textContent = badgeText;
  heading.append(titleWrap, badge);
  return heading;
}

function makeSummaryCard(labelText, valueContent, subText) {
  const card = document.createElement("article");
  card.className = "summary-card";
  const label = document.createElement("span");
  label.className = "summary-card-label";
  label.textContent = labelText;
  card.append(label);
  if (Array.isArray(valueContent)) {
    const lines = document.createElement("div");
    lines.className = "summary-card-lines";
    for (const lineText of valueContent) {
      const line = document.createElement("strong");
      line.className = "summary-card-line";
      line.textContent = lineText;
      lines.append(line);
    }
    card.append(lines);
  } else {
    const value = document.createElement("strong");
    value.textContent = valueContent;
    card.append(value);
  }
  const sub = document.createElement("p");
  sub.className = "summary-card-sub";
  sub.textContent = subText;
  card.append(sub);
  return card;
}

function renderDemoSummaryFallback(message) {
  if (!summaryElement) return;
  summaryElement.hidden = false;
  summaryElement.replaceChildren();

  const heading = makeSummaryHeading("neutral", "UNBUNDLED");

  const panel = document.createElement("article");
  panel.className = "panel summary-panel";
  const statusLine = document.createElement("p");
  statusLine.className = "summary-fallback";
  statusLine.textContent = message;
  const disclaimer = document.createElement("p");
  disclaimer.className = "summary-disclaimer";
  disclaimer.textContent = DEFAULT_SAMPLE_DISCLAIMER;
  panel.append(statusLine, disclaimer);

  summaryElement.append(heading, panel);
}

function renderDemoSummary(summary) {
  if (!summaryElement) return;
  summaryElement.hidden = false;
  summaryElement.replaceChildren();

  const heading = makeSummaryHeading(summary.overall_status.toLowerCase(), summary.overall_status);

  const panel = document.createElement("article");
  panel.className = "panel summary-panel";

  const meta = document.createElement("div");
  meta.className = "summary-meta";
  for (const [label, value] of [
    ["Dataset", summary.dataset_label],
    ["Generated (UTC)", summary.generated_at],
    ["Commit", summary.commit_sha],
  ]) {
    const pill = document.createElement("span");
    pill.className = "summary-meta-item";
    const strong = document.createElement("strong");
    strong.textContent = `${label}: `;
    pill.append(strong, document.createTextNode(value));
    meta.append(pill);
  }

  const raw = summary.raw_summary;
  const wh = summary.warehouse_metrics;
  const dbt = summary.dbt_run_summary;
  const golden = summary.golden_set;
  const metricsGrid = document.createElement("div");
  metricsGrid.className = "summary-metrics";
  metricsGrid.append(
    makeSummaryCard(
      "Raw -> Staging -> Mart",
      `${raw.raw_nonempty_lines} -> ${wh.stg_row_count} -> ${wh.mart_row_count}`,
      `${raw.raw_malformed_json_lines} malformed skipped`,
    ),
    makeSummaryCard(
      "dbt Tests",
      `${dbt.passed}/${dbt.total_tests} pass`,
      `${dbt.warned} warn, ${dbt.failed + dbt.errored} fail`,
    ),
    makeSummaryCard(
      "Golden Set",
      `${golden.passed_cases}/${golden.total_cases} pass`,
      `${wh.stg_distinct_set_id_count} distinct set_id(s)`,
    ),
    makeSummaryCard(
      "Missing fields",
      [
        `openfda: ${wh.missing_openfda_count} of ${wh.mart_row_count}`,
        `warnings: ${wh.missing_warnings_count} of ${wh.mart_row_count}`,
      ],
      formatUnparsedDateCount(wh.unparsed_effective_date_count),
    ),
  );

  panel.append(meta, metricsGrid);

  const warningState = classifySummaryWarnings(summary);
  if (warningState.note) {
    const warningNote = document.createElement("p");
    warningNote.className = `summary-alert ${warningState.kind === "unexpected_warning" ? "unexpected" : "expected"}`;
    warningNote.textContent = warningState.note;
    panel.append(warningNote);
  }

  const checkList = document.createElement("ul");
  checkList.className = "summary-checks";
  for (const check of summary.checks || []) {
    const row = document.createElement("li");
    row.className = "summary-check-row";
    const statusChip = document.createElement("span");
    if (check.status === "WARN") {
      const expected = isExpectedWarnCheck(check, summary);
      statusChip.className = `summary-check-status ${expected ? "warn-expected" : "warn-unexpected"}`;
      statusChip.textContent = expected ? "WARN · expected" : "WARN";
    } else {
      statusChip.className = `summary-check-status ${check.status.toLowerCase()}`;
      statusChip.textContent = check.status;
    }
    const name = document.createElement("code");
    name.textContent = check.check_id;
    const msg = document.createElement("span");
    msg.className = "summary-check-message";
    msg.textContent = check.message;
    row.append(statusChip, name, msg);
    checkList.append(row);
  }
  panel.append(checkList);

  const disclaimer = document.createElement("p");
  disclaimer.className = "summary-disclaimer";
  disclaimer.textContent = summary.disclaimer || DEFAULT_SAMPLE_DISCLAIMER;
  panel.append(disclaimer);

  summaryElement.append(heading, panel);
}

function currentStatus(module) {
  return statuses[module.id] || module.status;
}

function selectedModule() {
  return modules.find((module) => module.id === selectedId) || modules[0];
}

function searchableText(module) {
  return [
    module.id,
    module.slug,
    module.roadmap,
    module.output,
    ...module.skills,
    TRACKS[module.track].label,
  ].join(" ").toLocaleLowerCase("en");
}

function renderLanes() {
  lanesElement.replaceChildren();
  for (const [track, label, subtitle, ids] of [
    ["data-engineering", TRACKS["data-engineering"].label, TRACKS["data-engineering"].subtitle, modules.filter((m) => m.track === "data-engineering").map((m) => m.id)],
    ["ai-engineering", TRACKS["ai-engineering"].label, TRACKS["ai-engineering"].subtitle, modules.filter((m) => m.track === "ai-engineering").map((m) => m.id)],
    ["shared", TRACKS.shared.label, TRACKS.shared.subtitle, modules.filter((m) => m.track === "shared").map((m) => m.id)],
  ]) {
    const lane = document.createElement("article");
    lane.className = `lane ${track}`;
    const heading = document.createElement("div");
    heading.className = "lane-title";
    const title = document.createElement("h3");
    title.textContent = label;
    const caption = document.createElement("span");
    caption.textContent = subtitle;
    heading.append(title, caption);
    const flow = document.createElement("div");
    flow.className = "flow";
    for (const id of ids) {
      const module = modules.find((item) => item.id === id);
      const button = document.createElement("button");
      button.type = "button";
      button.className = "module-node";
      button.dataset.id = id;
      const status = document.createElement("i");
      status.setAttribute("aria-label", STATUS_LABELS[currentStatus(module)]);
      const code = document.createElement("strong");
      code.textContent = module.id;
      const name = document.createElement("span");
      name.textContent = module.slug;
      button.append(status, code, name);
      button.addEventListener("click", () => selectModule(module.id));
      flow.append(button);
    }
    lane.append(heading, flow);
    lanesElement.append(lane);
    if (track !== "shared") {
      const bridge = document.createElement("div");
      bridge.className = "bridge";
      bridge.textContent = track === "data-engineering"
        ? "↓ Data contracts DE ↔ AI · docs/01-architecture/data-contracts (planned)"
        : "↓ Verified outputs flow to analytics, serving, and operations";
      lanesElement.append(bridge);
    }
  }
  paintLanes();
}

function paintLanes() {
  for (const node of document.querySelectorAll(".module-node")) {
    const module = modules.find((item) => item.id === node.dataset.id);
    const matchesFilter = activeFilter === "all" || module.track === activeFilter;
    const matchesQuery = !query || searchableText(module).includes(query);
    node.classList.toggle("dimmed", !matchesFilter || !matchesQuery);
    node.classList.toggle("selected", module.id === selectedId);
    node.setAttribute("aria-pressed", String(module.id === selectedId));
    const status = node.querySelector("i");
    status.className = currentStatus(module);
    status.setAttribute("aria-label", STATUS_LABELS[currentStatus(module)]);
  }
  const activeCount = modules.filter((module) => currentStatus(module) === "active").length;
  $("#active-count").textContent = String(activeCount);
  $("#progress-bar").style.width = `${(activeCount / modules.length) * 100}%`;
}

function isExistingDocFile(module, file) {
  return EXISTING_MODULE_DOCS.has(`docs/modules/${module.id}/${file}`);
}

function moduleDocFiles(module) {
  const contractFile = module.track === "ai-engineering" ? "prompt-contract.md" : "data-contract.md";
  const planFile = module.track === "ai-engineering" ? "eval-plan.md" : "test-plan.md";
  return [
    "README.md",
    "spec.md",
    contractFile,
    "decisions.md",
    "runbook.md",
    planFile,
    "skills.md",
  ];
}

function renderModuleDetail() {
  const module = selectedModule();
  if (!module) return;
  detailElement.replaceChildren();
  const tag = document.createElement("span");
  tag.className = `track-tag ${module.track}`;
  tag.textContent = TRACKS[module.track].label;
  const title = document.createElement("h3");
  title.className = "detail-title";
  title.textContent = module.slug;
  const id = document.createElement("span");
  id.className = "detail-id";
  id.textContent = module.id;
  const roadmapLabel = document.createElement("p");
  roadmapLabel.className = "detail-label";
  roadmapLabel.textContent = "Roadmap stage";
  const roadmap = document.createElement("p");
  roadmap.className = "detail-copy";
  roadmap.textContent = module.roadmap;
  const outputLabel = document.createElement("p");
  outputLabel.className = "detail-label";
  outputLabel.textContent = "Input -> output";
  const output = document.createElement("p");
  output.className = "detail-copy";
  output.textContent = module.output;
  const skillsLabel = document.createElement("p");
  skillsLabel.className = "detail-label";
  skillsLabel.textContent = "Skills";
  const skills = document.createElement("div");
  skills.className = "skill-tags";
  for (const skill of module.skills) {
    const code = document.createElement("code");
    code.textContent = `skills/${module.track}/${module.id}/ (${skill}, planned)`;
    skills.append(code);
  }
  const statusRow = document.createElement("div");
  statusRow.className = "status-row";
  const statusText = document.createElement("p");
  statusText.append("Status: ");
  const statusValue = document.createElement("strong");
  statusValue.textContent = STATUS_LABELS[currentStatus(module)];
  statusText.append(statusValue);
  const button = document.createElement("button");
  button.type = "button";
  button.className = "action";
  if (isDemoMode) {
    button.disabled = true;
    button.dataset.readonly = "true";
    button.textContent = "Read-only demo";
  } else {
    button.disabled = !apiReady;
    button.textContent = apiReady ? "Cycle status" : "API disconnected";
    button.addEventListener("click", () => advanceStatus(module));
  }
  statusRow.append(statusText, button);
  detailElement.append(tag, title, id, roadmapLabel, roadmap, outputLabel, output, skillsLabel, skills, statusRow);
  renderDocTree(module);
  renderFileInfo();
}

function renderDocTree(module) {
  const allFiles = [...moduleDocFiles(module), ...module.docs];
  const lines = [
    `docs/modules/${module.id}/`,
    ...allFiles.map((file, index) => {
      const branch = index === allFiles.length - 1 ? "└── " : "├── ";
      const suffix = isExistingDocFile(module, file) ? "" : " (planned)";
      return `${branch}${file}${suffix}`;
    }),
  ];
  treeElement.textContent = lines.join("\n");
}

async function advanceStatus(module) {
  if (isDemoMode) return;
  const button = detailElement.querySelector(".action");
  const current = currentStatus(module);
  const next = STATUS_ORDER[(STATUS_ORDER.indexOf(current) + 1) % STATUS_ORDER.length];
  button.disabled = true;
  button.textContent = "Saving...";
  try {
    const response = await fetch(`/api/modules/${module.id}/status`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: next }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `API error (${response.status})`);
    statuses = result.statuses;
    clearNotice();
    paintLanes();
    renderModuleDetail();
  } catch (error) {
    showNotice(`Could not save status: ${error.message}`);
    button.disabled = false;
    button.textContent = "Retry save";
  }
}

function selectModule(id) {
  selectedId = id;
  renderModuleDetail();
  paintLanes();
}

function renderSkills() {
  skillGroupsElement.replaceChildren();
  const skillsByTrack = {
    "data-engineering": [],
    "ai-engineering": [],
    shared: [],
    meta: [],
  };
  for (const module of modules) {
    for (const skill of module.skills) skillsByTrack[module.track].push({ skill, module });
  }
  skillsByTrack.meta = META_SKILLS.map((skill) => ({ skill, module: modules.find((item) => item.id === "M00") }));
  const labels = {
    "data-engineering": "skills/data-engineering/ · 7 planned skills",
    "ai-engineering": "skills/ai-engineering/ · 8 planned skills",
    shared: "skills/shared/ · 5 planned skills",
    meta: "skills/meta/ · 2 placeholder skills (planned)",
  };
  for (const track of Object.keys(skillsByTrack)) {
    const group = document.createElement("article");
    group.className = `skill-group ${track}`;
    const heading = document.createElement("h3");
    heading.textContent = labels[track];
    const items = document.createElement("div");
    items.className = "skill-items";
    for (const { skill, module } of skillsByTrack[track]) {
      const button = document.createElement("button");
      button.className = "skill-pill";
      button.type = "button";
      button.append(document.createTextNode(`${skill} `));
      const marker = document.createElement("small");
      marker.textContent = track === "meta" ? "meta · planned" : `${module.id} · planned`;
      button.append(marker);
      button.addEventListener("click", () => selectModule(module.id));
      items.append(button);
    }
    group.append(heading, items);
    skillGroupsElement.append(group);
  }
}

function moduleFileItems(module) {
  const title = `Module: ${module.id} · ${module.slug}`;
  const primaryDoc = module.docs.find((file) => isExistingDocFile(module, file)) || module.docs[0];
  const formattedDocs = module.docs.map((file) =>
    isExistingDocFile(module, file) ? file : `${file} (planned)`,
  );
  const items = [
    { group: title, name: "README.md", path: "README.md", summary: "Module overview page.", details: "Documents goals, in-scope and out-of-scope boundaries, status, and owners.", audience: "Everyone" },
    { group: title, name: "spec.md", path: "spec.md", summary: "Business specification.", details: "Describes requirements, inputs/outputs, and rules. Source of truth for domain logic.", audience: "Module builders" },
    { group: title, name: "data-contract.md / prompt-contract.md", path: module.track === "ai-engineering" ? "prompt-contract.md" : "data-contract.md", summary: "Input/output contract with adjacent modules.", details: module.track === "ai-engineering" ? "Defines versioned prompts and output JSON schemas." : "Defines schemas, keys, and freshness SLAs.", audience: "Adjacent modules" },
    { group: title, name: "decisions.md", path: "decisions.md", summary: "Module decisions.", details: "Records choices, alternatives considered, and rationale. Major choices become architecture ADRs.", audience: "Reviewers" },
    { group: title, name: "runbook.md", path: "runbook.md", summary: "Operations runbook.", details: "Instructions for running, error handling, backfill, and rollback.", audience: "Operators" },
    { group: title, name: "test-plan.md / eval-plan.md", path: module.track === "ai-engineering" ? "eval-plan.md" : "test-plan.md", summary: "Verification plan.", details: module.track === "ai-engineering" ? "Golden sets, evaluation metrics, and merge gate thresholds." : "Unit/integration tests, data tests, and freshness checks.", audience: "CI and reviewers" },
    { group: title, name: "skills.md", path: "skills.md", summary: "Skill list for the module.", details: `Links to skills/${module.track}/${module.id}/ (${module.skills.join(", ")}, planned); does not duplicate business rules from spec.md.`, audience: "Agents and humans" },
    { group: title, name: "module docs", path: primaryDoc, summary: "Module-specific documentation.", details: `Includes ${formattedDocs.join(", ")}.`, audience: "Module contributors" },
  ];
  return items.map((item) => ({
    ...item,
    planned: !isExistingDocFile(module, item.path),
  }));
}

function getFileItems() {
  const module = selectedModule();
  return [...ROOT_FILES, ...moduleFileItems(module)];
}

function renderFileInfo() {
  const items = getFileItems();
  fileListElement.replaceChildren();
  let currentGroup = "";
  items.forEach((item, index) => {
    const key = index < ROOT_FILES.length ? `root:${index}` : `module:${moduleFileIndex(index)}`;
    if (item.group !== currentGroup) {
      currentGroup = item.group;
      const group = document.createElement("p");
      group.className = "file-group";
      group.textContent = currentGroup;
      fileListElement.append(group);
    }
    const button = document.createElement("button");
    button.type = "button";
    button.className = "file-button";
    button.textContent = item.name;
    button.classList.toggle("selected", key === selectedFileKey);
    button.setAttribute("aria-pressed", String(key === selectedFileKey));
    button.addEventListener("click", () => {
      selectedFileKey = key;
      renderFileInfo();
    });
    fileListElement.append(button);
  });
  const selectedIndex = selectedFileKey.startsWith("root:")
    ? Number(selectedFileKey.slice(5))
    : ROOT_FILES.length + Number(selectedFileKey.slice(7));
  const item = items[selectedIndex] || items[0];
  fileDetailElement.replaceChildren();
  const heading = document.createElement("h3");
  heading.textContent = item.name;
  const path = document.createElement("code");
  path.textContent = item.group.startsWith("Module:")
    ? `docs/modules/${selectedModule().id}/${item.path}${item.planned ? " (planned)" : ""}`
    : item.path;
  const definition = document.createElement("dl");
  for (const [term, description] of [["Summary", item.summary], ["Details", item.details], ["Audience", item.audience]]) {
    const dt = document.createElement("dt");
    dt.textContent = term;
    const dd = document.createElement("dd");
    dd.textContent = description;
    definition.append(dt, dd);
  }
  fileDetailElement.append(heading, path, definition);
}

function moduleFileIndex(itemIndex) {
  return itemIndex - ROOT_FILES.length;
}

function selectFilter(filter) {
  activeFilter = filter;
  for (const button of document.querySelectorAll(".filter")) {
    const selected = button.dataset.filter === filter;
    button.classList.toggle("selected", selected);
    button.setAttribute("aria-pressed", String(selected));
  }
  paintLanes();
}

function setTheme() {
  const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem("healthbeauty-theme", theme);
  } catch (error) {
    showNotice(`Could not save theme preference: ${error.message}`);
  }
}

async function initialize() {
  try {
    const response = await fetch("/src/modules.json");
    if (!response.ok) throw new Error(`Failed to load module data (${response.status})`);
    modules = await response.json();
    $("#module-count").textContent = String(modules.length);
    const skillCount = modules.reduce((count, module) => count + module.skills.length, META_SKILLS.length);
    $("#skill-count").textContent = String(skillCount);
  } catch (error) {
    showNotice(`Failed to load project map: ${error.message}`);
    return;
  }

  if (isDemoMode) {
    apiReady = false;
    statuses = {};
    if (hasDemoSummary) {
      try {
        const response = await fetch(DEMO_SUMMARY_URL);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const summary = await response.json();
        renderDemoSummary(summary);
      } catch {
        renderDemoSummaryFallback("Pipeline summary unavailable (failed to load bundled summary).");
      }
    } else {
      renderDemoSummaryFallback("Pipeline summary not bundled for this build.");
    }
  } else {
    try {
      const response = await fetch("/api/modules");
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || `API error (${response.status})`);
      statuses = result.statuses;
      apiReady = true;
    } catch (error) {
      showNotice(`API disconnected; showing default statuses without persistence. ${error.message}`);
    }
  }

  renderLanes();
  renderSkills();
  renderModuleDetail();
  $("#search").addEventListener("input", (event) => {
    query = event.target.value.trim().toLocaleLowerCase("en");
    paintLanes();
  });
  for (const button of document.querySelectorAll(".filter")) {
    button.addEventListener("click", () => selectFilter(button.dataset.filter));
  }
  $("#theme-toggle").addEventListener("click", setTheme);
  if (apiReady || isDemoMode) clearNotice();
}

try {
  const savedTheme = localStorage.getItem("healthbeauty-theme");
  if (savedTheme === "light" || savedTheme === "dark") document.documentElement.dataset.theme = savedTheme;
} catch (error) {
  showNotice(`Could not read theme preference: ${error.message}`);
}

initialize();
