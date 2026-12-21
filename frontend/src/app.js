const TRACKS = {
  "data-engineering": { label: "Data Engineer", subtitle: "Dữ liệu đi vào kho" },
  "ai-engineering": { label: "AI Engineer", subtitle: "Tri thức và kiểm chứng" },
  shared: { label: "Chung", subtitle: "Nền tảng, phân tích, an toàn, vận hành" },
};
const STATUS_ORDER = ["draft", "active", "frozen"];
const STATUS_LABELS = { draft: "Draft", active: "Active", frozen: "Frozen" };
const META_SKILLS = ["module-doc-writer", "adr-writer"];
const ROOT_FILES = [
  {
    group: "Gốc repo",
    name: "src/ · backend/",
    path: "src/ và backend/",
    summary: "Mã nguồn Python của hệ thống và API.",
    details: "Tổ chức theo domain, application, infrastructure, interfaces và shared. Quy tắc nghiệp vụ không nên bị lặp lại ở lớp giao diện.",
    audience: "Lập trình viên",
  },
  {
    group: "Gốc repo",
    name: "frontend/",
    path: "frontend/",
    summary: "Giao diện web được build bằng Node.js.",
    details: "Chứa HTML, CSS, JavaScript và dữ liệu roadmap. Node.js phục vụ chế độ phát triển và tạo bản build tĩnh.",
    audience: "Frontend developer",
  },
  {
    group: "Gốc repo",
    name: "dbt/",
    path: "dbt/",
    summary: "Các model biến đổi dữ liệu trong warehouse.",
    details: "Luồng dự kiến raw → staging → intermediate → marts, kèm test schema và freshness.",
    audience: "Data Engineer",
  },
  {
    group: "Gốc repo",
    name: "evals/",
    path: "evals/",
    summary: "Golden set và điểm số đánh giá.",
    details: "So sánh phiên bản prompt hoặc model; eval gate có thể chặn merge khi chất lượng giảm.",
    audience: "AI Engineer, CI",
  },
  {
    group: "Gốc repo",
    name: "ops/ · tests/",
    path: "ops/ và tests/",
    summary: "Vận hành và kiểm thử.",
    details: "ops dành cho triển khai và giám sát; tests dành cho unit, integration và kiểm thử giao diện.",
    audience: "DevOps, lập trình viên",
  },
  {
    group: "Gốc repo",
    name: ".github/workflows/",
    path: ".github/workflows/",
    summary: "Pipeline CI/CD chạy trên GitHub Actions.",
    details: "Chạy test Python, kiểm tra dữ liệu, build giao diện Node.js và build Docker image.",
    audience: "Người đóng góp, người vận hành",
  },
  {
    group: "Cấu trúc chung",
    name: "docs/ · skills/",
    path: "docs/ và skills/",
    summary: "Tách tri thức giải thích khỏi quy trình thực hiện.",
    details: "docs trả lời cái gì và vì sao; skills hướng dẫn làm thế nào. Mỗi module liên kết tới tài liệu và skill liên quan.",
    audience: "Mọi người",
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
  ].join(" ").toLocaleLowerCase("vi");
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
        ? "↓ Hợp đồng dữ liệu DE ↔ AI · docs/01-architecture/data-contracts"
        : "↓ Kết quả kiểm chứng đi tới phân tích, phục vụ và vận hành";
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
  roadmapLabel.textContent = "Chặng roadmap";
  const roadmap = document.createElement("p");
  roadmap.className = "detail-copy";
  roadmap.textContent = module.roadmap;
  const outputLabel = document.createElement("p");
  outputLabel.className = "detail-label";
  outputLabel.textContent = "Đầu vào → đầu ra";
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
    code.textContent = `skills/${skill}/SKILL.md`;
    skills.append(code);
  }
  const statusRow = document.createElement("div");
  statusRow.className = "status-row";
  const statusText = document.createElement("p");
  statusText.append("Trạng thái: ");
  const statusValue = document.createElement("strong");
  statusValue.textContent = STATUS_LABELS[currentStatus(module)];
  statusText.append(statusValue);
  const button = document.createElement("button");
  button.type = "button";
  button.className = "action";
  button.disabled = !apiReady;
  button.textContent = apiReady ? "Chuyển trạng thái" : "API chưa kết nối";
  button.addEventListener("click", () => advanceStatus(module));
  statusRow.append(statusText, button);
  detailElement.append(tag, title, id, roadmapLabel, roadmap, outputLabel, output, skillsLabel, skills, statusRow);
  renderDocTree(module);
  renderFileInfo();
}

function renderDocTree(module) {
  const files = moduleDocFiles(module);
  const lines = [
    `docs/modules/${module.id}-${module.slug}/`,
    ...files.map((file, index) => `${index === files.length - 1 ? "└── " : "├── "}${file}`),
    "└── notes/",
    ...module.docs.map((file, index) => `    ${index === module.docs.length - 1 ? "└── " : "├── "}${file}`),
  ];
  treeElement.textContent = lines.join("\n");
}

async function advanceStatus(module) {
  const button = detailElement.querySelector(".action");
  const current = currentStatus(module);
  const next = STATUS_ORDER[(STATUS_ORDER.indexOf(current) + 1) % STATUS_ORDER.length];
  button.disabled = true;
  button.textContent = "Đang lưu…";
  try {
    const response = await fetch(`/api/modules/${module.id}/status`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: next }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `Lỗi API (${response.status})`);
    statuses = result.statuses;
    clearNotice();
    paintLanes();
    renderModuleDetail();
  } catch (error) {
    showNotice(`Không lưu được trạng thái: ${error.message}`);
    button.disabled = false;
    button.textContent = "Thử lưu lại";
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
    "data-engineering": "data-engineering/ · 7 skills",
    "ai-engineering": "ai-engineering/ · 8 skills",
    shared: "shared/ · 5 skills",
    meta: "meta/ · 2 skills",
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
      marker.textContent = module.id;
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
  return [
    { group: title, name: "README.md", path: "README.md", summary: "Trang đầu của module.", details: "Ghi mục tiêu, phạm vi, phần ngoài phạm vi, trạng thái và người phụ trách.", audience: "Mọi người" },
    { group: title, name: "spec.md", path: "spec.md", summary: "Đặc tả nghiệp vụ.", details: "Mô tả yêu cầu, đầu vào/đầu ra và quy tắc. Đây là nguồn chuẩn của luật nghiệp vụ.", audience: "Người xây module" },
    { group: title, name: "data-contract.md / prompt-contract.md", path: module.track === "ai-engineering" ? "prompt-contract.md" : "data-contract.md", summary: "Hợp đồng vào/ra với module liền kề.", details: module.track === "ai-engineering" ? "Định nghĩa prompt có phiên bản và schema JSON đầu ra." : "Định nghĩa schema, khóa dữ liệu và freshness SLA.", audience: "Module liền kề" },
    { group: title, name: "decisions.md", path: "decisions.md", summary: "Quyết định của module.", details: "Ghi lựa chọn, phương án đã cân nhắc và lý do. Quyết định lớn chuyển thành ADR cấp kiến trúc.", audience: "Người duyệt" },
    { group: title, name: "runbook.md", path: "runbook.md", summary: "Sổ tay vận hành.", details: "Hướng dẫn chạy, xử lý lỗi, backfill và rollback.", audience: "Người vận hành" },
    { group: title, name: "test-plan.md / eval-plan.md", path: module.track === "ai-engineering" ? "eval-plan.md" : "test-plan.md", summary: "Kế hoạch kiểm thử.", details: module.track === "ai-engineering" ? "Golden set, chỉ số đánh giá và ngưỡng chặn merge." : "Unit/integration test, kiểm tra dữ liệu và freshness.", audience: "CI và người duyệt" },
    { group: title, name: "skills.md", path: "skills.md", summary: "Danh sách skill dùng cho module.", details: `Liên kết tới ${module.skills.join(", ")}; không sao chép luật nghiệp vụ từ spec.md.`, audience: "Agent và người" },
    { group: title, name: "notes/", path: "notes/", summary: "Tài liệu chuyên biệt của module.", details: `Gồm ${module.docs.join(", ")}.`, audience: "Thành viên module" },
  ];
}

function getFileItems() {
  const module = selectedModule();
  return [...ROOT_FILES, ...moduleFileItems(module)];
}

function renderFileInfo() {
  const items = getFileItems();
  if (!items.some((item) => item.key === selectedFileKey)) selectedFileKey = "root:0";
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
    ? `docs/modules/${selectedModule().id}-${selectedModule().slug}/${item.path}`
    : item.path;
  const definition = document.createElement("dl");
  for (const [term, description] of [["Mô tả", item.summary], ["Nội dung", item.details], ["Ai sử dụng", item.audience]]) {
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
    showNotice(`Không lưu được tùy chọn giao diện: ${error.message}`);
  }
}

async function initialize() {
  try {
    const response = await fetch("/src/modules.json");
    if (!response.ok) throw new Error(`Không tải được dữ liệu module (${response.status})`);
    modules = await response.json();
    $("#module-count").textContent = String(modules.length);
    const skillCount = modules.reduce((count, module) => count + module.skills.length, META_SKILLS.length);
    $("#skill-count").textContent = String(skillCount);
  } catch (error) {
    showNotice(`Không tải được bản đồ dự án: ${error.message}`);
    return;
  }

  try {
    const response = await fetch("/api/modules");
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `Lỗi API (${response.status})`);
    statuses = result.statuses;
    apiReady = true;
  } catch (error) {
    showNotice(`API chưa kết nối; trạng thái chỉ hiển thị mặc định và chưa thể lưu. ${error.message}`);
  }

  renderLanes();
  renderSkills();
  renderModuleDetail();
  $("#search").addEventListener("input", (event) => {
    query = event.target.value.trim().toLocaleLowerCase("vi");
    paintLanes();
  });
  for (const button of document.querySelectorAll(".filter")) {
    button.addEventListener("click", () => selectFilter(button.dataset.filter));
  }
  $("#theme-toggle").addEventListener("click", setTheme);
  if (apiReady) clearNotice();
}

try {
  const savedTheme = localStorage.getItem("healthbeauty-theme");
  if (savedTheme === "light" || savedTheme === "dark") document.documentElement.dataset.theme = savedTheme;
} catch (error) {
  showNotice(`Không đọc được tùy chọn giao diện: ${error.message}`);
}

initialize();
