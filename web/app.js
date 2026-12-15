/* 提示词优化实验室 本地版界面（优化1.0）。
   主线为六步流程：准备材料 → 确认怎么评 → 原始测评 → 自动优化 → 用新例子验证；
   原内部模块（标注/评价器/实验配置等）归入"高级功能"。
   所有动态内容经 esc() 转义后渲染（TC051：恶意HTML不执行）。 */
"use strict";

const API = "/workflow-api/v1";
const state = { projects: [], pid: null, templates: {} };
const FLOW_STEPS = [
  { key: "prepare", name: "说清要改什么", page: "materials" },
  { key: "confirm_eval", name: "准备例子并确认怎么评", page: "evaluate" },
  { key: "baseline", name: "看清原版的问题", page: "baseline" },
  { key: "optimize", name: "自动找更好的版本", page: "optimize" },
  { key: "verify", name: "用新例子验证", page: "verify" },
  { key: "decide", name: "决定是否使用", page: "decide" },
];
const FLOW_PAGE = Object.fromEntries(FLOW_STEPS.map(s => [s.key, s.page]));
const PAGES = {};

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g,
    c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
async function api(method, path, body, headers) {
  const opt = { method, headers: Object.assign({"Content-Type": "application/json"}, headers || {}) };
  if (body !== undefined) opt.body = JSON.stringify(body);
  const res = await fetch(API + path, opt);
  let data = null;
  try { data = await res.json(); } catch (e) { data = {}; }
  if (!res.ok) {
    const msg = data?.message ? data.message + (data.code ? `（诊断码：${data.code}）` : "") : `请求失败，请重试（HTTP ${res.status}）`;
    const err = new Error(msg); err.body = data; throw err;
  }
  return data;
}
function toast(msg, isErr) {
  const t = document.getElementById("toast");
  t.textContent = msg; t.className = isErr ? "err" : "";
  t.classList.remove("hidden");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.add("hidden"), 5200);
}
function pill(text, cls) { return `<span class="pill ${cls || ""}">${esc(text)}</span>`; }
function errText(e) {
  const fe = e.body && e.body.field_errors
    ? "\n" + Object.entries(e.body.field_errors).map(([k, v]) => `${k}: ${v}`).join("\n") : "";
  return e.message + fe;
}
/* 统一显示：本地时间 / 中文来源 / 中文任务名（避免内部标识直接暴露给用户） */
function fmtTime(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (isNaN(d)) return String(iso);
  const p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function originLabel(o) {
  return { manual: "人工", optimizer: "优化候选", trial: "试用" }[o] || (o === "人工" ? o : "人工");
}
const TASK_LABELS = {
  student_feedback: "学员作答点评", question_explain: "题目解析",
  article_title: "公众号标题", article_framework: "文章框架",
};
function taskLabel(p) {
  return (p.contract && p.contract.label) || TASK_LABELS[p.task_type] || p.task_type;
}
function cleanNote(t) {
  // 后端 note 里的内部规范编号（§9.2 / TC043 等）对用户没有意义，统一隐藏
  return String(t == null ? "" : t)
    .replace(/（?\s*§[^）]*）?/g, "")
    .replace(/（?\s*TC\d+[^）]*）?/g, "")
    .replace(/\s{2,}/g, " ")
    .trim();
}

/* Main and standalone views open the same modal component. */
function uiConfirm(options) { return PromptDialog.confirm(options); }

/* ---------------- 术语：页面内虚线词悬停即解释 + 名词解释页 ---------------- */
const GLOSSARY = [
  ["项目", "针对一个具体业务场景（如“学员作答点评”）建立的长期优化工作区。", "反复优化时，材料、标准和版本都能在同一个项目里积累与复用。"],
  ["输入字段", "每次调用执行 AI 时要提供给它的信息（题目、学员答案等）。", "提示词里用 {{字段名}} 引用它们，系统按案例逐条替换成真实内容。"],
  ["评价专用字段", "只给评价用的资料（参考答案、专家批注等）。", "系统保证它们永远不会发给执行 AI，防止它照着参考答案作答。"],
  ["优化目标", "你现在最不满意的地方、希望改善的方向，自由描述。", "没有明确目标，优化就只能盲目提分，无法针对真正的问题。"],
  ["基线", "你当前正在使用的提示词版本。", "所有“变好了吗”的比较都以它为起点，改坏了能随时退回。"],
  ["候选", "系统在优化中改写出的新版本提示词。", "只有通过底线检查（原会的不退步、严重错误不增加）才有资格被保留。"],
  ["保留 / 淘汰", "每轮改写后系统对候选的取舍决定。", "全部写出具体依据（提升多少、有无回退），可追溯、可复核。"],
  ["开发集", "系统反复用来测试和改写的案例，相当于“练习题”。", "让系统从真实案例中学习问题模式，而不是凭空想象。"],
  ["封存测试集", "优化期间系统接触不到的案例，相当于“考题”。", "防止只是把练习题背会了；最后用它检验是否真的变好。"],
  ["冻结切分", "把案例分组锁定：同一来源不会既当练习题又当考题。", "保证独立检验的公正性；锁定后本批案例不可换组。"],
  ["评价标准", "“怎样算好”的具体规定：检查维度与 0-3 分锚点。", "由你确认后发布，系统优化期间不会私自更改成功标准。"],
  ["评价器", "按评价标准给输出打分的模型或流程。", "标准或模型变化后会标记过期，需重新校准才能继续批量使用。"],
  ["专家意见", "人工指出的具体问题（保留原话与期望表现）。", "这是优化最直接的依据，比笼统的分数更能指明改法。"],
  ["ABCD 评级", "单个案例的改善分级：A 全解决 / B 部分解决 / C 未解决 / D 出现新问题。", "统一沟通口径，同时展示原问题改善与新增问题两个维度。"],
  ["原始测评", "优化前把基线在开发集上完整测一遍。", "先摸清现状、拿到带证据的问题清单，优化才有明确靶子。"],
  ["独立验证", "用封存考题对候选与基线做最终对照测试。", "通过才有“验证有效”；没通过或证据不足都会如实显示。"],
  ["账本与预算", "每次模型调用的用量与费用记录。", "花费透明可控：预算耗尽自动暂停，验证预留单独保护。"],
  ["演示模式", "内置离线模拟供应商（无需 API Key）。", "不花一分钱就能跑通全部流程、看懂每一步在做什么。"],
];
function term(k) {
  const d = GLOSSARY.find(g => g[0] === k);
  return `<span class="term" title="${esc(d ? d[1] : k)}">${esc(k)}</span>`;
}
function secondaryHeading(title) { return `<h2 class="sec-heading">${esc(title)}</h2>`; }
function secondaryEmpty(title, note) {
  return `<div class="empty sec-empty"><b>${esc(title)}</b>${note ? `<p>${esc(note)}</p>` : ""}</div>`;
}
function secondaryTable(label, headers, body, classes = "") {
  return `<table class="sec-table ${classes}" aria-label="${esc(label)}">
    <thead><tr>${headers.map(title => `<th scope="col">${esc(title)}</th>`).join("")}</tr></thead>
    <tbody>${body}</tbody></table>`;
}
function secondaryField(id, title, control) {
  return `<div class="sec-field"><label for="${esc(id)}">${esc(title)}</label>${control}</div>`;
}
function pageGlossary() {
  setMain(`<header class="project-head sec-page-head"><div class="project-caption"><h1>名词解释</h1>
    <p class="sub">页面里的<span class="term" title="像这样：鼠标放上来就能看到解释。">虚线词</span>可悬停查看；这里汇总每个词的含义和用途。</p></div>
    <a href="#/projects">← 返回项目列表</a></header>
    <div class="gloss-grid sec-gloss">`
    + GLOSSARY.map(([k, what, why], idx) => `
    <section class="card sec-card sec-gloss-card">
      <div class="sec-card-head">${secondaryHeading(k)}
        <span class="sec-index" aria-hidden="true">${String(idx + 1).padStart(2, "0")}</span></div>
      <dl><dt>是什么</dt><dd>${esc(what)}</dd><dt>为什么需要</dt><dd>${esc(why)}</dd></dl>
    </section>`).join("") + `</div>`);
}

/* ---------------- 导航 ---------------- */
const ADV_PAGES = [
  ["data", "案例与数据"], ["rubric", "评价标准"], ["annotation", "人工标注"],
  ["judge", "评价器校准"], ["prompts", "提示词库"], ["playground", "试运行"],
  ["experiment", "实验配置"], ["runs", "运行记录"], ["acceptance", "验收报告"],
  ["usage", "使用与反馈"],
];
// Keep the six workflow links available. Only secondary links fold on small screens.
// Advanced pages keep their route identity visible even when the project rail folds.
const ADV_TITLES = Object.fromEntries([...ADV_PAGES, ["learning", "验收复盘"], ["settings", "模型设置"]]);
const narrowNav = matchMedia("(max-width: 700px)");
function syncNavWidth() {
  document.getElementById("nav-more").open = !narrowNav.matches;
}
narrowNav.addEventListener("change", syncNavWidth);
document.getElementById("nav-more").addEventListener("keydown", event => {
  if (event.key !== "Escape" || !narrowNav.matches || !event.currentTarget.open) return;
  event.currentTarget.open = false;
  event.currentTarget.querySelector("summary").focus();
});
syncNavWidth();
// A visual scope only: keep the existing hash router and its detail IDs intact.
function currentPageKey() {
  const [, root, , page] = location.hash.split("/");
  return root === "proj" ? page : (root || "projects");
}
function renderNav() {
  const currentPage = currentPageKey();
  // Detail views belong to their parent section, not to an extra menu item.
  const parent = { run: "runs", review: "annotation", report: "acceptance", learning: "usage" };
  const selected = parent[currentPage] || currentPage;
  const link = (key, label, project = false) => {
    const path = project ? `proj/${esc(state.pid)}/${key}` : key;
    return `<a href="#/${path}" class="${selected === key ? "active" : ""}">${esc(label)}</a>`;
  };
  let html = link("projects", "项目列表");
  let extra = "";
  if (state.pid) {
    html += `<div class="group">优化流程</div>`;
    for (const s of FLOW_STEPS) html += link(s.page, s.name, true);
    html += link("home", "项目主页", true);
    extra += `<div class="group">高级功能</div>`;
    for (const [key, label] of ADV_PAGES) extra += link(key, label, true);
  }
  extra += `<div class="group">系统</div>` + link("settings", "模型设置") + link("glossary", "名词解释");
  document.getElementById("nav-flow").innerHTML = html;
  document.getElementById("nav-extra").innerHTML = extra;
  const current = document.querySelector("#nav .active");
  current?.setAttribute("aria-current", currentPage === selected ? "page" : "location");
  document.querySelector("#nav-more summary").textContent =
    current?.closest("#nav-extra") ? current.textContent : "高级与设置";
  syncNavWidth();
}

/* ---------------- 路由（§12：运行/版本/报告均可恢复直达） ---------------- */
// An A→B→A round trip can revisit exactly the same hash while an old
// request is still pending. A monotonically increasing revision identifies
// the actual navigation, not just the destination URL.
let routeRevision = 0;
async function route() {
  PromptDialog.invalidate();
  const revision = ++routeRevision;
  const h = location.hash || "#/projects";
  const current = () => revision === routeRevision && (location.hash || "#/projects") === h;
  // An old run poll must never replace an Inspector form or a different project.
  stopRunView();
  let m = h.match(/^#\/proj\/([^/]+)\/run\/([^/]+)$/);
  if (m) { state.pid = m[1]; await pageRunDetail(m[2]); if (current()) renderNav(); return; }
  m = h.match(/^#\/proj\/([^/]+)\/review\/([^/]+)$/);
  if (m) { state.pid = m[1]; await pageHumanExam(m[2]); if (current()) renderNav(); return; }
  m = h.match(/^#\/proj\/([\w-]+)\/report\/([\w-]+)$/);
  if (m) { state.pid = m[1]; await pageReportHistory(m[1],m[2]); if (current()) renderNav(); return; }
  m = h.match(/^#\/proj\/([^/]+)\/([^/]+)$/);
  if (m) { state.pid = m[1]; await pageProject(m[2]); }
  else if (h === "#/settings") { state.pid = null; await pageSettingsGlobal(); }
  else if (h === "#/glossary") { state.pid = null; pageGlossary(); }
  else { state.pid = null; await pageProjects(); }
  if (!current()) return;
  renderNav();
  window.scrollTo(0, 0);
}
function setMain(html) {
  const main = document.getElementById("main");
  main.dataset.page = currentPageKey();
  main.innerHTML = html;
  // Navigation actions use one link with button semantics, not an invalid
  // interactive button nested inside a link. Enter keeps native link behavior;
  // Space activates the button without scrolling or creating a second tab stop.
  for (const action of main.querySelectorAll('a.nav-button[role="button"]')) {
    action.addEventListener('keydown', event => {
      if (event.key === ' ') { event.preventDefault(); if (!event.repeat) action.click(); }
    });
  }
  // Older forms place the caption immediately before its input without a for.
  for (const field of main.querySelectorAll("label:not([for]) + :is(input, select, textarea)[id]")) {
    const label = field.previousElementSibling;
    if (!label.control && label.textContent.trim()) label.htmlFor = field.id;
  }
  // Mirror table headings beside each value on narrow screens. Leave the
  // candidate table's own labels and all underlying cells/actions untouched.
  for (const table of main.querySelectorAll("table:not(.cand-table)")) {
    const [head, ...rows] = table.rows;
    if (!head?.querySelector("th")) continue;
    table.classList.add("record-table");
    for (const row of rows) {
      for (const cell of row.cells) {
        const title = head.cells[cell.cellIndex]?.textContent.trim();
        if (title && cell.colSpan === 1) cell.dataset.label = title;
      }
    }
  }
}

/* ---------------- 项目列表（显示真实状态与下一步 §4.1） ---------------- */
function pageGuard() {
  const hash = location.hash, revision = routeRevision;
  return () => location.hash === hash && routeRevision === revision;
}

async function pageProjects() {
  const current = pageGuard();
  const [pr] = await Promise.all([api("GET", "/projects"), api("GET", "/templates")]);
  if (!current()) return;
  const cards = [];
  for (const p of pr.projects) {
    let step = "";
    try {
      const prog = await api("GET", `/projects/${p.id}/progress`);
      const cur = prog.steps.find(s => s.key === prog.current) || prog.steps[0];
      step = `<span title="${esc(cur.explain)}">下一步：${esc(prog.next_action)}</span>`;
    } catch (e) { /* 进度失败时仍允许进入项目。 */ }
    if (!current()) return;
    cards.push(`
      <article class="card detail-bar project-row">
        <div>
          <div class="detail-inline">
            <h3>${esc(p.name)}</h3> ${pill(taskLabel(p), "brand")}
            ${p.name.startsWith("示例：") ? pill("演示", "warn") : ""}
            ${p.status === "archived" ? pill("已归档", "warn") : pill("可编辑", "ok")}
          </div>
          ${p.description ? `<p>${esc(p.description)}</p>` : ""}
          <p class="muted small">${esc(fmtTime(p.created_at))} ${step ? " · " + step : ""}</p>
        </div>
        <div class="detail-inline">
          <button onclick="openProject('${p.id}')">进入</button>
          ${p.status === "archived"
            ? `<button class="grey" onclick="unarchive('${p.id}')">取消归档</button>`
            : `<button class="grey" onclick="archive('${p.id}')">归档</button>`}
          <button class="danger-text" title="彻底删除该项目及其全部数据，不可恢复"
            onclick="deleteProject('${p.id}')">删除</button>
        </div>
      </article>`);
  }
  const tplOpts = [["student_feedback", "学员作答点评"], ["question_explain", "题目解析"],
    ["article_title", "公众号标题"], ["article_framework", "文章框架"]]
    .map(([k, label]) => `<option value="${k}">${esc(label)}（可选示例）</option>`).join("");
  if (!current()) return;
  state.projects = pr.projects;
  setMain(`
    <div class="detail-stack detail-projects">
      <h1>提示词优化实验室</h1>
      <section class="card">
        <div class="detail-bar">
          <ol class="project-chips">
            <li>1. 先测现状</li><li>2. 自动改写</li><li>3. 独立验证</li>
          </ol>
          <div class="detail-inline">
            <button id="demo-btn" onclick="openDemo()">打开示例项目</button>
            <button class="ghost" onclick="focusCreate()">新建项目 ↓</button>
          </div>
        </div>
        <details class="small muted"><summary>第一次使用，需要准备什么？</summary>
          <p>准备正在用的提示词、几条真实案例和一句最想改善的问题。有专家指出过错误的案例更好。示例项目使用演示数据，不产生模型费用。</p>
          <p>系统按你确认的标准测出原版水平、改写并比较，再用未参与改写的案例独立验证。评价专用资料不发给执行模型。系统不会擅自更改成功标准，也不保证一定提升；未见改善时可保留原版。</p>
        </details>
      </section>
      <section class="project-items">
        <h2>我的项目</h2>
        ${cards.join("") || `<div class="card empty">还没有项目。打开示例熟悉流程，或用你的材料创建第一个项目。</div>`}
      </section>
      <section class="card detail-group" id="create-card">
        <h2>新建项目</h2>
        <div class="detail-pair">
          <div><label for="np-name">项目名称</label><input id="np-name" placeholder="例如：初中学员点评优化"></div>
          <div><label for="np-source">任务来源</label><select id="np-source" onchange="npSourceChanged()">
            <option value="custom">自定义任务（推荐）</option>
            <option value="template">从示例模板开始</option></select></div>
        </div>
        <div id="np-custom" class="detail-group">
          <div class="detail-pair">
            <div><label for="np-label">任务名称</label><input id="np-label" placeholder="例如：学员作答点评" oninput="npUpdatePreview()"></div>
            <div><label for="np-unit">评价单位</label><input id="np-unit" placeholder="例如：一份完整点评"></div>
          </div>
          <section class="np-fields">
            <h3>输入字段 <code>{{字段名}}</code></h3>
            <p class="small muted">每次调用时交给执行模型。提示词中用 {{字段名}} 引用；字段名留空时按显示名自动生成。</p>
            <div id="np-runtime-rows"></div>
            <button class="grey" onclick="npAddField('runtime')">＋ 添加输入字段</button>
          </section>
          <section class="np-fields">
            <h3>评价专用字段 <span class="small muted">（选填，不发给执行模型）</span></h3>
            <p class="small muted">仅供评价和检查时使用，例如参考答案、专家批注。</p>
            <div id="np-eval-rows"></div>
            <button class="grey" onclick="npAddField('eval')">＋ 添加评价专用字段</button>
          </section>
          <details class="small"><summary>预览自动生成的任务结构</summary><pre id="np-preview"></pre></details>
        </div>
        <div id="np-template" class="hidden">
          <label for="np-task">示例模板</label><select id="np-task">${tplOpts}</select>
          <p class="muted small">模板自带输入契约与评价标准草案（演示数据标识 is_demo），创建后可调整。</p>
        </div>
        <div><label for="np-goal">优化目标</label>
          <textarea id="np-goal" placeholder="例如：列式正确但计算错误时，点评经常错误归因为概念不清，希望准确区分。"></textarea>
        </div>
        <div class="project-create"><button onclick="createProject()">创建项目</button></div>
      </section>
    </div>`);
  npSeedRows();
  npUpdatePreview();
}
function npSourceChanged() {
  const v = document.getElementById("np-source").value;
  document.getElementById("np-custom").classList.toggle("hidden", v !== "custom");
  document.getElementById("np-template").classList.toggle("hidden", v === "custom");
  if (v === "custom") { npSeedRows(); npUpdatePreview(); }
}
async function openDemo() {
  const current = pageGuard();
  const btn = document.getElementById("demo-btn");
  if (btn) { btn.disabled = true; btn.textContent = "正在生成示例（几秒钟）…"; }
  try {
    const r = await api("POST", "/demo/seed");
    if (!current()) return;
    toast(r.note || "已打开示例，请查看项目内的模拟记录。");
    location.hash = `#/proj/${r.project_id}/home`;
  } catch (e) {
    if (!current()) return;
    toast(errText(e), true);
    if (btn) { btn.disabled = false; btn.textContent = "打开示例项目"; }
  }
}
function focusCreate() {
  const el = document.getElementById("np-name");
  if (el) { el.scrollIntoView({ behavior: "smooth", block: "center" }); el.focus(); }
}
/* 字段行编辑器：用户只填输入框，系统自动拼装成任务结构（§5.2 易用性） */
function npFieldRow(kind, label, name) {
  const title = kind === "runtime" ? "输入字段" : "评价专用字段";
  return `<div class="np-row" data-kind="${kind}">
    <label>显示名<input class="np-label" value="${esc(label || "")}" placeholder="如：学员答案" oninput="npUpdatePreview()"></label>
    <label>字段名<input class="np-name" value="${esc(name || "")}" placeholder="如：student_answer" oninput="npUpdatePreview()"></label>
    <label>类型<select class="np-type" aria-label="${title}类型">
      <option value="text">文本</option><option value="enum">枚举</option>
      <option value="integer">整数</option><option value="number">数字</option></select></label>
    <button class="grey" onclick="this.closest('.np-row').remove();npUpdatePreview()">删除</button>
  </div>`;
}
function npAddField(kind, label, name) {
  const box = document.getElementById(kind === "runtime" ? "np-runtime-rows" : "np-eval-rows");
  box.insertAdjacentHTML("beforeend", npFieldRow(kind, label, name));
  npUpdatePreview();
}
function npSeedRows() {
  const rt = document.getElementById("np-runtime-rows");
  const ev = document.getElementById("np-eval-rows");
  if (!rt.children.length) {
    rt.innerHTML = npFieldRow("runtime", "任务输入", "input");
  }
  if (!ev.children.length) {
    ev.innerHTML = npFieldRow("eval", "评价参考资料（可删除）", "reference");
  }
}
function npCollectFields(kind) {
  const rows = [...document.querySelectorAll(`.np-row[data-kind="${kind}"]`)];
  const out = [];
  for (const row of rows) {
    const label = row.querySelector(".np-label").value.trim();
    let name = row.querySelector(".np-name").value.trim();
    if (!label && !name) continue;  // 空行忽略
    if (!name) name = label.replace(/[\s{}"'，,：:]/g, "") || `字段${out.length + 1}`;
    const bad = /[\s{}"'，,：:]/.test(name);
    if (bad) throw new Error(`字段名「${name}」不能包含空格、花括号、逗号或冒号；请修改后重试`);
    out.push({ name, label: label || name, type: row.querySelector(".np-type").value });
  }
  return out;
}
function npUpdatePreview() {
  const el = document.getElementById("np-preview");
  if (!el) return;
  try {
    const structure = {
      任务: document.getElementById("np-label").value || "（任务名称）",
      输入字段_交给执行模型: npCollectFields("runtime").map(f => `${f.name}(${f.label})`),
      评价专用字段_绝不发给执行模型: npCollectFields("eval").map(f => `${f.name}(${f.label})`),
    };
    el.textContent = JSON.stringify(structure, null, 2);
  } catch (e) { el.textContent = e.message; }
}
async function createProject() {
  const current = pageGuard();
  const name = document.getElementById("np-name").value.trim();
  if (!name) { toast("项目名称不能为空", true); return; }
  const source = document.getElementById("np-source").value;
  const goal = document.getElementById("np-goal").value;
  const body = { name, description: "", goal };
  if (source === "custom") {
    let runtime, evaluation;
    try {
      runtime = npCollectFields("runtime");
      evaluation = npCollectFields("eval");
    } catch (e) { toast(e.message, true); return; }
    if (!runtime.length) { toast("至少添加一个输入字段（AI 每次需要看到的信息）", true); return; }
    const dup = runtime.find(f => evaluation.some(x => x.name === f.name));
    if (dup) { toast(`字段「${dup.name}」不能同时作为输入字段和评价专用字段`, true); return; }
    body.task_type = "custom";
    body.contract = {
      label: document.getElementById("np-label").value.trim() || name,
      runtime_fields: runtime,
      evaluation_fields: evaluation,
      evaluation_unit: document.getElementById("np-unit").value.trim() || "一份完整输出",
    };
  } else {
    body.task_type = document.getElementById("np-task").value;
  }
  try {
    const p = await api("POST", "/projects", body);
    if (!current()) return;
    toast("项目已创建");
    location.hash = `#/proj/${p.id}/home`;
  } catch (e) { if (current()) toast(errText(e), true); }
}
function openProject(id) { location.hash = `#/proj/${id}/home`; }
const pendingDeletes = new Set();
async function deleteProject(id) {
  const current = pageGuard();
  const p = (state.projects || []).find(x => x.id === id);
  if (pendingDeletes.has(id)) return;
  pendingDeletes.add(id);
  try {
    const okDel = await uiConfirm({ title: "删除项目", tone: "danger", okText: "彻底删除", current,
      message: `确定删除项目「${p ? p.name : id}」？\n\n项目下的案例、运行、报告将一并删除，不可恢复。` });
    if (!okDel || !current()) return;
    await api("DELETE", `/projects/${id}`);
    if (!current()) return;
    toast("项目已删除");
    route();
  } catch (e) { if (current()) toast(errText(e), true); }
  finally { pendingDeletes.delete(id); }
}
async function archive(id) {
  const current = pageGuard();
  try {
    await api("POST", `/projects/${id}/archive`);
    if (!current()) return;
    toast("已归档：历史可读，新收费运行将被拒绝");
    route();
  } catch (e) { if (current()) toast(errText(e), true); }
}
async function unarchive(id) {
  const current = pageGuard();
  try {
    await api("POST", `/projects/${id}/unarchive`);
    if (!current()) return;
    toast("已恢复");
    route();
  } catch (e) { if (current()) toast(errText(e), true); }
}

/* ---------------- 项目页头与六步流程条（§4.2） ---------------- */
function isSeededDemo(p) {
  return p?.name?.startsWith("示例：") && p.description?.startsWith("内置演示项目：");
}
async function pageProject(page) {
  const target = location.hash;
  const revision = routeRevision, pid = state.pid;
  const current = () => revision === routeRevision && pid === state.pid && target === location.hash;
  const p = await api("GET", `/projects/${pid}`);
  if (!current() || p.id !== pid) return;
  const decision = page === "decide";
  const step = ["baseline", "optimize", "verify"].includes(page)
    ? FLOW_STEPS.find(s => s.page === page)?.name : "";
  const secondaryTitle = Object.hasOwn(ADV_TITLES, page) ? ADV_TITLES[page] : "";
  const badge = decision ? p.name : step || p.contract.label || p.task_type;
  const head = `<header class="project-head${secondaryTitle ? " sec-page-head" : ""}">
      <div class="project-caption"><h1>${esc(secondaryTitle || (decision ? "决定是否使用新版" : p.name))}</h1>
        <p class="sub">${secondaryTitle ? `<span class="sec-project-name">${esc(p.name)}</span>` : ""}${pill(badge, "brand")}
        ${p.status === "archived" ? pill("已归档", "warn") : ""}
        ${!decision && !step ? esc(p.contract.evaluation_unit || "") : ""}</p>
      </div>
      ${decision || secondaryTitle ? `<a class="small" href="#/proj/${esc(p.id)}/home">← 返回项目主页</a>`
        : `<a class="small" href="#/projects">← 返回项目列表</a>`}
    </header>`
    + (isSeededDemo(p)
      ? `<div class="card demo-banner" role="note">
        演示项目：内置数据和模拟运行仅供熟悉流程，不代表真实业务效果。重跑请按当前标准完成各步骤。</div>`
      : "");
  const fn = PAGES[page];
  if (!fn) { setMain(head + `<div class="card empty">页面不存在：<b>${esc(page)}</b>。请从左侧菜单选择。</div>`); return; }
  const inspection = await TaskInspector.read(p.id,page);
  if (!current()) return;
  const body = await fn(p,inspection);
  if (!current()) return;
  // Keep only sibling edits on an in-place refresh. Nothing is written to
  // storage, carried across projects, or applied to a new rubric revision.
  const restore = page === 'evaluate' ? captureEvaluationDrafts() : null;
  setMain(head + body);
  TaskInspector.mount(p,page,inspection);
  restore?.();
}
async function getProgress(pid) { return api("GET", `/projects/${pid}/progress`); }
function stepBar(progress, pid) {
  return `<nav class="steps" aria-label="优化流程进度">` + FLOW_STEPS.map(s => {
    const st = progress.steps.find(x => x.key === s.key) || {};
    if (s.key === 'verify' && st.done && !progress.report_id) {
      const status = progress.decision || progress.has_eligible_candidates ? '本轮跳过，未验证' : '无待验证改写，不适用';
      return `<a class="step skipped" href="#/proj/${pid}/verify" title="${esc(st.explain || status)}"><span class="mark" aria-hidden="true">－</span><span>${esc(s.name)}<small class="step-status">${status}</small></span></a>`;
    }
    if (isSeededDemo(progress.project) && st.done && !progress.steps.find(x => x.key === 'confirm_eval')?.done &&
        ['baseline','optimize','verify','decide'].includes(s.key)) {
      // The persistent demo notice already labels the strip. Keep the per-link
      // distinction for assistive technology without repeating it on every chip.
      return `<a class="step" href="#/proj/${pid}/${s.page}" title="演示记录" aria-label="${esc(s.name)}（演示记录）"><span class="mark" aria-hidden="true">○</span>${esc(s.name)}</a>`;
    }
    const mark = st.done ? "✓" : (progress.current === s.key ? "●" : "○");
    const cls = st.done ? "done" : (progress.current === s.key ? "cur" : "");
    const status = st.done ? `aria-label="${esc(s.name)}（已完成）"` : (cls === "cur" ? 'aria-current="step"' : "");
    return `<a class="step ${cls}" href="#/proj/${pid}/${s.page}" title="${esc(st.why || "")}" ${status}><span class="mark" aria-hidden="true">${mark}</span>${esc(s.name)}</a>`;
  }).join(`<span class="arrow" aria-hidden="true">→</span>`) + `</nav>`;
}
/* ---------------- 项目主页（§4.2） ---------------- */
PAGES.home = async (p) => {
  const current = pageGuard();
  const prog = await getProgress(p.id);
  const demo = isSeededDemo(p) && prog.report_id && !prog.active_task
    ? await api("GET", `/reports/${prog.report_id}`).catch(()=>null) : null;
  const showDemo = demo && demo.project_id===p.id && demo.run_id===prog.run_id &&
    demo.id===prog.report_id && demo.evidence_grade==='demo';
  api("GET", `/projects/${p.id}/readiness`).then(d => {
    const el = document.getElementById("actions-block");
    if (!current() || !el || p.id!==state.pid || !location.hash.endsWith('/home')) return;
    el.innerHTML = (d.actions || []).map(a => `<div class="check">
      <span class="dot" style="color:${a.status === "可做" ? "var(--ok)" : "var(--warn)"}">${a.status === "可做" ? "✓" : "○"}</span>
      <span style="flex:1"><b>${esc(a.action)}</b>——${esc(a.status)}
        <div class="muted small">${(a.reasons || []).map(esc).join("；") || "无障碍"}</div></span>
      <span class="muted small">补齐入口：${esc(a.fix_entry)}</span></div>`).join("")
      + `<div class="muted small">资格由服务端按动作分别计算（07 方案 §12）；同一次准备可同时支持多个动作。</div>`;
  }).catch(() => {
    const el = document.getElementById("actions-block");
    if (current() && el && p.id === state.pid && location.hash.endsWith('/home')) el.textContent = "暂时无法读取资格，请刷新重试。";
  });
  const cur = prog.steps.find(s => s.key === prog.current);
  const page = prog.next_page || FLOW_PAGE[cur.key];
  const materials = [p.contract.runtime_fields.length ? "输入字段 " + p.contract.runtime_fields.map(f => f.label).join("、") : "",
    p.contract.evaluation_fields.length ? "评价字段 " + p.contract.evaluation_fields.map(f => f.label).join("、") : "",
    p.contract.goal ? "优化目标已填写" : ""].filter(Boolean).join("；") || "暂无材料";
  return `
  ${stepBar(prog, p.id)}
  <div class="detail-stack detail-home">
    ${showDemo ? `<section class="card detail-bar focus">
      <div><h2>模拟优化结果</h2><p>只读历史报告，可直接核对原版、候选、判定依据和考题消耗。</p></div>
      <a id="demo-result" href="#/proj/${p.id}/report/${demo.id}">查看演示结果 →</a>
    </section>` : ''}
    <section class="card ${showDemo ? '' : 'focus'}">
      <div class="project-next">
        <div><h2>下一步：${esc(prog.next_action)}</h2><p class="muted">已有材料：${esc(materials)}</p></div>
        <div class="detail-inline">
          <a class="detail-action" href="#/proj/${p.id}/${page}">${esc(cur.action)} →</a>
          ${cur.key === "optimize" ? `<a href="#/proj/${p.id}/runs">查看优化进度</a>` : ""}
          ${cur.key === "verify" && prog.report_id && cur.action !== "查看结果报告" ? `<a href="#/proj/${p.id}/verify">查看结果报告</a>` : ""}
        </div>
      </div>
      <details class="small muted"><summary>为什么要做这一步？</summary>
        <p>${esc(cur.why)}</p>${cur.then ? `<p>完成后：${esc(cur.then)}</p>` : ""}
      </details>
    </section>
    <section class="card detail-group">
      <h2>辅助入口</h2>
      <nav class="detail-inline project-links" aria-label="辅助入口">
        <a href="#/proj/${p.id}/materials">本次材料</a>
        <a href="#/proj/${p.id}/evaluate">评价规则与专家意见</a>
        <a href="#/proj/${p.id}/runs">历次优化</a>
        <a href="#/proj/${p.id}/prompts">提示词版本</a>
        <a href="#/glossary">名词解释</a>
      </nav>
      <div class="project-goal">优化目标：${esc(p.contract.goal || "（尚未填写，可在“准备材料”中补充）")}</div>
      <details><summary>按动作查看资格：现在能做什么、缺什么</summary>
        <div id="actions-block" class="small muted">加载中…</div>
      </details>
    </section>
  </div>`;
};

/* ---------------- 第一步：准备材料（§5） ---------------- */
PAGES.materials = async (p) => {
  const prog = await getProgress(p.id);
  const [items, ps, outbound] = await Promise.all([
    api("GET", `/projects/${p.id}/items?size=100`),
    api("GET", `/projects/${p.id}/prompts`),
    api("GET", `/projects/${p.id}/outbound-preview`).catch(() => null)]);
  return `
  ${stepBar(prog, p.id)}
  <section class="card wf-card">
    <h2 class="wf-heading"><label for="mat-goal">优化目标</label></h2>
    <textarea id="mat-goal" rows="3" placeholder="例：学员列式正确但计算出错时，点评经常说成“概念不清”；希望先区分列式思路与计算，再给结论。">${esc(p.contract.goal || "")}</textarea>
    <p class="small muted">本步不调用模型。修改后请在第二步重新确认并发布评价协议；历史运行和报告保留原目标。</p>
    <div class="wf-actions"><button class="ghost" onclick="saveGoal()">保存优化目标</button>
    <span id="goal-status" role="status" class="muted small"></span></div>
  </section>
  <section class="card wf-card">
    <div class="wf-head">
      <h2 class="wf-heading">当前提示词</h2>
      ${ps.prompts.length ? pill(`已有 ${ps.prompts.length} 个版本`, "ok") : pill("尚无提示词", "warn")}
    </div>
    ${ps.prompts.length ? `
      <table><tr><th>名称</th><th>版本</th><th>来源</th><th>长度</th><th>操作</th></tr>
      ${ps.prompts.slice(0, 5).map(v => `<tr><td>${esc(v.name)}</td><td>v${v.version_no}</td>
        <td>${pill(v.origin === "optimizer" ? "优化候选" : "人工", v.origin === "optimizer" ? "brand" : "")}</td>
        <td class="small">${v.length || esc(String(v.body.length))} 字</td>
        <td><a class="small" href="#/proj/${p.id}/prompts">管理</a></td></tr>`).join("")}</table>`
      : `<label for="mat-prompt">粘贴当前提示词正文（提示词里用 {{字段名}} 引用你定义的输入字段，系统会自动替换成每个案例的真实内容）</label>
         <textarea id="mat-prompt" placeholder="例：&#10;你是一名教研老师。请根据题目与学员答案，给出一份作业点评：先判断对错并说明依据，再指出具体错在哪一步，最后给出可执行的修改建议。"></textarea>
         <div class="wf-grid"><div><label for="mat-prompt-name">提示词名称</label><input id="mat-prompt-name" value="基线提示词"></div>
         <div><label for="mat-prompt-vars">使用的变量（逗号分隔，必须属于输入字段：${esc(p.contract.runtime_fields.map(f => f.name).join("、"))}）</label>
         <input id="mat-prompt-vars" value="${esc(p.contract.runtime_fields.map(f => f.name).join(","))}">
         </div></div>
         <div class="muted small">这就是${term("基线")}——一切比较的起点；没有现成提示词时可先建初稿，系统会明确标记“无可比较的原始版本”。</div>
         <div style="margin-top:8px"><button onclick="createBaselinePrompt()">创建初稿版本</button></div>`}
  </section>
  ${await examFamilyForm(p)}
  <div class="action-bar"><a href="#/proj/${p.id}/home">返回项目主页</a><span class="grow"></span>
    <a href="#/proj/${p.id}/evaluate" role="button" class="nav-button">下一步：准备例子并确认怎么评 →</a></div>`;
};
async function saveGoal() {
  const pid = state.pid, isCurrent = pageGuard();
  try {
    await api("PUT", `/projects/${pid}/goal`, { goal: document.getElementById("mat-goal").value });
    if (!isCurrent() || state.pid !== pid) return;
    const progress = await getProgress(pid);
    if (!isCurrent() || state.pid !== pid) return;
    const inspection = await TaskInspector.read(pid,"evaluate");
    if (!isCurrent() || state.pid !== pid) return;
    document.getElementById("goal-status").textContent = inspection.draft || (inspection.active && !inspection.active.current)
      ? '目标已保存；请到第二步核对任务与业务规则' : progress.goal_confirmation_required
      ? '目标已保存；请到第二步确认并发布新协议' : '已保存 ✓';
    toast(progress.goal_confirmation_required ? '目标已变化，请确认新协议后开始新一轮' : '优化目标已保存');
  } catch(error) { if (isCurrent() && state.pid === pid) toast(errText(error),true); }
}
async function examFamilyForm(p) {
  const [family,projects]=await Promise.all([api('GET',`/projects/${p.id}/exam-family`),api('GET','/projects')]);
  window._examFamily={pid:p.id,...family};
  return `<details class="card" id="exam-family"><summary>同一业务在其他项目中也做过验证？</summary>
    <p class="small muted">当前检验族已记录 ${family.spent_attempts} 次验证。相同任务类型与输入字段结构自动共享；字段结构不同但业务相同，请在新验证前关联。关联不可拆分，旧报告不改写，不能追溯获得统一误报控制保证。</p>
    <label for="family-other">关联同一业务的已有项目</label><select id="family-other"><option value="">请选择</option>${projects.projects.filter(x=>x.id!==p.id).map(x=>`<option value="${esc(x.id)}">${esc(x.name)}</option>`).join('')}</select>
    <label for="family-reason">为什么属于同一业务</label><textarea id="family-reason"></textarea>
    <label><input type="checkbox" id="family-confirm">我确认属于同一业务，并将共同累计验证次数</label>
    <button onclick="linkExamFamily()">关联检验族并保留全部已用次数</button></details>`;
}
async function linkExamFamily() {
  try {
    const current=window._examFamily,otherId=document.getElementById('family-other').value;
    if(!current || current.pid!==state.pid || !otherId) throw new Error('请选择同一业务的项目');
    const other=await api('GET',`/projects/${otherId}/exam-family`);
    await api('POST',`/projects/${state.pid}/exam-family/link`,{other_project_id:otherId,context_hash:current.context_hash,
      other_context_hash:other.context_hash,reason:document.getElementById('family-reason').value,
      confirm_same_task:document.getElementById('family-confirm').checked});
    toast('已关联；历史次数保留，后续共同计数');route();
  } catch(error) { toast(errText(error),true); }
}
async function createBaselinePrompt() {
  try {
    await api("POST", `/projects/${state.pid}/prompts`, {
      name: document.getElementById("mat-prompt-name").value.trim() || "基线提示词",
      body: document.getElementById("mat-prompt").value,
      variables: document.getElementById("mat-prompt-vars").value.split(",").map(s => s.trim()).filter(Boolean),
      frozen_segments: [], params: {} });
    toast("初稿版本已创建（不改变当前使用指针）");
    route();
  } catch (e) { toast(errText(e), true); }
}
async function importPreview() {
  const current = pageGuard(), pid = state.pid;
  const preview = document.getElementById("imp-preview");
  const token = Symbol("import preview");
  const fmt = document.getElementById("imp-fmt").value;
  const content = document.getElementById("imp-content").value;
  preview.requestToken = token;
  // A pending preview must not leave the previous batch eligible for submission.
  window._lastBatch = null;
  try {
    const b = await api("POST", `/projects/${pid}/imports/preview`, { fmt, content });
    if (!current() || !preview.isConnected || preview.requestToken !== token) return;
    window._lastBatch = {data:b, pid, current};
    preview.classList.remove("hidden");
    preview.textContent =
      `批次 ${b.id}\n总行数 ${b.total}，有效 ${b.valid}，错误 ${b.errors.length}\n` +
      (b.errors.map(e => `第${e.line}行 ${e.case_id || ""}：${(e.reasons || [e.reason]).join("；")}`).join("\n") || "无错误行");
    document.getElementById("imp-result").innerHTML =
      b.valid > 0 ? pill(`预览成功：有效 ${b.valid} 条，可提交`, "ok") : pill("无有效行", "bad");
  } catch (e) {
    if (current() && preview.isConnected && preview.requestToken === token) toast(errText(e), true);
  }
}
const pendingImports = new Set();
async function importCommit() {
  const batch = window._lastBatch;
  if (!batch || batch.pid !== state.pid || !batch.current()) {
    toast("请先点击“预览校验”，确认无误后再提交", true); return;
  }
  const {data:b, pid, current} = batch;
  const live = () => current() && window._lastBatch === batch;
  if (b.valid === 0) {
    toast("没有可导入的有效行：请看下方预览里逐行标出的问题（常见原因：字段名与项目定义的输入字段不一致），修正后重新预览", true);
    return;
  }
  if (pendingImports.has(b.id)) return;
  pendingImports.add(b.id);
  try {
    if (b.errors.length) {
      const okPart = await uiConfirm({ title: "部分行存在问题", tone: "warn", current:live,
        okText: `只导入 ${b.valid} 条有效行`,
        message: `本批有 ${b.errors.length} 行存在问题，将被跳过（不会静默丢弃，明细见预览）。\n确定只导入 ${b.valid} 条有效行？` });
      if (!okPart || !live()) return;
    }
    const r = await api("POST", `/projects/${pid}/imports/${b.id}/commit`, { exclude_case_ids: [] });
    if (!live()) return;
    toast(`导入完成：本批有效 ${r.valid} 条已进入案例库`);
    route();
  } catch (e) { if (live()) toast(errText(e), true); }
  finally { pendingImports.delete(b.id); }
}
function sourceLabel(items) {
  const names = [...new Set(items.filter(it=>it.source_assured).map(it=>it.source_group_id))];
  if (items.some(it=>!it.source_assured)) names.push("来源待核对");
  let label = names.join(" / ");
  if (items.some(it=>!it.origin_declared)) label += " · 未声明材料类型";
  if (items.some(it=>it.origin === "synthetic")) label += " · 合成";
  return label;
}
function sourceChoices(items) {
  return Object.values(Object.groupBy(items, item=>item.effective_group)).map(group=>
    `<label><input type="checkbox" class="exam-source" value="${esc(JSON.stringify(group.map(item=>item.id)))}">${esc(sourceLabel(group))}（${group.length} 份，抽验 1 份）</label>`
  ).join("") || "<p>没有未消费的封存来源，请补充新来源并冻结。</p>";
}
const pendingFreezes = new Set();
async function freezeManifest() {
  const pid = state.pid, current = pageGuard(), opener = document.activeElement;
  if (pendingFreezes.has(pid)) return;
  pendingFreezes.add(pid);
  try {
    // Use the same connected components as exam binding, not the first page
    // of case IDs. Existing manual assignments must never be overwritten.
    const listing = await api("GET", `/projects/${pid}/group-plan`);
    if (!current()) return;
    const groups = Object.values(Object.groupBy(listing.items, it=>it.effective_group));
    if (!groups.length) return toast("请先导入并核对来源。已经用过的考题不能重复使用。", true);
    const plan = {dev: [], select: [], sealed_test: []}, pending = [];
    for (const group of groups) {
      const assigned = [...new Set(group.filter(it=>it.split !== "unassigned").map(it=>it.split))];
      if (assigned.length > 1) throw new Error(`${sourceLabel(group)} 的同源或重复材料用途冲突，请先调整到同一集合。`);
      if (group.every(it=>it.split !== "unassigned")) continue;
      if (assigned.length) plan[assigned[0]].push(group);
      else pending.push(group);
    }
    // Unconfirmed sources are usable for practice only in automatic plans.
    const assured = pending.filter(g=>g.every(it=>it.source_assured));
    const nSeal = Math.min(Math.max(0, groups.length-1), Math.max(1, Math.floor(assured.length/3)));
    const selected = new Set(assured.slice(Math.max(0, assured.length-nSeal)));
    for (const group of pending) plan[selected.has(group) ? "sealed_test" : "dev"].push(group);
    if (Object.values(plan).some(value=>value.length)) {
      const summary = [["dev","练习"],["select","比较"],["sealed_test","封存"]].filter(([key])=>plan[key].length)
        .map(([key,label])=>`${label} ${plan[key].length} 组：${plan[key].map(sourceLabel).join("、")}`);
      const okGo = await uiConfirm({title:"锁定案例分组", tone:"ask", okText:"采用建议并锁定", current, opener,
        message:["只为未分配的材料设置用途，同源或规范化后重复的输入整组处理。",...summary,
          "来源未核对、未明确声明为真实的材料不能作为正式业务证据。封存后不能改组，是否继续？"].join("\n\n")});
      if (!okGo || !current()) return;
      for (const [split, batches] of Object.entries(plan)) {
        const ids = batches.flat().filter(it=>it.split === "unassigned").map(it=>it.id);
        if (ids.length) await api("POST", `/projects/${pid}/split`, {case_ids:ids, split});
      }
    }
    const r = await api("POST", `/projects/${pid}/manifests/freeze`, { seed: 20260927 });
    if (!current()) return;
    if (!r.sealed_test_items) {
      toast("已锁定，但没有案例被划为考题——最后的独立验证将无法进行。" +
        "建议在「案例与数据」把部分组改为封存测试后重新确认。", true);
    } else {
      toast(`已锁定：练习案例按分组冻结，考题 ${r.sealed_test_items} 条已封存（优化期间系统接触不到）`);
    }
    route();
  } catch (e) { if (current()) toast(errText(e), true); }
  finally { pendingFreezes.delete(pid); }
}

/* ---------------- 第二步：确认怎么评（§6） ---------------- */
function fbStatusLabel(s) {
  return { pending: "待确认", confirmed_error: "已确认错误", preference: "偏好建议",
    unverified: "待核实", resolved: "已解决", retired: "已停用" }[s] || s;
}
function captureEvaluationDrafts() {
  const drafts = [...document.querySelectorAll('#content-protocol, #workflow-cases')]
    .filter(section => !section.dataset.saved)
    .map(section => ({
      id:section.id, scope:section.dataset.scope,
      fields:[...section.querySelectorAll('input[id],select[id],textarea[id]')].map(el=>[el.id, el.value]),
      open:[...section.querySelectorAll('details')].map(el=>el.open)
    }));
  return () => {
    for (const draft of drafts) {
      const section = document.getElementById(draft.id);
      if (!section || !draft.scope || draft.scope !== section.dataset.scope) continue;
      for (const [id,value] of draft.fields) {
        const el = document.getElementById(id);
        if (el && section.contains(el)) el.value = value;
      }
      section.querySelectorAll('details').forEach((el,i)=>el.open=!!draft.open[i]);
    }
  };
}
function contentProtocolForm(p, rubric) {
  const schema = rubric.schema, protocol = schema.task_protocol || {};
  const goalPending = !!window._contentProtocolDraft?.goalPending;
  const severe = (schema.severity_examples || []).map(rule => typeof rule === 'string' ? rule : rule.description || rule.text || '').join('\n');
  return `<section class="card wf-card" id="content-protocol" data-scope="${esc(JSON.stringify([p.id,rubric.id,rubric.hash,p.contract.goal_revision]))}">
    <div class="wf-head">
      <h2 class="wf-heading">评价协议</h2>
      <div class="wf-links">
        ${rubric.status === "published" ? pill(`已发布 v${rubric.version_no}`, "ok") : pill("未发布", "warn")}
        <a href="#/proj/${p.id}/rubric">查看或编辑评价标准</a>
      </div>
    </div>
    <h3>约定这轮怎样算改好了</h3>
    <p class="small muted">${schema.task_protocol ? '当前版本已使用统一内容评价协议。' : '当前版本使用历史均分口径。填写后，系统将按每项门槛检查，不能用其他高分抵消关键不合格。'} 保存会发布一个新标准版本；旧运行和旧报告保留原口径，不会追溯改变。</p>
    ${goalPending ? '<p id="tp-goal-changed" class="small">第一步的目标已变化。下方已带入新目标，请重新检查适用范围、门槛和底线后发布新版本。旧运行及报告不会改写。</p>' : ''}
    <div class="wf-grid"><div><label for="tp-goal">首先想改善什么</label><textarea id="tp-goal">${esc(goalPending ? p.contract.goal || '' : protocol.goal || p.contract.goal || '')}</textarea>
    </div><div><label for="tp-scope">这些标准适用于哪些材料和场景</label><textarea id="tp-scope">${esc(protocol.scope || '')}</textarea>
    </div></div>
    <label for="tp-usable">什么样的输出可以直接使用</label><textarea id="tp-usable">${esc(protocol.usable_criterion || '')}</textarea>
    <p class="small">逐项确认最低要求。0 表示这一项只记录观察，不作为可用门槛；每项分数的含义沿用下方已发布锚点。</p>
    <div class="wf-grid">
    ${schema.dimensions.map((dim,index)=>`<div><label for="tp-threshold-${index}">${esc(dim.name)}：最低可接受档位</label>
      <select id="tp-threshold-${index}">${[0,1,2,3].map(value=>`<option value="${value}" ${(protocol.thresholds?.[dim.name] ?? 2) === value ? 'selected':''}>${value}：${esc(value === 0 ? '不设可用门槛' : dim.anchors?.[String(value)] || '请先补齐此档位说明')}</option>`).join('')}</select>
      <details class="small muted"><summary>查看这项的完整评分标准</summary>${[0,1,2,3].map(value=>`<p>${value}：${esc(dim.anchors?.[String(value)] || '未填写')}</p>`).join('')}</details></div>`).join('')}
    </div>
    <label for="tp-severe">哪些错误绝不能被其他优点抵消（每行一条）</label><textarea id="tp-severe">${esc(severe)}</textarea>
    <details class="wf-fold"><summary>最终验证的判定计划</summary>
      <p class="small muted">先约定再验证。数量下限不是统计保证：首轮即使 5 组全部改善，双侧 p = 0.0625，仍达不到 0.025。首轮理论上至少需要 7 组全部改善才有机会，后续按实际轮次计算。</p>
      <div class="wf-grid"><div><label for="tp-gain">最小值得采用的可用率提升（百分点）</label><input id="tp-gain" type="number" min="0.01" max="100" step="any" value="${(protocol.min_gain ?? .05)*100}">
      </div><div><label for="tp-groups">独立来源数下限</label><input id="tp-groups" type="number" min="5" max="100000" step="1" value="${protocol.min_test_groups ?? 5}">
      </div><div><label for="tp-unknown">最多允许多少比例无法判断（%，上限20）</label><input id="tp-unknown" type="number" min="0" max="20" step="any" value="${(protocol.max_unknown_ratio ?? .2)*100}">
      </div><div><label for="tp-regression">普通质量最多允许多少案例回退（占固定案例总数的%）</label><input id="tp-regression" type="number" min="0" max="100" step="any" value="${(protocol.max_regression_fraction ?? 0)*100}">
      </div></div>
      <p class="small muted">默认0：不接受原本可用的输出变得不可用。允许取舍时在看结果之前设定；整体仍须达到最小改善。严重错误不能被此容忍量抵消，验证时未知按可能回退处理。</p>
    </details>
    <p class="small muted">输出必须是非空文本；按独立来源配对比较，未知保留并做最坏情形核验。严重风险无法判断时不能正式采用。修改后需要重新校准自动评价器，或使用独立人工最终评审。</p>
    <button id="tp-publish" onclick="saveContentProtocol()">确认标准，发布新版本</button>
  </section>`;
}
function workflowCasesForm(p, total) {
  window._workflowCaseContract = {pid:p.id,contract:p.contract};
  const fields = (list, role) => list.map((field, index) => {
    const id = `case-${role}-${index}`;
    const usage = role === 'reference' ? '只用于评价' : field.required === false ? '可选运行时输入' : '运行时输入';
    return `<div><label for="${id}">${esc(field.label || field.name)}<span class="small muted">（${usage}）</span></label>
      <textarea rows="2" id="${id}"></textarea></div>`;
  }).join('');
  return `<section class="card wf-card" id="workflow-cases" data-scope="${esc(JSON.stringify([p.id,p.contract.runtime_fields,p.contract.evaluation_fields]))}">
    <div class="wf-head">
      <h2 class="wf-heading">录入案例</h2>
      ${pill(`已有 ${total} 条材料`, "brand")}
    </div>
    <div class="wf-grid">
      <div><label for="case-name">案例编号</label><input id="case-name" placeholder="可留空，由系统生成编号"></div>
      <div><label for="case-source">来源编号</label><input id="case-source" placeholder="同一次业务事件请填写同一编号"></div>
    </div>
    <div class="wf-grid wf-runtime">${fields(p.contract.runtime_fields,'run')}</div>
    <details class="wf-fold"><summary>可选参考资料（只给评价者，不给执行模型）</summary>
      <div class="wf-grid">${fields(p.contract.evaluation_fields,'reference')}</div>
    </details>
    <div class="wf-grid">
      <div><label for="case-purpose">这份例子的用途</label><select id="case-purpose"><option value="dev">练习：找问题和改写</option><option value="select">比较：选择候选，不进入改写</option><option value="sealed_test">独立验证：全新来源，封存原文</option></select></div>
      <div><label for="case-origin">材料来源</label><select id="case-origin"><option value="real">实际业务记录</option><option value="synthetic">AI 合成材料（明确记录来源）</option></select></div>
    </div>
    <div class="wf-actions">
      <button id="case-save" onclick="saveWorkflowCase()">保存这份例子</button>
      <button class="ghost" onclick="freezeWorkflowCases()">确认并冻结当前材料用途</button>
      <a href="#/proj/${p.id}/data">批量导入、检查来源或调整未封存材料</a>
    </div>
    <p class="small muted">先保存并核对来源，再冻结用途。独立验证使用新来源，换编号或重复冻结不会重置已用材料。没有新例子时可先做练习探索，结果标记为未验证。</p>
  </section>`;
}
async function saveWorkflowCase() {
  const context = window._workflowCaseContract;
  if (!context || context.pid !== state.pid) return toast('任务已变化，请刷新',true);
  const button = document.getElementById('case-save');
  const section = button.closest('#workflow-cases');
  const controls = [...section.querySelectorAll('input:enabled,textarea:enabled,select:enabled,button:enabled')];
  const purpose = document.getElementById('case-purpose').value;
  const current = () => section.isConnected && state.pid === context.pid && location.hash === `#/proj/${context.pid}/evaluate`;
  controls.forEach(el=>el.disabled=true);
  let committed=false;
  try {
    const source = document.getElementById('case-source').value.trim();
    if (!source) throw new Error('请填写可核对的来源编号；同一业务事件使用同一个编号');
    const collect = (fields,role) => Object.fromEntries(fields.map((field,index)=>[field.name,document.getElementById(`case-${role}-${index}`).value]).filter(([,value])=>value.trim()));
    const id = document.getElementById('case-name').value.trim() || 'case_' + crypto.randomUUID();
    const item = {case_id:id,source_group_id:source,origin:document.getElementById('case-origin').value,
      runtime_input:collect(context.contract.runtime_fields,'run'),evaluation_only:collect(context.contract.evaluation_fields,'reference')};
    const batch = await api('POST',`/projects/${context.pid}/imports/preview`,{fmt:'jsonl',content:JSON.stringify(item)});
    if (!current()) return;
    if (batch.errors.length || batch.valid !== 1) throw new Error(batch.errors.map(error=>(error.reasons || [error.reason]).join('；')).join('；') || '材料不完整，请补齐输入');
    await api('POST',`/projects/${context.pid}/imports/${batch.id}/commit`,{exclude_case_ids:[]});
    committed=true;
    await api('POST',`/projects/${context.pid}/split`,{case_ids:[id],split:purpose});
    if (!current()) return;
    section.dataset.saved = 'true';
    toast('例子及用途已保存；确认本批来源后冻结即可用于运行'); route();
  } catch(error) {
    if (current()) {
      toast((committed ? '原文已导入，但用途分配未完成，请到案例页处理：' : '') + errText(error),true);
      controls.forEach(el=>el.disabled=false);
    }
  }
}
async function freezeWorkflowCases() {
  try { await api('POST',`/projects/${state.pid}/manifests/freeze`,{seed:20260927}); toast('材料用途已冻结；旧制品和使用历史保留'); route(); }
  catch(error) { toast(errText(error),true); }
}
function contentProtocolSummary(protocol) {
  if (!protocol) return '';
  return `<div class="card"><b>本次冻结的判断标准</b><dl>
    <dt>首先改善什么</dt><dd>${esc(protocol.goal)}</dd>
    <dt>适用范围</dt><dd>${esc(protocol.scope)}</dd>
    <dt>怎样才算可以直接使用</dt><dd>${esc(protocol.usable_criterion)}</dd></dl>
    <ul>${Object.entries(protocol.thresholds).map(([dim,value])=>`<li>${esc(dim)}：${value === 0 ? '只作诊断，不设可用门槛' : '至少' + value + '分'}</li>`).join('')}</ul>
    <p class="small muted">最小提升 ${(protocol.min_gain*100).toFixed(1)} 个百分点；至少 ${protocol.min_test_groups} 个独立来源；未知比例不超过 ${(protocol.max_unknown_ratio*100).toFixed(1)}%；普通回退比例上限 ${((protocol.max_regression_fraction ?? 0)*100).toFixed(1)}%。这些是共同门槛，样本数量本身不证明改善；严重错误另行阻断。</p></div>`;
}
async function createWorkflowRubric() {
  const button = document.getElementById('workflow-create-rubric');
  button.disabled=true;
  try { await api('POST', `/projects/${state.pid}/rubrics`); toast('检查项草稿已创建，请确认后发布'); route(); }
  catch(error) { toast(errText(error),true); button.disabled=false; }
}
async function saveContentProtocol() {
  const draft = window._contentProtocolDraft;
  if (!draft || draft.pid !== state.pid) return toast('任务已变化，请刷新当前页面再保存', true);
  const button = document.getElementById('tp-publish');
  button.disabled = true;
  try {
    const value = id => document.getElementById(id).value.trim();
    const schema = JSON.parse(JSON.stringify(draft.schema));
    schema.goal_confirmation_revision = draft.goalRevision;
    schema.task_protocol = {goal:value('tp-goal'), scope:value('tp-scope'), usable_criterion:value('tp-usable'),
      thresholds:Object.fromEntries(schema.dimensions.map((dim,index)=>[dim.name, Number(value('tp-threshold-'+index))])),
      min_gain:Number(value('tp-gain'))/100, min_test_groups:Number(value('tp-groups')), max_unknown_ratio:Number(value('tp-unknown'))/100,
      max_regression_fraction:Number(value('tp-regression'))/100};
    schema.severity_examples = value('tp-severe').split('\n').map(line=>line.trim()).filter(Boolean);
    if (!schema.task_protocol.goal || !schema.task_protocol.scope || !schema.task_protocol.usable_criterion || !schema.severity_examples.length)
      throw new Error('请填写目标、适用范围、直接可用标准和至少一条严重错误底线');
    const created = await api('POST', `/projects/${state.pid}/rubrics`);
    await api('PUT', `/rubrics/${created.id}`, schema);
    await api('POST', `/rubrics/${created.id}/publish`);
    if (!button.isConnected || draft.pid !== state.pid) return;
    button.closest('#content-protocol').dataset.saved = 'true';
    toast('新协议和标准已发布；新运行会按这份协议执行，旧报告保留原口径');
    route();
  } catch (e) { toast(errText(e), true); button.disabled = false; }
}
PAGES.evaluate = async (p) => {
  const prog = await getProgress(p.id);
  const [rs, fbs, tags, rules, items, sugg] = await Promise.all([
    api("GET", `/projects/${p.id}/rubrics`),
    api("GET", `/projects/${p.id}/expert_feedback`),
    api("GET", `/projects/${p.id}/tags`),
    api("GET", `/projects/${p.id}/rating_rules`),
    api("GET", `/projects/${p.id}/items?size=100`),
    api("GET", `/projects/${p.id}/expert_feedback/suggestions`).catch(() => null)]);
  const contentRubrics = rs.rubrics.filter(r=>!r.schema.inspector_metric);
  const pub = contentRubrics.filter(r => r.status === "published").slice(-1)[0];
  const protocolBase = pub || contentRubrics.slice(-1)[0];
  window._contentProtocolDraft = protocolBase ? {pid:p.id, schema:JSON.parse(JSON.stringify(protocolBase.schema)),goalPending:prog.goal_confirmation_required,goalRevision:p.contract.goal_revision || 0} : null;
  const itemOpts = items.items.map(i => `<option value="${i.id}">${esc(i.case_id)}</option>`).join("");
  const fbRows = fbs.feedback.map(f => `
    <tr><td class="small">${esc(f.problem)}${f.quote ? `<div class="muted small">原话：${esc(f.quote)}</div>` : ""}</td>
    <td class="small">${esc(f.expected || "-")}</td>
    <td>${pill(f.severity === "severe" ? "严重" : f.severity === "preference" ? "偏好" : "一般",
        f.severity === "severe" ? "bad" : "")}</td>
    <td>${pill(fbStatusLabel(f.status), f.status === "confirmed_error" ? "bad" : f.status === "pending" ? "warn" : "")}</td>
    <td class="small">${esc((f.tags || []).join("、"))}</td>
    <td class="small">${esc(f.remark || "")}</td>
    <td>${f.status !== "confirmed_error" ? `<button class="grey" onclick="confirmFeedback('${f.id}')">确认为错误</button>` : ""}</td></tr>`).join("");
  const tagRows = tags.tags.map(t => `
    <tr><td>${esc(t.name)}</td><td class="small">${esc(t.definition || "-")}</td>
    <td>${t.merged_into ? pill("已合并", "warn") : t.active ? pill("启用", "ok") : pill("停用", "")}</td>
    <td>${t.active && !t.merged_into ? `<button class="grey" onclick="retireTag('${t.id}')">停用</button>` : ""}</td></tr>`).join("");
  const rule = rules.rules[rules.rules.length - 1];
  return `
  ${stepBar(prog, p.id)}
  ${workflowCasesForm(p,items.total)}
  <section id="task-inspector" class="card inspector" tabindex="-1" aria-label="任务与业务规则"></section>
  <div id="content-standards">
  ${protocolBase ? contentProtocolForm(p, protocolBase) : `<div class="card wf-card">
    <div class="wf-head"><h2 class="wf-heading">建立本任务的判断标准</h2>
      <div class="wf-links">${pill("未发布", "warn")}<a href="#/proj/${p.id}/rubric">去创建并发布</a></div>
    </div><p>先生成可编辑的检查项草稿，再逐项确认含义、可用门槛和严重错误。创建草稿不调用模型、不代表标准已经确认。</p><button id="workflow-create-rubric" onclick="createWorkflowRubric()">创建检查项草稿</button></div>`}
  </div>
  <details id="workflow-extra-evaluation" class="card wf-fold"><summary>可选：专家意见与辅助检查（已有 ${fbs.feedback.length} 条意见）</summary>
  <div class="card">
    <b>专家意见 → 待确认检查项</b>
    <p class="muted small">保留专家原话，分别写清观察到的问题与期望表现。任务本身产生的分数或结论是待检查输出；这里记录的是对 AI 输出质量的判断，两者分开保存。原因推断仍需后续复测。</p>
    <div class="flex">
      <div><label>案例</label><select id="fb-item">${itemOpts}</select></div>
      <div style="flex:2"><label>问题描述</label><input id="fb-problem" placeholder="如：计算错误被归因为概念不清"></div>
      <div style="flex:2"><label>专家原话/引用（可选）</label><input id="fb-quote"></div>
    </div>
    <div class="flex">
      <div style="flex:2"><label>期望表现</label><input id="fb-expected" placeholder="如：先区分列式思路与计算错误"></div>
      <div><label>影响程度</label><select id="fb-sev"><option value="severe">严重</option>
        <option value="normal" selected>一般</option><option value="preference">偏好建议</option></select></div>
      <div><label>标签（逗号分隔）</label><input id="fb-tags" placeholder="错误归因,扣分"></div>
      <div style="flex:2"><label>备注（保留原文）</label><input id="fb-remark"></div>
    </div>
    <div style="margin-top:8px"><button onclick="addFeedback()">添加专家意见</button>
    <details class="small muted" style="margin-top:6px"><summary>批量导入已有专家评价（JSONL）</summary>
      <textarea id="fb-import" aria-label="批量导入已有专家评价（JSONL）" placeholder='{"case_id":"c001","problem":"...","expected":"...","severity":"severe","tags":["..."],"remark":"..."}'></textarea>
      <button class="grey" onclick="importFeedback()">导入</button></details></div>
    ${fbs.feedback.length ? `<table><tr><th>问题</th><th>期望</th><th>程度</th><th>状态</th><th>标签</th><th>备注</th><th></th></tr>${fbRows}</table>`
      : `<p class="muted small">尚无专家意见。可在上方添加，或运行原始测评后由系统按评价标准诊断。</p>`}
    ${sugg && sugg.aspects && sugg.aspects.length ? `<div class="small" style="margin-top:8px"><b>系统归纳的检查方面</b>：
      ${sugg.aspects.map(a => `${esc(a.tag)}（${a.count}条${a.severe ? "，含严重" + a.severe + "条" : ""}）`).join("；")}
      <span class="muted">——需人工确认后作为检查项；标签描述现象，不自动等同于原因。</span></div>` : ""}
  </div>
  <div class="card">
    <b>标签库</b>
    <div class="flex">
      <div><label>新标签</label><input id="tag-name" placeholder="名称"></div>
      <div style="flex:2"><label>定义（描述现象，不定义原因）</label><input id="tag-def"></div>
      <div style="flex:0"><label> </label><button class="grey" onclick="addTag()">添加</button></div>
    </div>
    ${tags.tags.length ? `<table><tr><th>标签</th><th>定义</th><th>状态</th><th></th></tr>${tagRows}</table>` : ""}
  </div>
  <div class="card">
    <b>评级规则（默认 ABCD，可自定义）</b>
    ${rule ? `${pill(`v${rule.version_no}`, "brand")} ${pill(rule.status === "published" ? "已发布" : "草稿", rule.status === "published" ? "ok" : "warn")}
      <table><tr><th>等级</th><th>含义</th><th>展示依据</th></tr>
      ${rule.levels.map(l => `<tr><td><b>${esc(l.code)}</b> ${esc(l.name)}</td><td class="small">${esc(l.meaning)}</td>
        <td class="small">${esc(l.display_basis)}</td></tr>`).join("")}</table>
      <p class="muted small">${esc(rule.note || "")} 规则修改产生新版本，历史评价不被重新解释。</p>`
      : `<p class="muted small">尚未创建评级规则。ABCD 仅为首个支持方案：A=原错误全部避免、B=部分避免、C=没有避免、D=出现更多问题或明显退步；严重新增问题优先判D；始终同时展示原问题改善与新增问题两个维度。</p>
         <button onclick="createRatingRule()">创建 ABCD 评级规则草案</button>`}
  </div>
  <div class="card">
    <b>试评一个案例（检查评价方式是否合理）</b>
    <p class="muted small">展示判定和依据，允许专家确认或纠正。单个试评用于理解与调试，不等于自动评价器已经可靠。</p>
    <div class="flex">
      <div><label>案例</label><select id="rv-item">${itemOpts}</select></div>
      <div style="flex:0"><label> </label><button class="grey" onclick="suggestReview()">生成评级建议</button></div>
    </div>
    <div id="rv-suggest"></div>
  </div>
  </details>
  <section class="card wf-card">
    <h2 class="wf-heading">运行摘要</h2>
    <dl class="wf-overview">
      <div><dt>优先目标</dt><dd>${esc(p.contract.goal || "建议先在第一步填写优化目标")}</dd></div>
      <div><dt>执行与评价</dt><dd>第三步确认三种角色的连接、模型和预算，保存后第四步复用。演示连接仅用于检查流程。</dd></div>
      <div><dt>不能退步的要求</dt><dd>普通回退按冻结协议的容忍量检查，严重错误由服务端单独阻断。</dd></div>
    </dl>
    <p class="small muted">启动时设置轮数与用量上限，预算耗尽时自动暂停，验收预留单独保护。人工参与模式每轮等待评价，自动模式遇到关键分歧时请求人工处理。</p>
    <div class="wf-actions">
      <a href="#/proj/${p.id}/materials" role="button" class="nav-button grey">返回材料</a>
      <button id="ins-next" disabled>开始原始测评 →</button>
      <span class="small" id="ins-next-note" role="status"></span>
    </div>
  </section>`;
};
async function addFeedback() {
  const item = document.getElementById("fb-item").value;
  try {
    await api("POST", `/projects/${state.pid}/expert_feedback`, {
      item_id: item, problem: document.getElementById("fb-problem").value,
      quote: document.getElementById("fb-quote").value,
      expected: document.getElementById("fb-expected").value,
      severity: document.getElementById("fb-sev").value,
      tags: document.getElementById("fb-tags").value.split(/[，,]/).map(s => s.trim()).filter(Boolean),
      remark: document.getElementById("fb-remark").value, status: "confirmed_error" });
    toast("专家意见已登记（原话与备注保留原文）");
    route();
  } catch (e) { toast(errText(e), true); }
}
async function confirmFeedback(fid) {
  await api("PUT", `/expert_feedback/${fid}`, { status: "confirmed_error" });
  toast("已确认；该问题将进入优化目标"); route();
}
async function importFeedback() {
  try {
    const r = await api("POST", `/projects/${state.pid}/expert_feedback/import`,
      { content: document.getElementById("fb-import").value });
    toast(`导入 ${r.created} 条；${r.errors.length ? "错误 " + r.errors.length + " 条（逐行显示，不静默丢弃）" : "无错误"}`);
    route();
  } catch (e) { toast(errText(e), true); }
}
async function addTag() {
  try { await api("POST", `/projects/${state.pid}/tags`,
    { name: document.getElementById("tag-name").value, definition: document.getElementById("tag-def").value });
    route(); } catch (e) { toast(errText(e), true); }
}
async function retireTag(tid) { await api("POST", `/tags/${tid}/retire`); route(); }
async function createRatingRule() {
  const r = await api("POST", `/projects/${state.pid}/rating_rules`);
  toast("ABCD 评级规则草案已创建：" + r.id);
  route();
}
async function suggestReview() {
  const rules = await api("GET", `/projects/${state.pid}/rating_rules`);
  const rule = rules.rules[rules.rules.length - 1];
  if (!rule) { toast("请先创建评级规则", true); return; }
  const item = document.getElementById("rv-item").value;
  const s = await api("POST", `/projects/${state.pid}/case_reviews/suggest`,
    { item_id: item, rule_id: rule.id });
  const box = document.getElementById("rv-suggest");
  box.innerHTML = `
    <div class="check" style="margin-top:8px"><span class="dot">●</span>
      <span style="flex:1">建议评级 <b>${esc(s.rating)}</b> —— ${esc(s.basis)}
      <div class="muted small">${esc(s.note)}</div></span></div>
    ${s.resolutions.map(r => `<div class="small muted">问题「${esc(r.problem)}」→ ${esc(r.status)}</div>`).join("")}
    <div style="margin-top:6px"><button onclick="confirmReview('${item}','${rule.id}','${s.rating}')">确认该评级（人工确认）</button></div>`;
}
async function confirmReview(item, rule, rating) {
  try {
    await api("POST", `/projects/${state.pid}/case_reviews`,
      { item_id: item, rule_id: rule, rating, source: "human_confirmed" });
    toast("点评质量评价已记录（来源：人工确认）");
  } catch (e) { toast(errText(e), true); }
}

/* ---------------- 第三步：原始测评（§7） ---------------- */
function isBaselineRun(r) {
  const o = (r.snapshot && r.snapshot.optimization) || {};
  return o.strategy !== "gepa" && parseInt(o.max_rounds || o.max_candidates || 0) === 0;
}
PAGES.baseline = async (p,inspection) => {
  const prog = await getProgress(p.id);
  const [runs, ps, rs] = await Promise.all([
    api("GET", `/projects/${p.id}/runs`), api("GET", `/projects/${p.id}/prompts`),
    api("GET", `/projects/${p.id}/rubrics`)]);
  const baselineRuns = runs.runs.filter(r => isBaselineRun(r) && TaskInspector.runAllowed(inspection,r));
  const latest = baselineRuns.find(r => r.state === "completed");
  const pvOpts = ps.prompts.map(v =>
    `<option value="${v.id}">${esc(v.name)} v${v.version_no}（${esc(originLabel(v.origin))}）</option>`).join("") ||
    "<option value=\"\">（尚未创建提示词——请回第一步准备材料）</option>";
  const rubOpts = rs.rubrics.filter(r => r.status === "published")
    .sort((a,b)=>b.version_no-a.version_no)
    .map(r => `<option value="${r.id}">v${r.version_no}（已发布）</option>`).join("") ||
    "<option value=\"\">（尚未发布评价标准——请回第二步确认怎么评）</option>";
  let problemsHtml = "";
  if (latest) {
    const probs = [];
    for (const [iid, per] of Object.entries(latest.baseline_problems || {})) {
      for (const fbk of (per.items || [])) probs.push({ iid, ...fbk });
    }
    problemsHtml = probs.length ? `
      <table><tr><th>案例</th><th>核查的问题</th><th>自动核查</th></tr>
      ${probs.map(x => `<tr><td class="small">${esc(x.iid.slice(0, 12))}…</td>
        <td class="small">${esc(x.feedback_id)}</td><td>${pill(x.status === "resolved" ? "已解决" :
        x.status === "partial" ? "部分存在" : x.status === "unresolved" ? "仍存在" : "无法判断", "warn")}</td></tr>`).join("")}</table>
      <p class="muted small">先展示主要问题；每条问题的证据可在运行事件流与输出详情中追溯。</p>`
      : `<p class="muted small">原始测评已完成。该项目尚未登记专家问题，系统按评价标准维度诊断；可回到“确认怎么评”补充专家意见。</p>`;
  }
  return `
  ${stepBar(prog, p.id)}
  ${TaskInspector.gate(p,inspection)}
  <section class="card wf-card">
    <h2 class="wf-heading">原始测评</h2>
    <div class="wf-grid wf-baseline">
      <div><label for="bl-prompt">基线提示词版本</label><select id="bl-prompt">${pvOpts}</select></div>
      <div><label for="bl-rubric">评价标准（已发布）</label><select id="bl-rubric">${rubOpts}</select></div>
      <div><button data-new-run onclick="startBaselineRun()"
        title="把当前提示词在开发案例上完整测一遍">运行原始测评</button></div>
    </div>
    <p class="small muted">先用选定的标准测清原版的问题。历史输出仅在来源与配置可比时用于正式对照，否则只做诊断。运行使用下方的模型和预算。</p>
  </section>
  ${await executionSettingsForm(p)}
  <section class="card wf-card">
    <h2 class="wf-heading">测评结果与问题清单</h2>
    ${baselineRuns.length && baselineRuns[0] !== latest ? `<p>最近一次测评：${pill(runStateLabel(baselineRuns[0].state), baselineRuns[0].state === "failed" ? "bad" : "warn")}
      <a href="#/proj/${p.id}/run/${esc(baselineRuns[0].id)}">查看运行详情</a>${latest ? "，以下为上一次完成的测评。" : ""}</p>` : ""}
    ${latest ? `<div class="kv">
      <div>原版${runMetricLabel(latest)}</div><div>${runMetricValue(latest, latest.baseline_score)}</div>
      <div>运行</div><div class="small"><a href="#/proj/${p.id}/run/${latest.id}">${esc(latest.id)}</a>
      （可独立访问，刷新后仍是对应运行）</div></div>${TaskInspector.metricSummary("原版诊断",latest.baseline_metric_summary)}${problemsHtml}`
      : baselineRuns.length ? "" : `<p class="muted small">尚未运行原始测评。点击上方“运行原始测评”：系统按已确认的评价方案测评原始提示词。</p>`}
    <div class="wf-actions">
      <p class="muted small">确认问题清单后，再按这些问题开始自动优化。</p>
      ${latest ? `<a class="wf-cta" href="#/proj/${p.id}/optimize">按这些问题开始自动优化 →</a>` :
        '<button disabled>按这些问题开始自动优化 →</button>'}
    </div>
  </section>`;
};
async function startBaselineRun() {
  try {
    const run = await startRunCommon({ max_rounds: 0, dev_sample_size: 8, min_delta: 0.02 });
    toast(run.reused_active_task ? '已返回已有任务，没有重复启动' : "原始测评已启动（离开页面不影响运行）");
    route();
  } catch (e) { toast(errText(e), true); }
}

/* ---------------- 运行启动公共逻辑 ---------------- */
async function executionSettingsForm(p) {
  const [saved, conns] = await Promise.all([api('GET',`/projects/${p.id}/execution-settings`),api('GET','/settings/connections')]);
  window._executionSettings = {pid:p.id,...saved,connections:conns.connections};
  const labels = {generation:'出结果',evaluation:'检查结果',optimizer:'改提示词'};
  const config=saved.config;
  return `<section class="card wf-card" id="execution-settings">
    <h2 class="wf-heading">模型与投入上限</h2>
    <p class="small muted">三个角色可以复用同一连接，也可分别选择。保存只影响新运行；已有任务继续使用冻结配置。演示模型仅用于检查流程。</p>
    ${Object.entries(labels).map(([role,label])=>`<div class="wf-role"><label for="exec-${role}-conn">${label}：连接</label><select id="exec-${role}-conn" onchange="executionConnectionChanged('${role}')">${!conns.connections.some(c=>c.id===config.models[role].connection_id) ? '<option value="" selected>原连接不存在，请重新选择</option>' : ''}${conns.connections.map(c=>`<option value="${esc(c.id)}" ${config.models[role].connection_id===c.id?'selected':''}>${esc(c.name)} · ${c.provider==='mock'?'演示，不证明真实效果':'真实接口，可能产生费用'}</option>`).join('')}</select>
      <label for="exec-${role}-model">${label}：模型名称</label><input id="exec-${role}-model" value="${esc(config.models[role].model || conns.connections.find(c=>c.id===config.models[role].connection_id)?.model || '')}">
      <details><summary>${label}的调用参数</summary><p class="small muted">留空使用模型默认值；生成参数会覆盖提示词版本中的同名参数。</p><div class="wf-grid wf-budget">${['temperature','top_p','max_tokens','seed'].map(key=>`<div><label for="exec-${role}-${key}">${esc(key)}</label><input type="number" step="any" id="exec-${role}-${key}" value="${esc(config.models[role].params?.[key] ?? '')}"></div>`).join('')}</div></details></div>`).join('')}
    <div class="wf-grid wf-budget">
      <div><label for="exec-budget-mode">预算方式</label><select id="exec-budget-mode"><option value="token" ${config.budget.mode==='token'?'selected':''}>Token用量</option><option value="money" ${config.budget.mode==='money'?'selected':''}>金额估算（须已配置同币种单价）</option></select></div>
    ${[['total_limit','总额度'],['search_limit','搜索额度'],['acceptance_limit','独立验收预留']].map(([key,label])=>`<div><label for="exec-${key}">${label}</label><input type="number" step="any" min="0" id="exec-${key}" value="${esc(config.budget[key])}"></div>`).join('')}
    </div>
    <p class="small muted">搜索额度与验收预留之和不能超过总额度。无可信单价时选择Token；额度耗尽会暂停。真实连接不等于评价器已通过校准。</p>
    <div class="wf-actions"><button id="exec-save" onclick="saveExecutionSettings()">保存本项目运行设置</button><span id="exec-status" role="status" class="small"></span>
    <a href="#/settings">管理模型连接与单价</a></div>
  </section>`;
}
function executionConnectionChanged(role) {
  const connection=window._executionSettings.connections.find(c=>c.id===document.getElementById(`exec-${role}-conn`).value);
  document.getElementById(`exec-${role}-model`).value=connection?.model || '';
}
async function persistExecutionSettings() {
  const current=window._executionSettings;
  if(!current || current.pid!==state.pid || !document.getElementById('execution-settings')) throw new Error('请重新加载本项目运行设置');
  const config={models:{},budget:{mode:document.getElementById('exec-budget-mode').value}};
  for(const role of ['generation','evaluation','optimizer']) {
    const params={};
    for(const key of ['temperature','top_p','max_tokens','seed']) {
      const value=document.getElementById(`exec-${role}-${key}`).value.trim();
      if(value!=='') params[key]=Number(value);
    }
    config.models[role]={connection_id:document.getElementById(`exec-${role}-conn`).value,
      model:document.getElementById(`exec-${role}-model`).value.trim(),params};
  }
  for(const key of ['total_limit','search_limit','acceptance_limit']) config.budget[key]=document.getElementById(`exec-${key}`).value;
  const saved=await api('PUT',`/projects/${state.pid}/execution-settings`,{config,context_hash:current.context_hash});
  if (state.pid !== current.pid || current !== window._executionSettings || !document.getElementById('exec-status')) {
    throw new Error('项目或页面已切换，未启动新运行。');
  }
  window._executionSettings={...current,...saved};
  document.getElementById('exec-status').textContent='已保存；新运行将按以上配置执行';
  return saved.config;
}
async function saveExecutionSettings() {
  try { await persistExecutionSettings(); toast('运行设置已保存，不会调用模型'); }
  catch(error) { toast(errText(error),true); }
}
// Keep a lost-response key for the same draft only. A retry must not
// accidentally buy a second run.
const startingRuns = new Set(), uncertainStarts = new Map();
async function submitRunOnce(launch) {
  const pid = state.pid, route = location.hash;
  if (startingRuns.has(pid)) throw new Error("本项目正在提交，请勿重复点击。");
  const current = () => {
    if (state.pid !== pid || location.hash !== route) throw new Error("页面已切换，请在原项目查看任务状态。");
  };
  startingRuns.add(pid);
  try { return await launch(pid, current); }
  finally { startingRuns.delete(pid); }
}
async function createRunRequest(pid, draft, current) {
  current();
  const previous = uncertainStarts.get(pid), payload = JSON.stringify(draft);
  const key = previous?.payload === payload ? previous.key :
    "ui-" + Date.now() + "-" + Math.random().toString(36).slice(2, 8);
  uncertainStarts.set(pid, {payload, key});
  const result = await api("POST", `/projects/${pid}/runs`, draft, {"Idempotency-Key":key});
  uncertainStarts.delete(pid);
  current();
  return result;
}
function startRunCommon(opt) {
  return submitRunOnce((pid, current) => prepareRun(opt, pid, current));
}
async function prepareRun(opt, pid, current) {
  const progress = await api('GET', `/projects/${pid}/progress`);
  current();
  if (progress.active_task) {
    location.hash = `#/proj/${pid}/${progress.next_page}`;
    return {...await api('GET', `/runs/${progress.active_task.run_id}`), reused_active_task:true};
  }
  TaskInspector.canStart(pid);
  const [ps, rs, mans] = await Promise.all([
    api("GET", `/projects/${pid}/prompts`),
    api("GET", `/projects/${pid}/rubrics`),
    api("GET", `/projects/${pid}/manifests`)]);
  current();
  const pvEl = document.getElementById("bl-prompt") || document.getElementById("ex-pv");
  const rubEl = document.getElementById("bl-rubric") || document.getElementById("ex-rubric");
  const baseline = (pvEl && pvEl.value) || (ps.prompts[ps.prompts.length - 1] || {}).id;
  const rubric = (rubEl && rubEl.value) ||
    ((rs.rubrics.filter(r => r.status === "published").slice(-1)[0]) || {}).id;
  if (!baseline || !rubric) { throw new Error("需要先准备提示词并发布评价标准（第二步）"); }
  // The advanced page can still have an older project's list in memory.
  const dev = await api("GET", `/projects/${pid}/items?split=dev&size=100`);
  current();
  const devIds = dev.items.map(i=>i.id);
  if (!devIds.length) { throw new Error("需要先导入案例并分配到开发集（dev）"); }
  let selectIds = [];
  const selectionControl = document.getElementById("op-selection");
  if (selectionControl && selectionControl.value === "required") {
    const selection = await api("GET", `/projects/${pid}/items?split=select&size=100`);
    current();
    selectIds = selection.items.map(i => i.id);
    if (!selectIds.length) {
      selectionControl.focus();
      throw new Error(opt.strategy === 'gepa' ? "GEPA 必须补充独立选择案例才能开始。"
        : "请补充独立选择案例，或将“候选选择依据”改为“仅开发案例探索”。");
    }
    if (selection.total > selectIds.length) throw new Error("选择案例超过当前界面可加载数量，请在实验配置中明确指定完整选择列表。");
  }
  const finalSource = document.getElementById("op-final-eval")?.value || "human";
  const judge = finalSource === "model" ? document.getElementById("op-judge")?.value : null;
  if (finalSource === "model" && !judge) throw new Error("请选择已校准、已通过严重风险审计的评价器，或改用人工盲评。");
  TaskInspector.canStart(pid);
  const execution=await persistExecutionSettings();
  const draft = {
    mode: "explore", prompt: { baseline_id: baseline }, rubric_id: rubric, judge_id: judge,
    manifest_id: (mans.manifests[0] || {}).id || "",
    data: { dev_item_ids: devIds, select_item_ids: selectIds },
    models: execution.models,
    optimization: opt,
    acceptance: { evaluation_source: finalSource },
    budget: execution.budget,
  };
  return createRunRequest(pid, TaskInspector.bindRun(pid,draft), current);
}

/* ---------------- 第四步：自动优化（§8） ---------------- */
PAGES.optimize = async (p,inspection) => {
  const prog = await getProgress(p.id);
  const [ps, rs, js, plan] = await Promise.all([
    api("GET", `/projects/${p.id}/prompts`),
    api("GET", `/projects/${p.id}/rubrics`), api("GET", `/projects/${p.id}/judges`),
    api("GET", `/projects/${p.id}/group-plan`).catch(()=>null)]);
  const nSelect = plan?.items.filter(i=>i.split==='select').length;
  const nDev = plan?.items.filter(i=>i.split==='dev').length;
  const judges = js.judges.filter(j => j.status === 'audited' && j.metrics?.admission?.eligible === true
    && j.metrics.admission.severe_admission === true && j.metrics.severity_audit?.audit_id);
  const pubRub = rs.rubrics.filter(r => r.status === "published").sort((a,b)=>b.version_no-a.version_no);
  const pvOpts = ps.prompts.map(v => `<option value="${v.id}">${esc(v.name)} v${v.version_no}（${esc(originLabel(v.origin))}）</option>`).join("");
  const rubOpts = pubRub.map(r => `<option value="${r.id}">v${r.version_no}（已发布）</option>`).join("");
  return `
  ${stepBar(prog, p.id)}
  ${TaskInspector.gate(p,inspection)}
  <section class="card wf-card wf-optimize">
    <h2 class="wf-heading">启动自动优化</h2>
    <p class="muted small">系统根据失败案例提出修改、重新测评并比较候选。默认连续执行，达到目标或轮数上限、连续无改善、主动停止或出错时结束。完成后请锁定待验证版本。</p>
    <div class="wf-grid">
      <div><label for="ex-pv">基线提示词版本</label><select id="ex-pv">${pvOpts}</select></div>
      <div><label for="ex-rubric">评价标准（已发布）</label><select id="ex-rubric">${rubOpts}</select></div>
      <div><label for="op-rounds">优化轮数上限</label><input id="op-rounds" type="number" min="1" max="10000" value="3"></div>
      <div hidden><label for="op-gepa-rounds">GEPA 迭代上限（轮）</label><input id="op-gepa-rounds" type="number" min="1" max="10000" value="3" disabled>
        <p class="muted small">未产生候选也算一轮。连续无改善指完整可评的选择集平均分未提高。</p></div>
      <div><label for="op-stall">连续无改善停止（轮）</label><input id="op-stall" type="number" min="1" max="10000" value="2"></div>
      <div><label for="op-delta">最小改善阈值</label><input id="op-delta" type="number" step="0.01" value="0.05"></div>
      <div><label for="op-len">提示词长度上限（字）</label><input id="op-len" type="number" value="4000"></div>
      <div><label for="op-sample">开发集抽样</label><input id="op-sample" type="number" value="8"></div>
      <div><label for="op-strategy">搜索策略</label><select id="op-strategy" onchange="updateOptimizationStrategy()">
        <option value="reflection">反思式逐轮优化</option>
        <option value="single">单次反思改写</option>
        <option value="gepa">GEPA 前沿搜索（可选扩展）</option></select>
        <p class="muted small">GEPA只优化提示词正文，须安装锁定版本并准备独立select案例；安装说明见 README。</p></div>
      <div hidden><label for="op-gepa-calls">GEPA 案例评价上限（次）</label><input id="op-gepa-calls" type="number" min="1" max="10000" value="40" disabled>
        <p class="muted small">这不是模型请求数。最低为选择案例数 × 2 + 2。默认每批 3 条，首轮额度紧时预先改为 1 或 2 条；不拆开配对或选择集。生成、改写和完整复核另受模型请求与费用预算限制。</p></div>
      <div><label for="op-selection">候选选择依据</label><select id="op-selection" aria-describedby="op-selection-note" onchange="updateSelectionNote()"><option value="required">独立选择案例（推荐）</option><option value="explore">仅开发案例探索，结果只供参考</option></select>
      <p id="op-selection-note" role="status" class="small" data-dev="${nDev ?? ''}" data-select="${nSelect ?? ''}">${esc(selectionNote(nDev,nSelect,false,false))}</p>
      <a class="small" href="#/proj/${p.id}/evaluate">补充例子并冻结用途</a>
      <p class="muted small">选择案例按运行前的固定列表比较，不进入改写证据。选择表现用于搜索取舍，最终仍须新的封存考题验证。</p></div>
      <div><label for="op-human">人工参与模式</label><select id="op-human"><option value="">自动连续执行</option>
        <option value="1">每轮等待人工评价</option></select><p class="muted small">GEPA目前连续搜索；预算暂停和主动停止仍可用。</p></div>
      <div><label for="op-final-eval">独立考试的最终评价</label><select id="op-final-eval" onchange="document.getElementById('op-judge-field').hidden = this.value !== 'model'"><option value="human">人工逐侧盲评</option><option value="model" ${judges.length ? '' : 'disabled'}>模型评价（须独立校准）</option></select>
      <div id="op-judge-field" hidden><label for="op-judge">最终评价器</label><select id="op-judge">
        <option value="">请选择与评价标准和模型配置匹配的评价器</option>
        ${judges.map(j => `<option value="${esc(j.id)}">评价器 v${j.version_no} · 标准 v${pubRub.find(r => r.id === j.rubric_id)?.version_no ?? '-'}</option>`).join('')}</select></div>
      <p class="muted small">运行启动前冻结。人工逐侧判断可用性及严重错误，提交后不可修改。模拟模型或合成材料仅供试用。
      ${judges.length ? '' : `尚无通过评分与严重风险审计的评价器。<a href="#/proj/${p.id}/judge">查看校准</a>`}</p></div>
    </div>
    ${searchLimitFields("op")}
    <div class="wf-actions"><fieldset id="op-selection-gate" ${nDev===0 || nSelect===0 || nSelect>100 ? 'disabled' : ''}>
    <button data-new-run onclick="startOptimizeRun()" aria-describedby="op-selection-note">启动自动优化</button></fieldset>
    <span class="muted small">按下方模型与预算启动；演示连接不花钱，真实接口可能产生费用。验收预留单独保护。</span></div>
  </section>
  <div class="wf-history">${await renderRunList(p)}</div>
  ${await executionSettingsForm(p)}`;
};
function searchLimitFields(prefix) {
  return `<details style="margin-top:10px"><summary>停止条件（可选）</summary>
    <div class="grid2">
      <div><label for="${prefix}-max-calls">搜索模型请求上限（次）</label>
        <input id="${prefix}-max-calls" type="number" min="1" max="1000000" placeholder="不另设次数限制">
        <p class="muted small">生成、评价、改写和重试合计。未确认请求也占一次，读取已有结果不重复计数。达到上限不能再派发，独立验收另计。</p></div>
      <div><label for="${prefix}-timeout">搜索期限（秒）</label>
        <input id="${prefix}-timeout" type="number" min="1" max="604800" placeholder="不另设时间限制">
        <p class="muted small">从创建运行起计，包含暂停。到期不再派发，在途请求仍入账。</p></div>
      <div><label for="${prefix}-target">目标分</label>
        <input id="${prefix}-target" type="number" min="0" max="3" step="any" placeholder="不另设目标">
        <p class="muted small" id="${prefix}-target-help">开发样本须全部可评且无严重错误。普通评分 0 到 3，内容协议按可用率 0 到 1。</p></div>
    </div>
    <p class="muted small">以上条件在启动后冻结。无论是否填写，都受已设的用量或金额预算约束。</p></details>`;
}
function searchModeFields(prefix, strategy) {
  const gepa = strategy === "gepa";
  const ordinary = document.getElementById(prefix === "op" ? "op-rounds" : "ex-cand");
  ordinary.parentElement.hidden = gepa;
  const rounds = document.getElementById(prefix + "-gepa-rounds");
  rounds.parentElement.hidden = !gepa;
  rounds.disabled = !gepa;
  document.getElementById(prefix + "-gepa-calls").parentElement.hidden = !gepa;
  const target = document.getElementById(prefix + "-target");
  target.max = gepa ? "1" : "3";
  document.getElementById(prefix + "-target-help").textContent = gepa
    ? "GEPA 目标是完整可评、无严重错误的选择集平均搜索分（0 到 1）。达标只停止探索，候选仍须复核和独立验证。"
    : "开发样本须全部可评且无严重错误。普通评分 0 到 3，内容协议按可用率 0 到 1。";
}
function collectSearchLimits(prefix, strategy) {
  const options = {};
  const number = (id, optional = false) => {
    const el = document.getElementById(id);
    if (optional && !el.value && !el.validity.badInput) return null;
    if (!el.value || !el.checkValidity() || !Number.isFinite(el.valueAsNumber)) {
      el.closest("details")?.setAttribute("open", "");
      el.focus();
      throw new Error("请检查" + el.parentElement.querySelector("label").textContent + "的数值范围。");
    }
    return el.valueAsNumber;
  };
  if (strategy === "gepa") {
    options.gepa_max_metric_calls = number(prefix + "-gepa-calls");
    options.max_rounds = number(prefix + "-gepa-rounds");
  } else {
    options.max_rounds = strategy === "single" ? 1 : number(prefix === "op" ? "op-rounds" : "ex-cand");
  }
  options.stall_rounds = number(prefix + "-stall");
  for (const [key, id] of [["timeout_seconds", "-timeout"], ["max_model_calls", "-max-calls"], ["target_score", "-target"]]) {
    const n = number(prefix + id, true);
    if (n !== null) options[key] = n;
  }
  return options;
}
function searchUsageNote(r) {
  const u = r.search_usage;
  if (!u) return "";
  const counts = u.model_calls_by_role || {};
  const model = "搜索模型请求 " + u.model_calls + (u.max_model_calls ? "/" + u.max_model_calls : "")
    + " 次（生成 " + counts.generation + "，评价 " + counts.evaluation + "，改写 " + counts.optimizer + "），含重试及未确认请求。";
  const stop = { metric_budget: "剩余额度不足以开始下一整轮", selection_target: "已达选择集目标",
    max_rounds: "达到迭代上限", stalled_no_gain: "选择集连续无改善", sdk_stop: "搜索引擎停止" };
  const count = u.metric_calls_source === "legacy_events" ? "：历史日志已记录 " + u.metric_calls + " 次（总数未知）"
    : u.metric_calls_source === "legacy_summary" ? "：旧版摘要记录 " + u.metric_calls + " 次"
    : " " + (u.metric_calls ?? "未知") + "/" + u.metric_call_limit + " 次";
  const metric = u.metric_call_limit == null ? "" : "GEPA 案例评价" + count
    + (u.rounds == null ? "" : "，迭代 " + u.rounds + " 轮")
    + (u.search_stop_reason ? "，" + (stop[u.search_stop_reason] || "已停止") : "") + "。";
  return '<p class="small muted" data-search-usage>' + esc(metric + model) + '</p>';
}
async function startOptimizeRun() {
  try {
    const strategy = document.getElementById("op-strategy").value;
    const r = await startRunCommon({
      strategy,
      ...collectSearchLimits("op", strategy),
      min_delta: +document.getElementById("op-delta").value,
      length_limit_chars: +document.getElementById("op-len").value || 4000,
      dev_sample_size: +document.getElementById("op-sample").value || 8,
      human_in_loop: !!document.getElementById("op-human").value,
    });
    toast(r.reused_active_task ? '已返回已有任务，没有重复启动' : "自动优化已启动：" + r.id);
    if (r.reused_active_task) return;
    location.hash = `#/proj/${state.pid}/run/${r.id}`;
  } catch (e) { toast(errText(e), true); }
}
function selectionNote(dev,count,explore,gepa) {
  if (dev == null || count == null) return '案例数量暂不可用，启动时将重新核对。';
  const prefix = `练习 ${dev} 条，独立选择 ${count} 条。`;
  if (!dev) return prefix + '请先准备练习案例。';
  if (explore && !gepa) return prefix + '只看练习表现，结果仅供探索，不能证明改善。';
  if (!count) return prefix + (gepa ? 'GEPA 必须补充独立选择案例才能开始。'
    : '默认模式暂不能开始。请补充独立选择案例，或主动选择“仅开发案例探索”。');
  return prefix + (count>100 ? '请选择实验配置，明确完整的比较列表。' : '仅用于比较版本，不参与改写。');
}
function updateSelectionNote() {
  const note = document.getElementById('op-selection-note');
  if (!note || !note.dataset.dev) return;
  const dev = Number(note.dataset.dev), count = Number(note.dataset.select);
  const explore = document.getElementById('op-selection').value==='explore';
  const gepa = document.getElementById('op-strategy').value==='gepa';
  note.textContent = selectionNote(dev,count,explore,gepa);
  // The inspector independently disables the inner button. An exploration
  // choice may clear this fieldset's gate but never the inspector's gate.
  document.getElementById('op-selection-gate').disabled = !dev || ((!explore || gepa) && (!count || count>100));
}
function updateOptimizationStrategy() {
  const strategy = document.getElementById("op-strategy").value;
  const rounds = document.getElementById("op-rounds");
  rounds.disabled = strategy === "single" || strategy === "gepa";
  if (strategy === "single") rounds.value = "1";
  if (strategy === "reflection") rounds.value = "3";
  const selection = document.getElementById("op-selection");
  if (strategy === "gepa") selection.value = "required";
  selection.disabled = strategy === "gepa";
  updateSelectionNote();
  document.getElementById("op-gepa-calls").disabled = strategy !== "gepa";
  searchModeFields("op", strategy);
  const human = document.getElementById("op-human");
  human.disabled = strategy === "gepa";
  if (strategy === "gepa") human.value = "";
}
function runStateLabel(s) {
  return { queued: "排队", running: "运行中", waiting_human: "等待人工参与", paused_budget: "预算暂停",
    paused_interrupted: "已暂停，待核对或恢复",
    stopping: "停止中", completed: "已完成", failed: "失败", cancelled: "已取消" }[s] || s;
}
function runStageLabel(stage) {
  const round = /^round_(\d+)$/.exec(stage);
  return round ? `第 ${round[1]} 轮` : ({baseline:"原始测评",gepa_search:"GEPA 搜索",review:"等待复核",
    queued:"排队",done:"已结束"})[stage] || (stage ? "详见事件日志" : "尚未开始");
}
function runStopLabel(s) {
  return { no_change:"本轮无修改建议", candidate_found: "发现保留候选", no_improvement: "无提升（保留基线）", stalled_no_gain: "连续无改善",
    search_call_limit: "已达搜索模型请求上限", search_timeout: "已达搜索期限",
    rewrite_stalled: "改写连续失败", target_reached: "达到目标", budget_exhausted: "预算耗尽",
    gepa_candidate_found: "GEPA搜索找到通过门槛的候选", review_required: "人工意见与自动评价冲突，待复核",
    user_cancelled: "主动停止", service_interrupted: "服务中断，待恢复", call_result_unconfirmed: "调用结果未知，待核对" }[s] || (s || "-");
}
function runOutcome(r) {
  if (isBaselineRun(r) && r.state==="completed" && ['no_improvement','no_change'].includes(r.stop_reason))
    return "原版测评完成，未执行改写";
  return runStopLabel(r.stop_reason);
}
async function renderRunList(p, advanced = false) {
  const runs = await api("GET", `/projects/${p.id}/runs`);
  const rows = runs.runs.map(r => {
    const strategy = (r.snapshot?.optimization || {}).strategy;
    const kind = isBaselineRun(r) ? pill("原始测评", "brand") :
      pill(strategy === "gepa" ? "GEPA搜索" : strategy === "single" ? "单次反思" : "反思式优化", "");
    const kept = (r.candidates || []).filter(c => c.decision === "kept").length;
    return `<tr><td class="small"><a href="#/proj/${p.id}/run/${r.id}">${esc(r.id)}</a></td>
    <td>${kind}</td><td>${pill(runStateLabel(r.state), r.state === "completed" ? "ok" : r.state === "failed" ? "bad" : "warn")}</td>
    <td class="small">${esc(runOutcome(r))}</td>
    <td class="small">${kept} 保留 / ${(r.candidates || []).length} 候选</td>
    <td class="small">${esc(fmtTime(r.created_at))}</td></tr>`;
  }).join("");
  if (advanced) return `<section class="card sec-card">
    <div class="sec-card-head">${secondaryHeading("历次运行")}${pill(`共 ${runs.runs.length} 条`)}</div>
    <p class="muted small">离开页面不取消运行。每次运行有独立地址，可以刷新后继续查看。</p>
    ${rows ? secondaryTable("历次运行", ["运行", "类型", "状态", "停止原因", "候选", "时间"], rows)
      : `<div class="empty sec-empty"><b>还没有运行过</b>
        <p>先做原始测评，找到原版问题，再启动自动优化。</p>
        <a href="#/proj/${esc(p.id)}/baseline" role="button" class="nav-button grey">去做原始测评</a>
      </div>`}</section>`;
  return `<div class="card"><b>历次优化</b>
    <p class="muted small">离开页面不取消运行；每次运行有独立地址，刷新后仍是对应运行（§12）。</p>
    ${runs.runs.length
      ? `<table><tr><th>运行</th><th>类型</th><th>状态</th><th>停止原因</th><th>候选</th><th>时间</th></tr>${rows}</table>`
      : `<div class="empty">还没有运行过。<br>
         建议顺序：先去<a href="#/proj/${p.id}/baseline">原始测评</a>看看现状差在哪，再回来启动自动优化。<br>
         <a href="#/proj/${p.id}/baseline" role="button" class="nav-button grey" style="margin-top:8px">去做原始测评</a></div>`}</div>`;
}
PAGES.runs = async (p) => renderRunList(p, true);

/* ---------------- 运行详情（独立可恢复路由 §8.4/§12） ---------------- */
let _pollTimer = null;
let _stateTimer = null;
let runViewRevision = 0;
function stopRunView() {
  clearInterval(_pollTimer); clearInterval(_stateTimer);
  return ++runViewRevision;
}
function budgetUnit(b) {
  return b.mode === "money" ? (Object.values(b.prices || {})[0]?.currency || "金额") : "token";
}
function fmtLedger(b) {
  const s = (b.spent || {}), r = (b.reserved || {});
  const sum = o => Object.values(o).reduce((a, x) => a + (Number(x) || 0), 0);
  const unit = budgetUnit(b);
  const fmt = value => Number(value || 0).toLocaleString(undefined,
    b.mode === "money" ? { maximumSignificantDigits: 12 } : { maximumFractionDigits: 0 });
  return `<div class="k">累计消耗 · 本地账本</div>
    <div class="v"><span>已用${b.mode === "money" ? "费用估算" : "用量"} </span>${fmt(sum(s))} ${esc(unit)}</div>
    <div class="sub2">搜索 ${fmt(s.search)} + 验收 ${fmt(s.acceptance)}<br>
      预留 ${fmt(sum(r))} ${esc(unit)}（含在途与费用未知调用）</div>`;
}
function runMetricLabel(r) {
  return r.snapshot?.task_protocol_binding ? '直接可用率' : '平均分';
}
function runMetricValue(r, value) {
  if (value == null) return '-';
  return r.snapshot?.task_protocol_binding ? (Number(value) * 100).toFixed(1) + '%' : Number(value).toFixed(3);
}
function editDiffText(diff) {
  if (!diff?.edits?.length) return "正文无变化。";
  const note = diff.granularity === "span" ? "大段改写按整块对照；不是最短字符编辑距离。\n" : "";
  return note + diff.edits.map((e, i) => [
    "变更 " + (i + 1),
    e.removed ? "− 旧文第 " + (e.old_start + 1) + " 字起：" + e.removed : "",
    e.added ? "＋ 新文第 " + (e.new_start + 1) + " 字起：" + e.added : ""
  ].filter(Boolean).join("\n")).join("\n\n");
}

async function showCandidateDiff(button) {
  const output = button.closest("details").querySelector("[data-diff-output]");
  output.hidden = false;
  output.textContent = "正在读取两个版本…";
  button.disabled = true;
  try {
    const diff = await api("GET", "/prompts/" + encodeURIComponent(button.dataset.parent)
      + "/diff?b_id=" + encodeURIComponent(button.dataset.child));
    output.textContent = editDiffText(diff.body_diff);
  } catch (error) {
    output.textContent = "读取差分失败：" + errText(error);
  } finally {
    button.disabled = false;
  }
}

function observedQuality(run, quality) {
  if (quality?.quality_n == null) return "";
  const counts = quality.state_counts || {};
  return "可评价 " + Number(quality.quality_n) + " 条，" + runMetricLabel(run) + " " +
    runMetricValue(run, quality.quality_score) + "；未知 " + Number(counts.unknown || 0) +
    "，调用异常 " + Number(counts.provider_error || 0) + "，人工分歧 " + Number(counts.human_conflict || 0);
}

function candidateAudit(run, c) {
  const a = c.revision_audit;
  if (!a?.cost || !a?.changes) return "";
  const cost = a.cost;
  const copies = (cost.duplicated_frozen || []).map(row =>
    esc(row.name || "冻结段") + "：" + Number(row.chars) + " 字 × " + Number(row.extra_copies));
  const labels = {dev: "练习", selection: "选择", original_dev: "原版练习", original_selection: "原版选择",
    parent_dev: "父版练习", parent_selection: "父版选择"};
  const parts = Object.entries(a.behavior || {}).map(([name, p]) =>
    '<div>' + esc(labels[name] || name) + "：可配对 " + Number(p.paired_n) + "/" + Number(p.total) +
    (p.previously_correct ? "；原有正确保留 " + Number(p.preserved) + "/" + Number(p.previously_correct) : "；无既有正例") +
    "；案例修复 " + p.fixed_ids.length + "，回退 " + p.regressed_ids.length + "，原可评价变未知 " +
    p.unverified_ids.length + "，人工分歧 " + p.conflict_ids.length + "。</div>").join("");
  const plan = (a.reflection_plan || []).map(m =>
    '<li>案例 ' + esc(m.case_id) + "：" + esc(m.current_rule) + "。可能原因：" + esc(m.cause_hypothesis) +
    "。最小修改：" + esc(m.minimal_edit) + "。应保留：" + esc(m.protect) + "。</li>").join("");
  return '<details class="small" data-candidate-audit="' + esc(c.candidate_id) + '">' +
    '<summary>查看修改与复测 · ' + esc(c.candidate_id) + " · v" + Number(a.parent_version) +
    " → v" + Number(a.candidate_version) + " · " + (cost.delta_chars >= 0 ? "+" : "") +
    Number(cost.delta_chars) + " 字" + (a.warnings?.length ? " · " + a.warnings.length + " 项提醒" : "") +
    (c.prompt_version_id === run.current_best_pv ? " · 当前保留版" : "") + "</summary>" +
    '<div class="out-text">' +
    (a.warnings || []).map(w => '<div data-candidate-warning>' + esc(w) + "</div>").join("") +
    (copies.length ? '<div>正文新增重复：' + copies.join("；") + "。</div>" : "") +
    '<p><b>修改内容：</b>' + esc(a.change_summary || "未提供摘要，请查看正文差分。") +
    '<br><b>修改假设：</b>' + esc(a.hypothesis || "未提供因果假设。") + "（未经因果验证）</p>" +
    (plan ? "<ul>" + plan + "</ul>" : "") +
    '<p>正文 ' + Number(cost.parent_chars) + " → " + Number(cost.candidate_chars) + " 字；" +
    "连同冻结段与固定标记 " + Number(cost.template_chars_before) + " → " + Number(cost.template_chars_after) +
    " 字。按变量替换前的模板计数，不是 Token 或实际费用。</p>" +
    '<div class="muted">候选' + esc(observedQuality(run, c)) + "</div>" + parts +
    '<p>仅核对明确的格式与冻结内容。自然语言是否偏离目标，仍需查看差分并独立验证。</p>' +
    '<button class="grey" type="button" data-candidate-diff onclick="showCandidateDiff(this)" data-parent="' +
    esc(a.parent_id) + '" data-child="' + esc(a.version_id) + '">查看正文差分</button>' +
    '<pre data-diff-output hidden aria-live="polite"></pre></div></details>';
}

async function pageRunDetail(rid) {
  const expected = `#/proj/${state.pid}/run/${rid}`;
  if (location.hash!==expected) return;
  const revision = stopRunView();
  const current = ()=>location.hash===expected && runViewRevision===revision;
  const r = await api("GET", `/runs/${rid}`);
  if (!current()) return;
  if (r.project_id !== state.pid) {
    setMain('<div class="card">该运行不属于当前项目，请从本项目的运行列表打开。</div>');
    return;
  }
  const usageCard = await usageReconciliationCard(rid, 'runs', !['cancelled','stopping','failed'].includes(r.state));
  if (!current()) return;
  const strategy = (r.snapshot?.optimization || {}).strategy || "reflection";
  const strategyLabel = strategy === "gepa" ? "GEPA前沿搜索" :
    strategy === "single" ? "单次反思改写" : "反思式逐轮优化";
  const live = ["running", "waiting_human", "paused_budget", "paused_interrupted", "stopping", "queued"].includes(r.state);
  const needsReview = r.stop_reason === "review_required";
  const canLock = r.state === "completed" && !r.locked_candidate && !needsReview;
  // This is a search score, not an independent verdict. Never auto-select a candidate.
  const kept = (r.candidates || []).filter(c => c.decision === "kept" && Number.isFinite(c.score));
  const best = kept.reduce((top, c) => !top || c.score > top.score ? c : top, null);
  const selected = r.locked_candidate
    ? r.candidates?.find(c => c.candidate_id === r.locked_candidate) : best;
  const baselineValue = r.baseline_measured ? runMetricValue(r, r.baseline_score)
    : (r.state === "running" ? "测评中…" : "尚未完成");
  const showVerify = r.locked_candidate && r.locked_candidate !== "baseline";
  // Only show a baseline usable rate here when every search case was assessable.
  const quality = r.baseline_quality;
  const hasRate = quality?.technical_unknown === 0 && quality.state_counts?.human_conflict === 0
    && Number.isFinite(quality.quality_usable_rate);
  const baselineRow = r.baseline_measured ? `<tr>
    <td data-label="候选">baseline</td><td data-label="决定">${pill("基线")}</td>
    <td data-label="${esc(runMetricLabel(r))}">${baselineValue}</td>
    <td data-label="可用率">${hasRate ? (quality.quality_usable_rate * 100).toFixed(0) + "%" : "—"}</td>
    <td data-label="底线检查">—</td><td data-label="长度">—</td>
    <td data-label="依据">原始版</td><td></td>
  </tr>` : "";
  const candRows = (r.candidates || []).map(c => `
    <tr><td class="small" data-label="候选">${esc(c.candidate_id)}</td>
    <td data-label="决定">${pill(c.decision === "kept" ? "保留" : c.decision === "retained_alt" ? "备选" : "淘汰",
        c.decision === "kept" ? "ok" : c.decision === "retained_alt" ? "brand" : "")}</td>
    <td data-label="${esc(runMetricLabel(r))}">${runMetricValue(r, c.score)}</td>
    <td data-label="可用率">${c.usable_rate != null ? (c.usable_rate * 100).toFixed(0) + "%" : ""}</td>
    <td class="small" data-label="底线检查">回退 ${c.regressions ?? "–"} / 严重 ${c.severe ?? "–"}${c.fixed_problems?.length ? " / 已解决专家意见 " + c.fixed_problems.length : ""}</td>
    <td class="small" data-label="长度">${c.length || ""} 字</td>
    <td class="small" data-label="依据"><details><summary>查看依据</summary>${esc(c.rationale || "未记录修改理由")}
      ${c.selection && c.selection.item_ids ? `<div class="muted small">固定比较案例 ${c.selection.item_ids.length} 条：${runMetricLabel(r)} ${runMetricValue(r, c.selection.baseline_score)} → ${runMetricValue(r, c.selection.candidate_score)}；${c.selection.passed ? "通过比较检查" : "未通过比较检查"}。这是搜索证据，尚需独立验证。</div>` : ""}</details></td>
    <td>${canLock && (c.decision === "kept" || c.decision === "retained_alt")
      ? `<button onclick="lockCand('${r.id}','${c.candidate_id}')">锁定为待验证</button>` : ""}</td></tr>`).join("");
  const roundCards = (r.rounds || []).map(rd => `
    <div class="card round">
      <div class="flex" style="align-items:baseline">
        <div style="flex:1"><b>第 ${rd.round_no} 轮</b>
          ${pill(rd.status === "scored" ? "已测评" : rd.status === "rewrite_failed" ? "改写失败" : "无修改",
            rd.status === "scored" ? "ok" : "warn")}</div>
        <div class="small muted">${esc(fmtTime(rd.created_at))}</div>
      </div>
      ${rd.hypothesis ? `<div class="small"><b>修改假设：</b>${esc(rd.hypothesis)}</div>` : ""}
      ${rd.rationale ? `<div class="small ${rd.status === "rewrite_failed" ? "" : "muted"}"><b>保留决定：</b>${esc(rd.rationale)}</div>` : ""}
      ${rd.status === "scored" ? `<div class="small muted">${runMetricLabel(r)} ${runMetricValue(r, rd.prev_score)} → ${runMetricValue(r, rd.score)}；
        可用率 ${(Number(rd.usable_rate) * 100 || 0).toFixed(0)}%；长度 ${rd.length_chars} 字</div>` : ""}
      ${rd.next_direction ? `<div class="small muted">下一轮方向：${esc(rd.next_direction)}</div>` : ""}
    </div>`).join("");
  const entering = document.querySelector(".detail-run")?.dataset.run !== rid;
  setMain(`
  <div class="detail-stack detail-run" data-run="${esc(r.id)}">
    <header class="detail-bar">
      <div>
        <div class="detail-inline">
          <h1>${isBaselineRun(r) ? "原始测评详情" : "优化运行详情"}</h1><code>${esc(r.id)}</code>
          ${pill(runStateLabel(r.state), r.state === "completed" ? "ok" : r.state === "failed" ? "bad" : "warn")}
        </div>
        <p class="small muted">${isBaselineRun(r) ? "原始测评" : strategyLabel} · 阶段 ${esc(runStageLabel(r.stage))}
          ${r.stop_reason ? ` · ${r.state === "waiting_human" ? "等待原因" : "停止原因"}：${esc(r.stop_reason === "call_result_unconfirmed" &&
          r.state === "paused_interrupted" && !r.reconciliation_required ? "已核对或授权，等待恢复" : runOutcome(r))}` : ""}</p>
      </div>
      <div class="detail-inline"><a href="#/proj/${state.pid}/runs">← 返回运行列表</a>
        ${showVerify ? `<a class="detail-action" href="#/proj/${state.pid}/verify">去用新例子验证 →</a>` : ""}
      </div>
    </header>
  ${r.state === "running" ? `<div class="card"><p class="muted small">正在执行${strategyLabel}${strategy === "gepa" ? `（案例评价上限 ${esc(r.snapshot.optimization.gepa_max_metric_calls || 40)} 次）` : `：第 ${r.round_no + 1} 轮`}。
    正在检查：原问题是否减少；其他判断是否退步；评分是否仍符合标准。未完成前不显示完成百分比。
    <b>运行结束后本页会自动刷新，无需手动操作。</b></p></div>` : ""}
  ${r.state === "waiting_human" ? `<div class="card focus"><b>等待人工参与</b>
    <p class="muted small">已保存第 ${r.round_no} 轮结果。只有点击继续才会进入下一轮，沿用本次冻结的材料、标准和意见。如需加入新意见，请停止本次优化后另建运行。</p>
    <button onclick="continueRun('${r.id}',${r.revision})">继续优化 →</button></div>` : ""}
  ${r.state === "paused_budget" ? `<div class="card"><b>预算暂停</b>
    <p class="muted small">剩余额度不足以预留下一次调用。已完成输出和费用未知预留保留；明确增加额度后恢复，价格及模型配置保持冻结。</p>
    <div class="flex">
      <div><label for="rb-total">新总额度（${esc(budgetUnit(r.budget))}）</label><input id="rb-total" type="number" min="0" step="${r.budget.mode === 'money' ? 'any' : '1'}" value="${esc(r.budget.total_limit)}"></div>
      <div><label for="rb-search">新搜索额度</label><input id="rb-search" type="number" min="0" step="${r.budget.mode === 'money' ? 'any' : '1'}" value="${esc(r.budget.search_limit)}"></div>
      <div><label for="rb-accept">验收预留</label><input id="rb-accept" type="number" min="0" step="${r.budget.mode === 'money' ? 'any' : '1'}" value="${esc(r.budget.acceptance_limit)}"></div>
    </div>
    <button onclick="saveBudgetAndResume('${r.id}',${r.revision})">保存新额度并恢复</button></div>` : ""}
  ${r.state === "paused_interrupted" ? `<div class="card"><b>${r.reconciliation_required ? '调用结果未知，等待核对' : '已暂停，等待继续'}</b>
    <p class="muted small">已保存的输出和候选保留，不会自动重发。${r.reconciliation_required ? '请先在下方核对原始调用；未核实的费用仍保留预留。' : '恢复会复用已保存的结果。'}</p>
    <button onclick="resumeInterruptedRun('${r.id}',${r.revision})" ${r.reconciliation_required ? 'disabled' : ''}>继续已保存的运行</button></div>` : ""}
  ${r.state === "stopping" ? '<div class="card">已停止派发新请求，正在等待在途调用返回并记账。</div>' : ""}
  ${r.state === "cancelled" && usageCard ? '<div class="card">运行已停止。仍有未核实的调用，费用预留继续保留，请在下方核对。</div>' : ""}
  ${r.state === "failed" && r.error ? `<div class="card">${esc(r.error)}</div>` : ""}
  <section class="stat-hero run-metrics" aria-label="本次运行概览">
    <div class="card stat">
      ${selected ? `<div class="k">${r.locked_candidate ? "锁定版本" : "最高保留候选"}${runMetricLabel(r)}</div>
        <div class="v">${runMetricValue(r, selected.score)}</div>
        <div class="sub2"><span>基线${runMetricLabel(r)}</span> ${baselineValue}</div>`
        : `<div class="k">基线${runMetricLabel(r)}</div><div class="v">${baselineValue}</div>
           <div class="sub2">所有候选都与原版比较</div>`}
    </div>
    <div class="card stat">
      <div class="detail-inline k">${r.locked_candidate ? "待验证版本" : best ? "得分最高的保留版本" : "待验证版本"}
        ${pill(r.locked_candidate ? "已锁定" : "未锁定", r.locked_candidate ? "ok" : "")}</div>
      <div class="v">${esc(r.locked_candidate || best?.candidate_id || (canLock ? "尚未选择" : "暂无"))}</div>
      <div class="sub2">${showVerify ? "可用新例子做最终检验" : r.locked_candidate === "baseline" ? "已保留原版"
        : needsReview ? "请先处理人工分歧" : canLock ? "在下方选择候选，或保留原版"
        : live ? "请等待运行完成" : "本轮未锁定候选"}</div>
    </div>
    <div class="card stat run-ledger">${fmtLedger(r.budget)}</div>
  </section>
  <div class="card">
    <h2>${isBaselineRun(r) ? "原版测评结果" : "候选版本对比"}</h2>
    ${(r.candidates || []).length ? `<table class="cand-table">
      <thead><tr><th>候选 ID</th><th>决定</th><th>${runMetricLabel(r)}</th><th>可用率</th><th>底线检查</th><th>长度</th><th>依据</th><th aria-label="操作"></th></tr></thead>
      <tbody>${candRows}${baselineRow}</tbody></table>`
      : isBaselineRun(r) ? `<p class="muted small">本次只测原版，不生成改写候选。请先核对原始结果，再决定是否自动优化。</p>`
      : `<p class="muted small">尚无候选${r.state === "completed" ? "：本轮没有产生值得保留的修改，保留基线为合法结果。" : ""}。</p>`}
    ${searchUsageNote(r)}
    ${needsReview ? '<p class="small">人工意见与自动评价存在分歧。请先复核材料与意见，再创建新运行；本轮不开放锁定或独立验收。</p>' : ''}
    ${r.baseline_quality?.quality_n != null ? '<p class="small muted">原版' + esc(observedQuality(r, r.baseline_quality)) +
      '。下方汇总分数和可用率使用全部尝试作分母，是保守搜索信号，不代表未知案例得零分。</p>' : ''}
    ${TaskInspector.metricSummary("原版诊断",r.baseline_metric_summary)}
    ${(r.candidates || []).map(c=>TaskInspector.metricSummary("候选 "+c.candidate_id,c.metric_summary)).join("")}
    ${r.snapshot?.task_protocol_binding ? `<p class="small muted">按已冻结内容协议评价：${esc(r.snapshot.task_protocol_binding.protocol.goal)}。低于任一可用门槛不能用其他高分补偿；未知保留单独状态，搜索中只使用保守占位信号。严重风险仍须独立核验。</p>` : ''}
    ${(r.candidates || []).map(c => candidateAudit(r, c)).join("")}
    <div style="margin-top:8px">
      ${canLock ? `<button class="grey" onclick="lockCand('${r.id}','baseline')">不采用候选，保留原版</button>` : ""}
      ${r.locked_candidate === "baseline" ? `<span class="muted small">已保留原版。如需对新版本做验证，可在“用新例子验证”页选择。</span>` : ""}
      ${live && r.state !== "stopping" ?
        `<button class="danger" onclick="cancelRun('${r.id}',${r.revision})">停止优化（保留已完成结果）</button>` : ""}
      <details class="small"><summary>事件流与日志（默认折叠）</summary><pre id="ev-out" class="small">加载中…</pre></details>
    </div>
  </div>
  ${roundCards ? `<section class="detail-group run-rounds"><h2>迭代轮次记录</h2>${roundCards}</section>` : ""}
  ${acceptanceTaskCard(r)}
  ${usageCard}
  </div>`);
  if (entering) window.scrollTo(0, 0);
  pollEvents(rid, 0, current);
  if (r.state === "running") _pollTimer = setInterval(() => pollEvents(rid, window._evCursor || 0, current), 2500);
  if (live) {
    // 运行态下轮询运行本身：状态一变（完成/失败/暂停/等待人工）立即整页刷新，避免用户面对滞后页面
    let lastState = r.state;
    _stateTimer = setInterval(async () => {
      try {
        const cur = await api("GET", `/runs/${rid}`);
        if (current() && (cur.state !== lastState || cur.revision !== r.revision ||
            cur.reconciliation_required !== r.reconciliation_required)) {
          clearInterval(_stateTimer); clearInterval(_pollTimer);
          pageRunDetail(rid);
        }
      } catch (e) { /* 静默重试 */ }
    }, 2500);
  }
}
async function usageReconciliationCard(rid, namespace = 'runs', allowRetry = true) {
  const result = await api("GET", `/${namespace}/${rid}/ledger/attempts`);
  const unknown = result.attempts.filter(row => ['usage_unknown', 'sent_unknown'].includes(row.status));
  if (!unknown.length) return '';
  return `<div class="card"><b>补录已核实的调用用量</b>
    <p class="small muted">请核对供应商记录后填写输入和输出token。响应丢失时还须补回原始文本与结束原因；系统按调用时冻结单价计算费用估算。</p>
    ${unknown.map(row => `<details><summary>${esc(row.attempt_id)} · ${esc(row.role)} · ${esc(row.model)}</summary>
      <p class="small muted">原请求指纹：${esc(row.request_hash)}</p>
      ${row.status === 'sent_unknown' ? `<p class="small">响应尚未确认，当前仍保留潜在费用。</p>
      <label>核实的原始响应文本</label><textarea id="usage-${row.attempt_id}-text"></textarea>
      <label>供应商结束原因</label><select id="usage-${row.attempt_id}-finish"><option value="">请选择已核实的原因</option><option value="stop">正常结束（stop）</option><option value="length">截断（length）</option></select>
      <label><input id="usage-${row.attempt_id}-unknown" type="checkbox">用量尚未核实：只补回响应，保留费用预留</label>` : ''}
      <div class="flex"><div><label>实际输入token</label><input id="usage-${row.attempt_id}-in" type="number" min="0" step="1"></div>
      <div><label>实际输出token</label><input id="usage-${row.attempt_id}-out" type="number" min="0" step="1"></div></div>
      <label>核对原因</label><input id="usage-${row.attempt_id}-reason">
      <label>供应商记录依据</label><textarea id="usage-${row.attempt_id}-evidence"></textarea>
      ${row.status === 'sent_unknown' ? `<label><input id="usage-${row.attempt_id}-notaccepted" type="checkbox">供应商已明确确认未受理且无费用（仅超时不能勾选）</label>
      <button class="secondary" onclick="confirmNotAccepted('${rid}','${row.attempt_id}','${row.request_hash}','${namespace}')">确认未受理，释放原预留</button>` : ''}
      ${allowRetry && row.status === 'sent_unknown' && !row.retry_authorization_json ? `<label><input id="usage-${row.attempt_id}-retry" type="checkbox">接受可能重复计费，授权一次新尝试；旧预留继续保留</label>
      <button class="secondary" onclick="authorizeRetry('${rid}','${row.attempt_id}','${row.request_hash}','${namespace}')">授权一次新尝试（保留旧预留）</button>` : row.retry_authorization_json ? `<p class="small muted">本请求已有一次新尝试授权（${row.retry_consumed ? '已使用' : '待使用'}），旧潜在费用仍保留。</p>` : ''}
      <button onclick="reconcileUsage('${rid}','${row.attempt_id}','${row.request_hash}',${row.status === 'sent_unknown'},'${namespace}')">${row.status === 'sent_unknown' ? '保存核实响应与用量' : '保存核实用量'}</button></details>`).join('')}</div>`;
}

async function reconcileUsage(rid, attemptId, requestHash, recoverResponse = false, namespace = 'runs') {
  try {
    const input = document.getElementById(`usage-${attemptId}-in`).value.trim();
    const output = document.getElementById(`usage-${attemptId}-out`).value.trim();
    const usageUnknown = recoverResponse && document.getElementById(`usage-${attemptId}-unknown`).checked;
    if (!usageUnknown && (!/^\d+$/.test(input) || !/^\d+$/.test(output) || !Number.isSafeInteger(Number(input)) || !Number.isSafeInteger(Number(output)))) {
      toast('请填写非负整数输入与输出token', true); return;
    }
    const body = {
      request_hash: requestHash, actual_in: usageUnknown ? null : Number(input), actual_out: usageUnknown ? null : Number(output),
      reason: document.getElementById(`usage-${attemptId}-reason`).value,
      evidence: document.getElementById(`usage-${attemptId}-evidence`).value};
    if (recoverResponse) {
      body.text = document.getElementById(`usage-${attemptId}-text`).value;
      body.finish = document.getElementById(`usage-${attemptId}-finish`).value;
      body.usage_known = !usageUnknown;
    }
    await api('POST', `/${namespace}/${rid}/ledger/${attemptId}/${recoverResponse ? 'reconcile-response' : 'reconcile-usage'}`, body);
    toast(usageUnknown ? '已补回响应，用量未知，费用预留继续保留' : '已保存核实用量，费用按冻结价格计算');
    if (namespace === 'runs') await pageRunDetail(rid); else await route();
  } catch (e) { toast(errText(e), true); }
}

async function confirmNotAccepted(rid, attemptId, requestHash, namespace = 'runs') {
  try {
    await api('POST', `/${namespace}/${rid}/ledger/${attemptId}/confirm-not-accepted`, {
      request_hash: requestHash, confirmed_not_accepted: document.getElementById(`usage-${attemptId}-notaccepted`).checked,
      reason: document.getElementById(`usage-${attemptId}-reason`).value,
      evidence: document.getElementById(`usage-${attemptId}-evidence`).value});
    toast('已释放原请求预留；恢复运行时新尝试仍须重新预留');
    if (namespace === 'runs') await pageRunDetail(rid); else await route();
  } catch (e) { toast(errText(e), true); }
}

async function authorizeRetry(rid, attemptId, requestHash, namespace = 'runs') {
  try {
    await api('POST', `/${namespace}/${rid}/ledger/${attemptId}/authorize-retry`, {
      request_hash: requestHash, confirmed_possible_duplicate: document.getElementById(`usage-${attemptId}-retry`).checked,
      reason: document.getElementById(`usage-${attemptId}-reason`).value,
      evidence: document.getElementById(`usage-${attemptId}-evidence`).value});
    toast('已记录一次新尝试授权；继续运行时重新预留，旧潜在费用保留');
    if (namespace === 'runs') await pageRunDetail(rid); else await route();
  } catch (e) { toast(errText(e), true); }
}

async function pollEvents(rid, cursor, current) {
  try {
    const r = await api("GET", `/runs/${rid}/events?cursor=${cursor}`);
    if (!current()) return;
    window._evCursor = r.events.length ? r.events[r.events.length - 1].seq : cursor;
    const el = document.getElementById("ev-out");
    if (el && r.events.length) {
      if (el.textContent.startsWith("加载中")) el.textContent = "";
      el.textContent += r.events.map(e => `[${e.seq}] ${e.type} ${JSON.stringify(e.payload)}`).join("\n") + "\n";
    }
  } catch (e) { /* 轮询失败静默重试 */ }
}
async function continueRun(rid, revision) {
  try {
    await api("POST", `/runs/${rid}/continue`, {revision});
    toast("已按本次冻结的配置继续优化");
    await pageRunDetail(rid);
  } catch (e) { toast(errText(e), true); await pageRunDetail(rid); }
}
async function saveBudgetAndResume(rid, revision) {
  try {
    const updated = await api("PATCH", `/runs/${rid}/budget`, {revision, limits: {
      total_limit: document.getElementById("rb-total").value.trim(),
      search_limit: document.getElementById("rb-search").value.trim(),
      acceptance_limit: document.getElementById("rb-accept").value.trim()}});
    await api("POST", `/runs/${rid}/resume`, {revision:updated.revision});
    await pageRunDetail(rid);
  } catch (e) { toast(errText(e), true); }
}
async function resumeInterruptedRun(rid, revision) {
  try { await api("POST", `/runs/${rid}/resume`, {revision}); await pageRunDetail(rid); }
  catch (e) { toast(errText(e), true); }
}
async function lockCand(rid, cid) {
  try {
    await api("POST", `/runs/${rid}/lock`, { candidate_id: cid });
    toast(cid === "baseline" ? "已保留原版。" : "已锁定待验证版本——最后一步：用“考题”做独立验证。");
    pageRunDetail(rid);
  } catch (e) { toast(errText(e), true); }
}
async function cancelRun(rid, revision) {
  try {
    const run = await api("POST", `/runs/${rid}/cancel`, {revision});
    toast(run.state === "stopping" ? "已请求停止，等待在途调用记账" :
      run.state === "cancelled" ? "已停止优化，保留已完成结果和未核实费用预留" : "运行已结束");
  } catch (e) { toast(errText(e), true); }
  await pageRunDetail(rid);
}

/* ---------------- 第五步：用新例子验证（§9） ---------------- */
function reportInfo(report) {
  if (report.decision === 'verified_improvement' && !report.formal_eligible) return ['历史结论，须重新核验', 'warn'];
  if (report.decision === 'no_improvement' && report.stats?.diff > 0) return ['样本有改善，尚未证实', 'warn'];
  return decisionInfo(report.decision);
}
function reportPill(report) {
  return pill(...reportInfo(report));
}
function decisionInfo(d) {
  const map = { trial_improvement: ["试验有改善，仅供试用", "warn"], verified_improvement: ["验证有效", "ok"], no_improvement: ["未见提升", "warn"],
    regression: ["存在退步", "bad"], inconclusive: ["证据不足（尚未证实）", "warn"],
    evaluation_invalid: ["评价无效", "bad"] };
  return map[d] || ["结论待核对", "warn"];
}
function decisionPill(d) {
  const [label, cls] = decisionInfo(d);
  return pill(label, cls);
}
function reportLink(pid, id) {
  return `<a href="#/proj/${esc(pid)}/report/${esc(id)}" title="打开只读报告">${esc(id)}</a>`;
}
function reportRow(pid,r,withTime=true) {
  const s = r.stats || {};
  return `<tr><td class="small">${reportLink(pid,r.id)}${r.candidate_ref === r.baseline_ref ? '（仅原版）' : ''}</td>
    <td>${reportPill(r)}</td><td>${Number.isFinite(s.diff) ? (s.diff * 100).toFixed(1)+'pp' : '未记录'}</td>
    <td class="small">考题 ${esc(s.group_n ?? '未记录')} 组（未知 ${esc(s.unknown ?? '未记录')}）</td>
    ${withTime ? `<td class="small">${esc(fmtTime(r.created_at))}</td>` : ''}</tr>`;
}
async function pageReportHistory(pid,id) {
  const current = pageGuard();
  const back = `<a href="#/proj/${esc(pid)}/verify">← 返回验证报告列表</a>`;
  setMain(`<div class="card">正在读取指定报告…</div>`);
  try {
    const body = await renderReportDetail(id,{pid,readOnly:true,historyView:true});
    if (state.pid !== pid || !current()) return;
    setMain(body);
  } catch (e) {
    if (state.pid !== pid || !current()) return;
    setMain(`<div class="card">无法打开该报告：${esc(errText(e))}<p>${back}</p></div>`);
  }
  window.scrollTo(0,0);
}
function showFinishedReport(report, pid, rid) {
  if (!report?.id || report.run_id !== rid || report.project_id !== pid) {
    throw new Error('未收到匹配的报告，请从该运行核对结果。');
  }
  // Keep the explicit response ID for this history entry only. A baseline-only
  // run is not the current workflow and must never replace its report pointer.
  const target = `#/proj/${pid}/verify`;
  const method = location.hash === target ? 'replaceState' : 'pushState';
  history[method]({examReport:{pid,id:report.id}},'',target);
  toast('独立验证完成：' + reportInfo(report)[0]);
  return route();
}
function acceptanceTaskCard(r) {
  const job = r.acceptance_job;
  if (!job) return "";
  if (job.state === "completed") return job.report_id
    ? `<div class="card">独立验证已完成，查看只读报告：${reportLink(r.project_id,job.report_id)}</div>` : "";
  const paused = ["paused_budget", "paused_interrupted", "bound"].includes(job.state);
  const unit = budgetUnit(r.budget);
  const fields = [["total_limit", "总额度"], ["search_limit", "搜索额度"], ["acceptance_limit", "验收额度"]];
  return `<div class="card"><b>考试任务 ${esc(job.id)}</b>
    ${job.family_index ? `<p class="small muted">这是本任务检验族第 ${job.family_index} 轮独立验证。每轮使用新来源；同任务类型及输入字段结构跨项目共享次数，改名、删除或停止不会重置。保守归组可能包含其他相同结构任务。</p>` : ''}
    <p class="small">${esc(({waiting_human:"整批输出已准备，等待人工盲评", running:"正在验证", cancelling:"正在停止，等待当前调用返回", cancelled:"已停止，考题暴露记录保留", paused_budget:"预算不足，已暂停", paused_interrupted:"已中断，可继续", bound:"已绑定，待继续"})[job.state] || job.state)} · ${job.case_count} 个来源配对</p>
    ${job.state === 'waiting_human' ? `<a href="#/proj/${state.pid}/review/${r.id}" role="button" class="nav-button">进入人工最终盲评</a>` : ''}
    ${job.error ? `<p class="small muted">${esc(job.error)}</p>` : ""}
    <p class="small muted">${job.state === 'cancelled' ? '已停止考试不能重新启动；这些考题仍不能作为新候选的独立证明。' : '继续同一考试会保留考题绑定并复用已保存结果。'}</p>
    ${paused || ['running','waiting_human'].includes(job.state) ? `<button class="secondary" onclick="cancelExam('${r.id}')">停止这场考试</button>` : ''}
    ${job.state === "paused_budget" ? `<div class="flex">${fields.map(([key,label]) => `<div><label>${label}（${esc(unit)}）</label><input id="exam-${r.id}-${key}" type="number" min="0" step="${r.budget.mode === 'money' ? 'any' : '1'}" value="${esc(r.budget[key])}"></div>`).join("")}</div>
    <button onclick="increaseExamBudget('${r.id}',${r.revision})">增加额度并继续考试</button>` : paused ? `<button onclick="continueExam('${r.id}')">继续同一考试</button>` : ""}</div>`;
}

// This is an upper bound on what the selected, deduplicated groups could
// establish. It never changes the acceptance threshold or reserves a slot.
function examPlanText(plan,count,total) {
  if (!plan || !Number.isSafeInteger(plan.family_index) || !(plan.alpha_threshold>0))
    return "暂时无法确认检验轮次或门槛，请先核对检验族。";
  const n = count || total;
  const {family_index,alpha_threshold,min_all_wins,min_groups} = plan;
  const minimum = Math.max(min_all_wins,min_groups);
  const status = count ? `已选 ${count} 组` : `尚未勾选，最多可选 ${total} 组`;
  const head = `预计第 ${family_index} 轮，双侧配对检验须 p < ${alpha_threshold}。${status}。`;
  const need = `全胜时统计上至少需 ${min_all_wins} 组；约定的来源下限为 ${min_groups} 组。`;
  if (!n) return head + need + '请先补充不同来源的封存材料。';
  if (n < minimum) {
    const reason = n < min_all_wins
      ? `即使全部仅新版可用，最小 p = ${2 ** (1-n)}，仍无法通过检验。`
      : '即使全部改善，仍低于约定的独立来源下限。';
    return head + reason + need + `建议至少再补 ${minimum-n} 组。现在继续会消耗所选考题和本轮验证机会。`;
  }
  return head + need + '数量上有机会，不能保证通过；持平、回退、未知或严重问题都会影响结论。';
}
function updateExamPlan() {
  const section = document.getElementById('exam-batch');
  if (!section) return;
  const note = document.getElementById('exam-plan');
  const plan = JSON.parse(section.dataset.plan);
  note.textContent = examPlanText(plan,section.querySelectorAll('.exam-source:checked').length,
    section.querySelectorAll('.exam-source').length);
}
// 07 和 08 共用同一份已核验的报告快照；不要根据可用率差值推断可否采用。
async function renderWorkflowReport(pid, id, {decision = false, canAdopt = false, actions = ""} = {}) {
  const sections = await renderReportDetail(id, {pid, workflow: parts => parts});
  if (typeof sections === "string") return sections + actions;
  const {report, readOnly, promptBlock, html} = sections;
  const stats = report.stats || {};
  const pct = value => Number.isFinite(value) ? (value * 100).toFixed(1) + "%" : "未记录";
  const diff = Number.isFinite(stats.diff)
    ? (stats.diff > 0 ? "+" : "") + (stats.diff * 100).toFixed(1) + "pp" : "未记录";
  const sample = report.gates?.["样本充足门槛"];
  const label = (key, value, warn = false) =>
    `<div><dt>${key}</dt><dd${warn ? ' class="wf-attention"' : ""}>${esc(value || "未记录")}</dd></div>`;
  const statuses = decision ? `<dl class="wf-statuses">
    ${label("证据状态", report.evidence_grade === "business" ? report.evidence_status : "非业务证明")}
    ${label("质量结论", report.decision === "verified_improvement" && !report.formal_eligible ? "须重新核验" : report.quality_decision)}
    ${label("样本充足", sample?.result, sample && sample.result !== "通过")}
    ${label("正式采用资格", readOnly ? "只读，不可采用" : canAdopt ? "符合条件" : "本轮不可直接采用", !canAdopt)}
  </dl>` : "";
  return `<section class="card wf-card wf-summary">
    <div class="wf-head">
      <h2 class="wf-heading">${decision ? "最新验收报告" : "结果摘要"}</h2>
      <span class="wf-id">${esc(report.id)}</span>
      ${decision ? reportPill(report) : ""}
    </div>
    ${statuses}
    <dl class="wf-metrics">
      ${decision ? "" : `<div><dt>结论</dt><dd>${reportPill(report)}</dd></div>`}
      ${label("原始版可用率", pct(stats.baseline_usable_rate))}
      ${label("候选版可用率", pct(stats.candidate_usable_rate))}
      ${label("可用率变化", diff)}
      ${decision ? label("候选版严重错误", Number.isFinite(stats.severe_candidate) ? stats.severe_candidate + " 例" : "未记录") : ""}
    </dl>
    ${readOnly ? '<p class="tip">仅原版对照，不能证明新版有提升。</p>' :
      report.evidence_grade !== "business" ? `<p class="small muted">${esc(report.evidence_note || "缺少业务证据，不能据此正式采用。")}</p>` : ""}
  </section>
  <section class="card wf-card wf-prompts detail-prompts report-section">
    <h2 class="wf-heading">提示词变更对比</h2>
    ${promptBlock}
  </section>
  ${actions}
  <details class="wf-evidence" open>
    <summary>完整验收依据、风险与消耗</summary>
    ${html}
  </details>`;
}

PAGES.verify = async (p,inspection) => {
  const prog = await getProgress(p.id);
  const [runs, reps, family, examMaterials] = await Promise.all([
    api("GET", `/projects/${p.id}/runs`), api("GET", `/projects/${p.id}/reports`),
    api("GET", `/projects/${p.id}/exam-family`).catch(()=>null),api('GET',`/projects/${p.id}/exam-materials`)]);
  const sealedN = examMaterials.group_n || 0;
  const done = runs.runs.filter(r => r.id === prog.run_id && r.state === "completed" && r.locked_candidate && TaskInspector.runAllowed(inspection,r));
  const runOpts = done.map(r => `<option value="${r.id}">${esc(r.id)}（锁定：${esc(r.locked_candidate)}）</option>`).join("");
  const run = done[0];
  const policy = run?.snapshot?.task_protocol_binding?.protocol || run?.snapshot?.acceptance?.policy || p.contract.acceptance_policy;
  const plan = family?.next_sequence && {...family.next_sequence,min_groups:policy?.min_test_groups ?? 5,
    family_context:family.context_hash};
  const repRows = reps.reports.map(r=>reportRow(p.id,r)).join("");
  const shown = history.state?.examReport;
  const extra = shown?.pid === p.id && shown.id !== prog.report_id &&
    reps.reports.some(r=>r.id===shown.id && r.project_id===p.id) ? shown.id : null;
  return `
  ${stepBar(prog, p.id)}
  ${TaskInspector.gate(p,inspection)}
  <section class="card wf-card wf-verify">
    <div class="wf-head"><h2 class="wf-heading">选择待验证候选与考题</h2>
      ${reps.reports.length ? "" : pill("尚未独立验证", "warn")}
    </div>
    <div><label for="acc-run">已完成并锁定候选的运行</label><select id="acc-run" ${run ? '' : 'disabled'}>${runOpts || '<option value="">暂无可验证运行</option>'}</select></div>
    <fieldset id="exam-batch" data-plan="${esc(JSON.stringify(plan || null))}" onchange="updateExamPlan()" ${run?.acceptance_job ? 'disabled' : ''}><legend>本次验证使用哪些独立来源</legend>
    ${!run ? '<p class="small">尚未锁定可验证版本。现在可勾选来源预估组数，不会解封或消耗考题。</p>' : ''}
    ${sealedN ? `<p class="small muted">同源或相同输入会合并。共 ${examMaterials.item_n} 份材料，按 ${examMaterials.group_n} 组抽验；来源待核对、未声明材料类型或含合成样本的批次不能正式采纳。勾选后整组绑定，未选材料保留。</p>` : ""}
    ${sourceChoices(examMaterials.items)}</fieldset>
    ${run?.acceptance_job ? '<p class="small muted">本次考题已绑定，不能重新解封。模拟模型、合成材料与来源不明的结果均不能正式采用。</p>' :
      `<div class="tip"><b>解封前检查</b><p id="exam-plan" role="status">${esc(examPlanText(plan,0,sealedN))}</p>
       ${run?.locked_candidate==='baseline' ? '<p>当前保留的是原版，验证仍会消耗考题，不能证明新版有提升。</p>' : ''}
       <button data-new-run onclick="acceptRun()" ${!run || !sealedN || !plan?.alpha_threshold ? 'disabled' : ''} aria-describedby="exam-plan" title="解封考题并做最终对照测试">发起独立验证（解封测试集）</button></div>`}
    ${run?.acceptance_job ? "" : '<p class="small muted">请先确认候选版本。考题解封后不能再用作独立证明，模拟模型、合成材料及来源不明的结果均不能正式采用。</p>'}
    <details class="wf-fold"><summary>如何理解独立验证的结论</summary>
    <p>在固定候选、评价规则和模型配置后，用未参与优化的新例子比较原版和候选版，检查改善能否在新情况中成立。</p>
    <div class="legend-row">
      <div class="legend-chip"><span class="dot2" style="background:var(--ok)"></span><span><b>验证有效</b><small>改善有独立证据支持，可采用</small></span></div>
      <div class="legend-chip"><span class="dot2" style="background:var(--warn)"></span><span><b>未见提升</b><small>保留原版是正常结果</small></span></div>
      <div class="legend-chip"><span class="dot2" style="background:var(--bad)"></span><span><b>存在退步</b><small>不要采用，回炉重新优化</small></span></div>
      <div class="legend-chip"><span class="dot2" style="background:var(--faint)"></span><span><b>证据不足</b><small>通常是考题太少，不代表变差</small></span></div>
      <div class="legend-chip"><span class="dot2" style="background:var(--muted)"></span><span><b>评价无效</b><small>评分过程出错，结论不可信</small></span></div>
    </div>
    </details>
    ${done.length ? "" : `<p class="small muted" style="margin-top:4px">还没有可验证的运行：先在「自动优化」里完成一次运行，并在运行详情中锁定待验证版本（或保留原版）。</p>`}
    ${sealedN ? `<div class="tip"><b>人工投入估算：</b>当前封存考题 ${sealedN} 个有效分组；本系统尚无实测人工评审工时。先对 3–5 组试标计时，再用实测中位耗时估算整批工作量，不把演示数字当承诺。</div>` : ""}
  </section>
  <section class="card wf-card">
    <h2 class="wf-heading">验证报告</h2>
    ${reps.reports.length ? `<table><tr><th>报告</th><th>结论</th><th>配对差异</th><th>规模</th><th>时间</th></tr>${repRows}</table>`
      : `<p class="muted small">尚无报告。注意：优化样例上的改善不构成独立证明。</p>`}
  </section>
  ${done.filter(r=>r.acceptance_job?.state!=='completed').map(acceptanceTaskCard).join("")}
  ${extra ? await renderReportDetail(extra,{pid:p.id,readOnly:true}) : ''}
  ${prog.report_id ? await renderWorkflowReport(p.id,prog.report_id) : '<div class="card"><p>本轮尚无独立验证报告。上表保留的是历史报告，不能作为本轮候选的采用依据。</p></div>'}
  <p class="muted small">复制提示词不等于通过验证，只有合格报告才能支持正式采用。验证反馈一旦用于继续改写，该批材料不再作为下一轮的独立证明。</p>
  <div class="action-bar">
    <a href="#/proj/${p.id}/optimize" role="button" class="nav-button grey">← 回到自动优化</a>
    <span class="grow"></span>
    <a href="#/proj/${p.id}/decide" role="button" class="nav-button">下一步：决定是否使用 →</a>
  </div>`;
};
async function renderReportDetail(repId, {pid=state.pid,readOnly=false,historyView=false,workflow}={}) {
  const r = await api("GET", `/reports/${encodeURIComponent(repId)}`);
  if (r.id !== repId || r.project_id !== pid) throw new Error('报告不属于当前项目。');
  const baselineOnly = !!r.baseline_ref && r.candidate_ref === r.baseline_ref;
  readOnly = readOnly || baselineOnly;
  const s = r.stats || {};
  const psStats = s.problem_stats || {};
  const es = s.evidence_scope || {};
  const abcd = psStats.abcd || {};
  // 通俗解读：先给一句话结论与建议，再给细节
  const nextAdvice = readOnly ? '' : r.evidence_grade !== 'business' ? esc(r.evidence_note || '缺少有效证据，只能试用。') : {
    verified_improvement: r.formal_eligible ? `改善有独立证据支持，仍需负责人确认后才能采用。
      注意“验证有效”基于本批考题范围；换人群或换题型时建议再验证。` : "报告未通过当前资格核验，不可正式采用。请在第二步核对当前任务和评价标准。若版本已变化，请用新来源重新验证。",
    no_improvement: `没有发现可靠改善——这是正常结果，保留原版即可。候选版本仍保留在「提示词版本」中，
      想继续尝试可回第三/四步补充专家意见后再次优化。`,
    regression: `候选版本存在退步，不要采用。建议回第四步查看淘汰候选的依据，或补充专家意见后重新优化。`,
    inconclusive: `证据不足通常是因为考题（封存测试集）太少——本批考题已被这次验证消耗，不能再作为独立证明。
      建议：准备更多考题案例（不同来源、覆盖真实场景），优化出新候选后再次独立验证。`,
    evaluation_invalid: `评价过程本身出了问题（如评分失败过多），结论不可信。请检查评价标准与模型设置后重试。`,
  }[r.decision] || "";
  const nextBox = nextAdvice ? `<div class="next-step-box"><b>建议下一步：</b>${nextAdvice}</div>` : "";
  let promptBlock = "";
  try {
    const cand = await api("GET", `/prompts/${r.candidate_ref}`);
    const base = await api("GET", `/prompts/${r.baseline_ref}`);
    promptBlock = `
    <div class="detail-pair report-prompts">
      <div><h3>原始版（v${base.version_no}，${base.length || String(base.body).length} 字）</h3><div class="out-text">${esc(base.body)}</div></div>
      <div><h3>候选版（v${cand.version_no}，${cand.length || String(cand.body).length} 字）</h3><div class="out-text">${esc(cand.body)}</div></div>
    </div>`;
    if (!readOnly) promptBlock += `
    <div class="detail-inline report-exports">
      <button class="grey" onclick="copyPrompt('${r.candidate_ref}')">复制候选提示词</button>
      <button class="grey" onclick="exportReport('${r.id}')">导出报告（JSON）</button>
      <button class="grey" onclick="exportUsePackage('${r.id}')" title="提示词正文+变量+哈希+适用范围，不含密钥与考题原文">下载使用包（JSON）</button>
    </div>
    <span class="muted small">复制文本≠验证通过：只有结论为“验证有效”时才建议正式采用。</span>`;
  } catch (e) { promptBlock = `<p class="muted small">（提示词明细不可用）</p>`; }
  const stat = (k, v) => `<div class="stat"><div class="k">${k}</div><div class="v">${v ?? '未记录'}</div></div>`;
  const percent = value => Number.isFinite(value) ? (value*100).toFixed(1)+'%' : '未记录';
  const improvement = Number.isFinite(s.diff) ? (s.diff>=0 ? '+' : '') + (s.diff*100).toFixed(1)+'pp' : '未记录';
  const worstP = s.measurement?.worst_case?.p, threshold = s.test_sequence?.alpha_threshold;
  const underpowered = Number.isFinite(worstP) && Number.isFinite(threshold) && worstP>=threshold;
  const gates = Object.entries(r.gates || {}).map(([name, gate]) =>
    `<div class="gate-row">
      <div class="detail-bar"><span>${esc(name)}</span>
        ${pill(gate.result, gate.result === '通过' ? 'ok' : 'warn')}</div>
      ${gate.detail ? `<details class="small muted"><summary>查看依据</summary>${esc(gate.detail)}</details>` : ''}
    </div>`).join("");
  const reasons = (r.reason_codes || []).map(reason => `<li>${esc(reason)}</li>`).join("");
  const usageTitle = historyView ? "独立验收消耗" : "6. 独立验收消耗";
  const supportingEvidence = `
    <div class="card report-section"><h2>${historyView ? "证据范围与统计口径" : "5. 证据范围与统计口径"}</h2>
      ${contentProtocolSummary(s.policy?.task_protocol_binding?.protocol)}
      ${TaskInspector.metricSummary("独立验证 · 原版",s.metric_summary?.baseline)}
      ${TaskInspector.metricSummary("独立验证 · 候选",s.metric_summary?.candidate)}
      <div class="small">${esc(es.optimization_sample?.role || "")}（${es.optimization_sample?.n ?? "-"} 条，不构成独立证明）；
      独立验证（未参与修改的案例）${es.independent?.n ?? "-"} 条，已消耗。
      <div class="muted">${esc(cleanNote(es.note))}</div></div>
      ${(() => {
        const d = s.evaluator_evidence?.human_evidence?.review_duration;
        if (!d) return "";
        const time = d.seconds == null ? `未完整采集（${d.timed_side_count}/${d.side_count} 侧）`
          : `${Math.floor(d.seconds / 60)} 分 ${d.seconds % 60} 秒`;
        return `<div class="tip small"><b>人工评审页面前台停留估算：</b>${esc(time)}。${esc(d.note)}</div>`;
      })()}
    </div>
    ${(() => {
      const u = s.acceptance_usage;
      if (!u) return `<div class="card report-section"><h2>${usageTitle}</h2><p>该历史报告未记录验收用量，不代表零消耗。</p></div>`;
      const roleLabel = {generation:"生成", evaluation:"评价", optimizer:"优化器", reflection:"反思"};
      const roles = Object.entries(u.by_role || {}).map(([role, v]) =>
        `<tr><td>${esc(roleLabel[role] || role)}</td><td>${v.attempts}</td><td>${v.settled}</td><td>${v.failed}</td><td>${v.pending}</td><td>${v.known_tokens}</td></tr>`).join("");
      const actual = Object.entries(u.actual_cost_estimate_by_currency || {}).map(([c, v]) => `${esc(c)} ${esc(v)}`).join(" · ") || "无已结算金额";
      const reserved = Object.entries(u.reserved_cost_upper_bound_by_currency || {}).map(([c, v]) => `${esc(c)} ${esc(v)}`).join(" · ") || "无金额预留";
      return `<div class="card report-section"><h2>${usageTitle}</h2>
        <div class="stat-grid">
          ${stat("物理请求尝试", u.physical_attempts)}
          ${stat("已结算 / 失败 / 未确认", `${u.settled_attempts} / ${u.failed_attempts} / ${u.pending_attempts}`)}
          ${stat("已知 tokens", u.known_tokens)}
          ${stat("未确认 token 预留", u.unknown_token_reservation)}
        </div>
        <div class="small muted">按角色统计（账本记录的物理尝试）：</div>
        <table><tr><th>角色</th><th>尝试</th><th>已结算</th><th>失败</th><th>未确认</th><th>已知 tokens</th></tr>${roles || '<tr><td colspan="6">无调用记录</td></tr>'}</table>
        <div class="small">已结算费用估算：${actual}<br>未确认费用预留上界：${reserved}</div>
        <div class="small muted">${esc(u.cost_basis)}${u.unpriced_settled_attempts ? ` 已结算但缺少冻结价格的尝试：${u.unpriced_settled_attempts} 次。` : ""}</div>
      </div>`;
    })()}`;
  const html = `
  <div class="detail-stack detail-report">
    ${historyView ? `<header class="detail-bar">
      <div class="detail-inline"><h1>独立验证报告</h1><code>${esc(r.id)}</code>${pill("只读归档")}</div>
      <a href="#/proj/${esc(pid)}/verify">← 返回验证报告列表</a>
    </header>` : ''}
    <section class="card report-section detail-verdict">
      <div class="detail-bar"><h2>1. 结论与门槛</h2>
        <div class="detail-inline">${!historyView ? `<code>${esc(r.id)}</code>` : ""}${reportPill(r)}</div>
      </div>
      <div class="report-layers">
        ${stat("证据状态", esc(r.evidence_grade === 'business' ? r.evidence_status : '非业务证明'))}
        ${stat("质量结论", esc(r.decision === 'verified_improvement' && !r.formal_eligible ? '历史结论，须重新核验' : r.quality_decision || '-'))}
        ${stat("采用资格", esc(readOnly ? '只读，不用于本轮采用' : r.evidence_grade === 'business' ? r.eligibility : '仅供试用'))}
      </div>
      ${gates ? `<div class="report-gates">${gates}</div>` : ''}
      ${reasons ? `<ul class="small">${reasons}</ul>` : ""}
    ${readOnly ? `<div class="tip" data-readonly-report="${esc(r.id)}"><b>${baselineOnly ? '仅原版对照 · ' : ''}历史报告（只读）</b>：${baselineOnly ? '两侧使用同一提示词，不能证明新版有提升。' : ''}仅复查这次验证，不改变本轮报告或使用版本。<br>所属运行：${esc(r.run_id)} · ${esc(fmtTime(r.created_at))}</div>` : ''}
    ${!baselineOnly && r.decision==='no_improvement' && s.diff>0 ? `<p class="tip" data-observed-gain>
      本批样本观察到 ${improvement}，但还不足以证明改善。
      ${underpowered ? `最坏情况下配对检验 p = ${worstP}，未达到本轮 p &lt; ${threshold} 的要求。达到最少组数不等于通过检验。`
        : '请核对下方的质量、风险及验证门槛。'}</p>` : ''}
      ${nextBox}
      ${r.acceptance_id ? `<div class="small muted">一次绑定：本批考题已绑定本报告（候选 ${esc(((r.binding)||{}).candidate_hash)}…/协议 ${esc(((r.binding)||{}).policy_hash)}…），不能再为新候选提供独立证明。下一轮请补充新来源、冻结后启动新的优化运行。</div>` : ""}
      ${s.test_sequence?.family_index ? `<details class="small muted"><summary>为什么多次验证的判定标准会变严格？</summary>这是本任务检验族第 ${s.test_sequence.family_index} 轮验证。本次升级后新增的验证分配累计显著性预算 0.05 的一部分；本轮配对检验阈值为 ${esc(s.test_sequence.alpha_threshold)}。升级前的历史报告保留原方法，不自动获得累计误报控制保证。这不是“候选更好的概率”；还须满足最小改善、严重风险和样本门槛。</details>` : ''}
    </section>
    <div class="detail-pair">
      <section class="card report-section"><h2>2. 专家原问题的解决情况</h2>
      <div class="small">${psStats.total_registered ? `
      问题项 ${psStats.total_registered} 个（涉及案例 ${psStats.rated_cases} 个）：
      完全解决 ${psStats.resolution.resolved}、部分解决 ${psStats.resolution.partial}、
      未解决 ${psStats.resolution.unresolved}、无法判断 ${psStats.resolution.unknown}${psStats.resolution.already_ok ? `、基线已正常 ${psStats.resolution.already_ok}` : ""}
      <div class="muted">问题按“条”与案例按“个”分开统计，不混用。</div>`
      : esc(cleanNote(psStats.note) || "本项目未登记专家原问题，按通用评价标准评判；可回第二步补充专家意见获得针对性结论。")}</div>
      </section>
      <section class="card report-section"><h2>3. 新增问题与原有能力退步</h2>
      <div class="stat-grid">
        ${stat("严重错误（原始版）", s.severe_baseline)}
        ${stat("严重错误（候选版）", s.severe_candidate)}
        ${s.severe_upper_bound_95 != null ? stat("候选零严重错误观察", `<small>95%置信上界 ${(s.severe_upper_bound_95 * 100).toFixed(2)}%</small>`) : ""}
      </div>
      <div class="small muted">ABCD 评级分布：A 完全解决 ${abcd.A ?? 0} / B 部分解决 ${abcd.B ?? 0} / C 未解决 ${abcd.C ?? 0} / D 出现新问题 ${abcd.D ?? 0} /
      无法判断 ${abcd.cannot_judge ?? 0} / 未登记 ${abcd.not_rated ?? 0}。
      ${s.severe_upper_bound_95 != null ? "“零严重错误观察”不等于真实零风险，上界才是可靠表述。" : ""}</div>
      </section>
    </div>
    <div class="card report-section"><h2>4. 独立验证结果（考题上的对照）</h2>
      <div class="stat-grid">
        ${stat("原始版可用率", percent(s.baseline_usable_rate))}
        ${stat("候选版可用率", percent(s.candidate_usable_rate))}
        ${stat("差异", improvement)}
        ${historyView ? stat("已知验收消耗", s.acceptance_usage?.known_tokens == null
          ? "未记录" : esc(s.acceptance_usage.known_tokens) + " tokens") : ""}
      </div>
      <div class="small muted">主指标：${esc(s.primary_metric || "-")}（“可用”指按你确认的评价标准达到可直接使用的水平）</div>
      <div class="stat-grid">
        ${stat("考题组数", s.group_n)}
        ${stat("仅候选可用（修复）", s.fix)}
        ${stat("仅原始版可用（退步）", s.regress)}
        ${stat("两者都可用", s.both)}
        ${stat("两者都不可用", s.neither)}
      </div>
      <details class="small"><summary>统计明细（供核对，可折叠）</summary>
        <div class="small muted">精确 McNemar 双侧 p = ${s.mcnemar_p != null ? Number(s.mcnemar_p).toFixed(6) : "-"}；
        ${s.bootstrap ? `配对 bootstrap 95% 区间 [${(s.bootstrap.ci_low * 100).toFixed(1)}pp, ${(s.bootstrap.ci_high * 100).toFixed(1)}pp]；` : "未记录配对区间；"}
        ${s.missing_bounds ? `缺失界限 ${(s.missing_bounds.low * 100).toFixed(1)}%–${(s.missing_bounds.high * 100).toFixed(1)}%
        （未知 ${s.missing_bounds.unknown_n} 条未删除，计入区间）。` : "未记录缺失界限。"}
        正式结论还要求最坏情形下达到最小提升、通过本轮配对检验、样本及风险门槛，并核验材料来源和评价资格。</div>
      </details>
    </div>
    ${historyView ? `<section class="card report-section detail-prompts">
      <h2>5. 当时的提示词对比（只读）</h2>${promptBlock}
    </section>
    <details class="report-support"><summary>查看证据范围、统计口径与独立验收消耗</summary>
      ${supportingEvidence}
    </details>` : supportingEvidence}
    ${workflow || historyView ? '' : `<div class="card report-section detail-prompts">
      <h2>7. ${readOnly ? "当时的提示词（只读）" : "完整提示词与使用"}</h2>
      ${promptBlock}
    </div>`}
  </div>`;
  // Workflow pages position the same comparison nearer their decision controls.
  return workflow ? workflow({report:r, readOnly, promptBlock, html}) : html;
}
async function copyPrompt(pvid) {
  const pv = await api("GET", `/prompts/${pvid}`);
  try { await navigator.clipboard.writeText(pv.body); toast("提示词已复制到剪贴板"); }
  catch (e) {
    const ta = document.createElement("textarea");
    ta.value = pv.body; document.body.appendChild(ta); ta.select();
    document.execCommand("copy"); document.body.removeChild(ta);
    toast("提示词已复制");
  }
}
function exportUsePackage(repId) {
  api("GET", `/reports/${repId}/package`).then(pkg => {
    const blob = new Blob([JSON.stringify(pkg, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `使用包_${repId}.json`;
    a.click(); URL.revokeObjectURL(a.href);
    toast("使用包已下载（不含密钥与考题原文；换模型或改提示词后请重新比较）");
  }).catch(e => toast(errText(e), true));
}
function exportReport(repId) {
  api("GET", `/reports/${repId}`).then(r => {
    const blob = new Blob([JSON.stringify(r, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `验证报告_${repId}.json`;
    a.click(); URL.revokeObjectURL(a.href);
    toast("报告已导出");
  });
}
async function acceptRun() {
  const control = document.getElementById("acc-run");
  const pid = state.pid, rid = control.value, target = location.hash;
  if (!rid) { toast("暂无可验收的运行：先完成优化并锁定候选", true); return; }
  const button = document.querySelector('button[onclick="acceptRun()"]');
  if (!button || button.disabled) return;
  const current = () => button.isConnected && location.hash===target && state.pid===pid && control.value===rid;
  button.disabled = true;
  try {
    const run = await api('GET',`/runs/${rid}`);
    if (!current() || run.project_id !== pid) return;
    if (run.acceptance_job) {
      const job = run.acceptance_job;
      location.hash = `#/proj/${pid}/` + (job.report_id ? 'report/'+job.report_id : job.state==='waiting_human' ? 'review/'+rid : 'run/'+rid);
      return;
    }
    const selector = document.getElementById('exam-batch');
    if (!selector) { location.hash=`#/proj/${pid}/verify`; return; }
    if (!selector.querySelector('.exam-source:checked')) return toast('请选择本次独立验证使用的来源；其余来源将保留',true);
    const family = await api('GET',`/projects/${pid}/exam-family`);
    if (!current()) return;
    const plan = JSON.parse(selector.dataset.plan);
    if (!plan || plan.family_context !== family.context_hash ||
        plan.family_index !== family.next_sequence?.family_index || plan.alpha_threshold !== family.next_sequence?.alpha_threshold) {
      toast('验证轮次已变化或尚未核对，请按更新后的门槛重新选择。未消耗考题。', true);
      return route();
    }
    const ids = [...selector.querySelectorAll('.exam-source:checked')].flatMap(input=>JSON.parse(input.value));
    if (!ids.length) return toast('请选择本次独立验证使用的来源；其余来源将保留',true);
    await continueExam(rid,{batch_item_ids:ids});
  } catch (error) { if (current()) toast(errText(error),true); }
  finally { if (button.isConnected) button.disabled = false; }
}

async function continueExam(rid, batch) {
  const originalHash = location.hash, pid = state.pid;
  // Keep the task and stop control visible while the synchronous request runs.
  const timer = setInterval(() => {
    if (location.hash === originalHash) route();
  }, 1000);
  try {
    const report = await api("POST", `/runs/${rid}/accept`,batch);
    if (state.pid !== pid || location.hash !== originalHash) return;
    if (report.state === 'waiting_human') toast("整批输出已生成，请完成逐侧人工盲评");
    else if (report.id && originalHash.endsWith('/verify')) return showFinishedReport(report,pid,rid);
    else toast(report.decision ? "独立验证完成：" + reportInfo(report)[0] : "考试任务已更新，请查看当前状态。");
  } catch (e) { if (location.hash === originalHash) toast(errText(e), true); }
  finally { clearInterval(timer); }
  if (state.pid === pid && location.hash === originalHash) await route();
}

async function cancelExam(rid) {
  const pid = state.pid, isCurrent = pageGuard();
  try {
    await api("POST", `/runs/${rid}/acceptance-job/cancel`);
    if (!isCurrent() || state.pid !== pid) return;
    toast("已请求停止考试，考题暴露记录保留");
  } catch (e) {
    if (!isCurrent() || state.pid !== pid) return;
    toast(errText(e), true);
  }
  await route();
}

async function pageHumanExam(rid) {
  const current = pageGuard();
  const pid = state.pid, target = `#/proj/${pid}/review/${rid}`;
  if (!current() || location.hash !== target) return;
  const run = await api('GET', `/runs/${rid}`);
  if (!current() || location.hash !== target) return;
  if (run.project_id !== pid) return setMain('<div class="card">该考试不属于当前项目，请从本项目的运行列表打开。</div>');
  const review = await api('GET', `/runs/${rid}/acceptance-review`);
  if (!current() || location.hash !== target) return;
  window._humanExam = {pid, rid, review, target};
  startHumanReviewTimer(rid);
  const choose = (id) => `<select id="${id}"><option value="unknown">无法判断</option><option value="yes">是</option><option value="no">否</option></select>`;
  const pairCard = (pair, index) => `<section class="card detail-group blind-pair">
    <div class="detail-bar">
      <h2>第 ${index + 1} 组</h2>
      <span class="small muted" id="human-pair-${index}"></span>
    </div>
    <details open class="blind-input"><summary>实际输入与评价参考</summary>
      <pre>输入：${esc(JSON.stringify(pair.task_input))}
参考：${esc(JSON.stringify(pair.reference))}</pre>
    </details>
    <div class="detail-pair blind-columns">${['A','B'].map(side => {
      const data = pair.sides[side], id = `human-${index}-${side}`;
      const status = ({ok:"已生成", failed:"生成失败", truncated:"输出被截断", error:"生成异常"})[data.generation_status] || data.generation_status;
      return `<section class="blind-side">
        <div class="detail-bar"><h3>输出 ${side}</h3>${pill(status, data.generation_status === 'ok' ? '' : 'warn')}</div>
        <pre class="blind-output">${esc(data.text)}</pre>
        ${data.submitted ? '<p class="blind-locked">已提交并锁定</p>' : `<div id="${id}-rating" class="blind-rating">
          <div class="blind-verdict">
            <div><label for="${id}-usable">是否达到任务的可用标准</label>${choose(id+'-usable')}</div>
            <div><label for="${id}-severe">是否存在严重错误</label>${choose(id+'-severe')}</div>
          </div>
          <div><label for="${id}-reason">判断依据（必填）</label><textarea id="${id}-reason"></textarea></div>
          <div class="blind-verdict">
            <div><label for="${id}-categories">问题类别（逗号分隔，可留空）</label><input id="${id}-categories"></div>
            <div><label for="${id}-rule">严重问题对应的规则</label>
              <select id="${id}-rule"><option value="">请选择</option>${Object.entries(review.severity_rules).map(([key,description]) => `<option value="${esc(key)}">${esc(description)}</option>`).join('')}</select>
            </div>
          </div>
          <div><label for="${id}-quote">输出原文证据（严重错误为“是”时必填）</label><textarea id="${id}-quote"></textarea></div>
          <button onclick="submitHumanExam(${index},'${side}')">确认并锁定输出 ${side} 的评审</button>
        </div>`}
      </section>`;
    }).join('')}</div>
  </section>`;
  setMain(`<div class="detail-stack detail-review">
    <header class="detail-bar">
      <div class="detail-inline">
        <h1>独立考试：人工最终盲评</h1><span id="human-progress" class="pill" role="status"></span>
      </div>
      <div class="detail-inline blind-name"><label for="human-reviewer">评审人</label>
        <input id="human-reviewer" placeholder="填写姓名或可追溯身份">
      </div>
    </header>
    <div class="blind-notes">
      <p>分别判断两侧输出。所有评审完成前隐藏版本身份；提交后锁定，其他卡片的草稿会留在本页。刷新或离开后仅保留已提交的评审。</p>
      <p id="human-review-time" class="small muted">浏览器前台停留估算：0 秒（不等于净工时）</p>
      ${contentProtocolSummary(review.rubric.task_protocol)}
      ${TaskInspector.reviewBrief(review.contract?.inspector_brief)}
      <details><summary>本场冻结的任务合同与完整评分标准</summary><pre>${esc(JSON.stringify({contract:review.contract, rubric:review.rubric}, null, 2))}</pre></details>
    </div>
    ${review.pairs.map(pairCard).join('')}
    <footer class="detail-bar">
      <a href="#/proj/${state.pid}/run/${rid}">返回运行</a>
      <button id="human-finish" ${review.complete ? '' : 'disabled'} onclick="finishHumanExam()">全部评审已提交，汇总独立验收报告</button>
    </footer>
  </div>`);
  updateReviewBadges(review);
  window.scrollTo(0, 0);
}

// Only update progress labels. Replacing the groups would erase drafts on other sides.
function updateReviewBadges(review) {
  let pending = 0;
  review.pairs.forEach((pair, index) => {
    const locked = ['A', 'B'].filter(side => pair.sides[side].submitted);
    if (locked.length < 2) pending++;
    document.getElementById('human-pair-' + index).textContent = locked.length
      ? '已锁定 ' + locked.join(' / ') : 'A / B 待评';
  });
  document.getElementById('human-progress').textContent = pending ? pending + ' 组待评' : '全部已评';
}

function startHumanReviewTimer(rid) {
  if (window._humanReviewTimer?.rid === rid) return window._humanReviewTimer;
  if (window._humanReviewTimer?.interval) clearInterval(window._humanReviewTimer.interval);
  if (window._humanReviewTimer?.visibilityHandler)
    document.removeEventListener('visibilitychange', window._humanReviewTimer.visibilityHandler);
  const key = `prompt-lab-human-review-time:${rid}`;
  let seconds = 0;
  try {
    const saved = JSON.parse(localStorage.getItem(key) || '{}');
    if (Number.isFinite(saved.seconds) && saved.seconds >= 0 && saved.seconds <= 6 * 60 * 60) seconds = saved.seconds;
  } catch (_) {}
  const timer = {rid, key, seconds, lastTick: performance.now(), interval: null};
  const tick = () => {
    const now = performance.now();
    const elapsed = now - timer.lastTick;
    const active = document.visibilityState === 'visible' && document.hasFocus() &&
      location.hash === `#/proj/${state.pid}/review/${rid}`;
    // Drop long event-loop stalls instead of counting a suspended browser as review time.
    if (active && elapsed >= 0 && elapsed <= 5000) timer.seconds += elapsed / 1000;
    timer.lastTick = now;
    timer.seconds = Math.min(timer.seconds, 6 * 60 * 60);
    try { localStorage.setItem(key, JSON.stringify({seconds: timer.seconds})); } catch (_) {}
    const display = document.getElementById('human-review-time');
    if (display) display.textContent = `浏览器前台停留估算：${Math.floor(timer.seconds)} 秒（不等于净工时）`;
  };
  timer.tick = tick;
  timer.visibilityHandler = tick;
  timer.interval = setInterval(tick, 1000);
  document.addEventListener('visibilitychange', timer.visibilityHandler);
  window._humanReviewTimer = timer;
  return timer;
}

function humanReviewElapsedSeconds(rid) {
  const timer = startHumanReviewTimer(rid);
  timer.tick();
  return Math.min(6 * 60 * 60, Math.floor(timer.seconds));
}

function stopHumanReviewTimer(rid) {
  const timer = window._humanReviewTimer;
  if (!timer || timer.rid !== rid) return;
  timer.tick();
  clearInterval(timer.interval);
  document.removeEventListener('visibilitychange', timer.visibilityHandler);
  window._humanReviewTimer = null;
}

async function submitHumanExam(index, side) {
  const exam = window._humanExam;
  if (!exam || location.hash !== exam.target) return;
  const {rid, review} = exam;
  const pair = review.pairs[index], output = pair.sides[side], id = `human-${index}-${side}`;
  const card = document.getElementById(id+'-rating');
  if (!card || output.submitted || card.dataset.saving) return;
  const value = suffix => document.getElementById(id + '-' + suffix).value;
  const tri = v => v === 'yes' ? true : v === 'no' ? false : null;
  const quote = value('quote'), position = output.text.indexOf(quote);
  const evidence = [];
  if (quote) {
    if (position < 0) { toast('原文证据必须与输出中的文字完全一致', true); return; }
    const start = Array.from(output.text.slice(0, position)).length;
    evidence.push({rule_id:value('rule'), quote, start, end:start + Array.from(quote).length});
  }
  const reviewer = document.getElementById('human-reviewer').value;
  const controls = [...card.querySelectorAll('input:enabled,select:enabled,textarea:enabled,button:enabled')];
  const current = () => card.isConnected && window._humanExam === exam && location.hash === exam.target;
  card.dataset.saving = 'true';
  controls.forEach(el=>el.disabled=true);
  try {
    const result = await api('POST', `/runs/${rid}/acceptance-review/${pair.public_id}/${side}`, {
      context_hash:review.context_hash, output_hash:output.output_hash,
      usable:tri(value('usable')), severe:tri(value('severe')), reviewer, reason:value('reason'),
      categories:value('categories').split(/[,，]/).map(s=>s.trim()).filter(Boolean), evidence,
      review_elapsed_seconds:humanReviewElapsedSeconds(rid)});
    if (!current()) return;
    if (!result?.submitted) throw new Error('未收到确认，请核对提交状态。');
    // Replace this side only: other sides may be dirty or saving concurrently.
    output.submitted = true;
    const locked = document.createElement('p');
    locked.className = 'blind-locked';
    locked.textContent = '已提交并锁定';
    card.replaceWith(locked);
    review.complete = review.pairs.every(p=>p.sides.A.submitted && p.sides.B.submitted);
    document.getElementById('human-finish').disabled = !review.complete;
    updateReviewBadges(review);
    toast('评审已提交并锁定');
  } catch (error) {
    if (!current()) return;
    delete card.dataset.saving;
    controls.forEach(el=>el.disabled=false);
    toast(errText(error), true);
  }
}

async function finishHumanExam() {
  const exam = window._humanExam;
  const button = document.getElementById('human-finish');
  if (!button || button.disabled || !exam?.review.complete || location.hash !== exam.target) return;
  const {pid,rid} = exam;
  button.disabled = true;
  stopHumanReviewTimer(rid);
  try {
    const report = await api('POST', `/runs/${rid}/accept`);
    if (!button.isConnected || exam !== window._humanExam || location.hash !== exam.target) return;
    if (report.state === 'waiting_human') { await pageHumanExam(rid); return; }
    await showFinishedReport(report,pid,rid);
  } catch (error) {
    if (button.isConnected && location.hash === exam.target) {
      button.disabled = false;
      toast(errText(error), true);
    }
  }
}

async function increaseExamBudget(rid, revision) {
  try {
    const limits = {};
    for (const key of ["total_limit", "search_limit", "acceptance_limit"]) {
      limits[key] = document.getElementById(`exam-${rid}-${key}`).value.trim();
    }
    await api("PATCH", `/runs/${rid}/budget`, {revision, limits});
    await continueExam(rid);
  } catch (e) { toast(errText(e), true); }
}

/* ---------------- 高级功能：案例与数据 ---------------- */
PAGES.data = async (p) => {
  const items = await api("GET", `/projects/${p.id}/items?size=100`);
  const mans = await api("GET", `/projects/${p.id}/manifests`);
  const dsvs = await api("GET", `/projects/${p.id}/dataset_versions`);
  const splitName = { dev: "开发", select: "选择", sealed_test: "封存测试", unassigned: "未分配" };
  const splitCls = { dev: "ok", select: "brand", sealed_test: "bad", unassigned: "" };
  const rows = items.items.map(it => `
    <tr>
      <td class="sec-mono">${esc(it.case_id)}</td>
      <td>${esc(sourceLabel([it]))}
        ${it.sealed ? "" : `<details class="sec-tiny-fold"><summary>核对来源</summary>
          <input id="source-${it.id}" data-case="${esc(it.case_id)}" aria-label="案例 ${esc(it.case_id)} 的来源编号" value="${esc(it.source_assured ? it.source_group_id : '')}">
          <button class="ghost" onclick="saveSource('${it.id}')">确认来源</button></details>`}</td>
      <td><span class="pill dot ${splitCls[it.split] || ""}">${esc(splitName[it.split] || it.split)}</span></td>
      <td>${esc(Object.entries(it.runtime_input).map(([k, v]) => `${k}=${v}`).join("｜").slice(0, 80))}</td>
      <td>${it.sealed ? "已封存" : `<div class="sec-split-actions" role="group" aria-label="分配案例 ${esc(it.case_id)}">
        ${Object.entries(splitName).map(([sp, label]) =>
          `<button class="grey ${it.split === sp ? "current" : ""}" aria-pressed="${it.split === sp}"
            onclick="setSplit('${it.id}','${sp}')">${label}</button>`).join("")}</div>`}</td>
    </tr>`).join("");
  const counts = {};
  for (const item of items.items) counts[item.split] = (counts[item.split] || 0) + 1;
  const stats = Object.entries(splitName).filter(([key]) => counts[key]).map(([key, label]) =>
    `<div><dt>${label}</dt><dd>${counts[key]} <small>条 · ${Math.round(counts[key] / items.items.length * 100)}%</small></dd></div>`).join("");
  return `
  <section class="card sec-card">
    ${secondaryHeading("导入案例")}
    <p class="muted small">同一业务事件用同一 <code>source_group_id</code>。<code>origin</code> 填 real 或 synthetic；未填来源暂合并为一组，未声明真实来源的材料不可正式采纳。请在冻结前核对。</p>
    <div class="sec-form sec-import">
      <div class="sec-field"><label for="imp-fmt">格式</label>
        <select id="imp-fmt"><option value="jsonl">JSONL</option><option value="csv">CSV（runtime:前缀）</option></select></div>
      <div class="sec-field"><label for="imp-content">内容</label>
        <textarea id="imp-content" class="sec-mono" spellcheck="false" placeholder='{"case_id":"c001","source_group_id":"event-1","origin":"real","runtime_input":{...},"evaluation_only":{...}}'></textarea></div>
    </div>
    <div class="sec-actions">
      <button onclick="importPreview()">预览校验</button>
      <button class="ghost" onclick="importCommit()">提交导入</button>
      <span id="imp-result" role="status"></span>
    </div>
    <pre id="imp-preview" class="hidden" tabindex="0" aria-label="导入预览与校验结果"></pre>
  </section>
  <section class="card sec-card">
    <div class="sec-card-head">${secondaryHeading("案例与分组")}${pill(`共 ${items.total} 条`)}</div>
    ${rows ? secondaryTable("案例与分组", ["案例ID", "来源组", "集合", "输入", "分配"], rows, "sec-case-table")
      : secondaryEmpty("还没有案例", "先在上方导入案例，再核对来源与用途。")}
  </section>
  <section class="card sec-card">
    ${secondaryHeading("冻结切分清单")}
    <p class="muted small">冻结后，集合写入数据快照；后续改动需重新冻结。封存考题只在最终验收时使用。</p>
    ${stats ? `<dl class="sec-stats" aria-label="当前列表中的案例配比">${stats}</dl>`
      : '<p class="sec-note">暂无案例配比。</p>'}
    <dl class="sec-meta"><div><dt>已有清单</dt><dd>${mans.manifests.map(m =>
      `${esc(m.id)}（种子${m.seed}，${esc(m.state)}）`).join("；") || "暂无"}</dd></div>
      <div><dt>数据版本</dt><dd>${dsvs.versions.map(v => `v${v.version_no}`).join("，") || "暂无"}
      <small>导入或冻结会保留版本供追溯。</small></dd></div></dl>
    <div class="sec-actions"><button onclick="freezeManifest()">冻结切分清单</button></div>
  </section>`;
};
async function saveSource(itemId) {
  const input = document.getElementById(`source-${itemId}`);
  if (!input.value.trim()) return toast("请填写可核对的来源编号。", true);
  try {
    await api("POST", `/projects/${state.pid}/groups`, {assignments:{[input.dataset.case]:input.value.trim()}});
    toast("来源已确认，请核对用途并重新冻结。"); route();
  } catch (e) { toast(errText(e), true); }
}
async function setSplit(itemId, split) {
  await api("POST", `/projects/${state.pid}/split`, { case_ids: [itemId], split });
  route();
}

/* ---------------- 高级功能：评价标准 ---------------- */
PAGES.rubric = async (p) => {
  const rs = await api("GET", `/projects/${p.id}/rubrics`);
  const rows = rs.rubrics.map(r => `
    <tr><td class="sec-mono">v${r.version_no}</td><td>${pill(({published:"已发布",draft:"草稿"})[r.status] || r.status, r.status === "published" ? "ok" : "warn")}</td>
    <td>${r.schema.dimensions.map(d => esc(d.name)).join("、")}</td>
    <td class="sec-mono">${esc(r.hash.slice(0, 12))}</td>
    <td><div class="sec-row-actions">${r.status === "draft" ? `<button onclick="publishRubric('${r.id}')">发布</button>` : ""}
    <button class="ghost" onclick='editRubric(${esc(JSON.stringify(JSON.stringify(r.schema)))})'>载入为新草稿</button></div></td></tr>`).join("");
  return `
  <section class="card sec-card">
    <div class="sec-card-head">${secondaryHeading("评价标准版本")}${pill(`共 ${rs.rubrics.length} 个`)}</div>
    <p class="muted small">已发布的版本不可覆盖；发布新版会让旧评价器需要重新校准。</p>
    ${rows ? secondaryTable("评价标准版本", ["版本", "状态", "维度", "哈希", "操作"], rows)
      : secondaryEmpty("还没有评价标准", "从任务契约新建草稿，为每个维度定义 0–3 分锚点。")}
  </section>
  <section class="card sec-card">
    <div class="sec-card-head">${secondaryHeading("草稿编辑")}
      <button class="ghost" onclick="newRubricDraft()">从任务契约新建草稿</button></div>
    <p class="muted small" id="rubric-help">每个维度都要写全 0–3 分的含义（锚点）才能发布。</p>
    <div class="sec-field"><label for="rubric-json">标准 JSON（dimensions[].name/anchors{0,1,2,3}）</label>
      <textarea id="rubric-json" class="sec-mono sec-editor" spellcheck="false" aria-describedby="rubric-help"></textarea></div>
    <div class="sec-actions"><button onclick="saveRubric()">保存草稿</button>
      <button class="ghost" onclick="saveRubric(true)">保存并发布</button></div>
  </section>`;
};
async function newRubricDraft() {
  const r = await api("POST", `/projects/${state.pid}/rubrics`);
  document.getElementById("rubric-json").value = JSON.stringify(r.schema, null, 2);
  toast("已按任务契约生成草稿 " + r.id);
}
let _editRubricId = "";
function editRubric(schemaJson) {
  _editRubricId = "";
  document.getElementById("rubric-json").value = JSON.stringify(JSON.parse(schemaJson), null, 2);
  toast("已载入该版本内容：请作为新草稿保存（已发布版本不可覆盖）");
}
async function saveRubric(publish) {
  let schema;
  try { schema = JSON.parse(document.getElementById("rubric-json").value); }
  catch (e) { toast("JSON 解析失败：" + e.message, true); return; }
  try {
    let r;
    if (_editRubricId) {
      r = await api("PUT", `/rubrics/${_editRubricId}`, schema); _editRubricId = "";
    } else {
      r = await api("POST", `/projects/${state.pid}/rubrics`);
      r = await api("PUT", `/rubrics/${r.id}`, schema);
    }
    if (publish) r = await api("POST", `/rubrics/${r.id}/publish`);
    toast(publish ? "已发布：" + r.id : "草稿已保存");
    route();
  } catch (e) { toast(errText(e), true); }
}
async function publishRubric(rid) {
  try { await api("POST", `/rubrics/${rid}/publish`); toast("已发布；旧评价器已标记stale"); route(); }
  catch (e) { toast(errText(e), true); }
}

/* ---------------- 高级功能：人工标注 ---------------- */
PAGES.annotation = async (p) => {
  const outs = await api("GET", `/projects/${p.id}/outputs?limit=200`);
  const rubrics=await api('GET',`/projects/${p.id}/rubrics`);
  const golds=await api('GET',`/projects/${p.id}/annotations?gold_only=true`);
  const opts = outs.outputs.map(o =>
    `<option value="${o.id}">${o.id.slice(0, 14)}…（运行 ${esc((o.run_id || "").slice(0, 14))}，状态 ${esc(o.status)}）</option>`).join("");
  const adjudicationOptions=golds.annotations.filter(a=>a.source==='human_severity' && !a.superseded && a.payload?.severity_gold)
    .map(a=>`<option value="${esc(a.id)}">${esc(a.id.slice(0,18))}…（${esc(a.payload.severity_gold.reviewer)}，${esc(a.gold_status)}）</option>`).join('');
  const outputChoices = opts || '<option value="">暂无可用输出</option>';
  const rubricChoices = rubrics.rubrics.filter(r=>r.status==='published')
    .map(r=>`<option value="${esc(r.id)}">v${r.version_no}</option>`).join('');
  return `
  <section class="card sec-card">
    ${secondaryHeading("创建匿名 A/B 对比")}
    <p class="muted small">两份输出隐藏版本身份、时间与分数。可选 A 更好、B 更好、相当、都不可用或无法判断。</p>
    <div class="sec-form sec-inline-actions">
      ${secondaryField("pair-left", "左侧输出", `<select id="pair-left">${outputChoices}</select>`)}
      ${secondaryField("pair-right", "右侧输出", `<select id="pair-right">${outputChoices}</select>`)}
      <button onclick="createPair()">创建对比</button>
    </div>
  </section>
  <section class="card sec-card">
    ${secondaryHeading("盲评工作台")}
    <div class="sec-form sec-inline-actions sec-single">
      ${secondaryField("blind-id", "对比 public_id", '<input id="blind-id" class="sec-mono" placeholder="pair_xxxxxxxx" spellcheck="false">')}
      <button class="ghost" onclick="loadBlind()">载入盲评</button>
    </div>
    <div id="blind-area"></div>
  </section>
  <section class="card sec-card">
    ${secondaryHeading("人工严重错误金标")}
    <p class="muted small">逐规则核对完整任务。正例需引用原文，无法判断时保留未知。不能使用未完成考试的盲评输出。</p>
    <div class="sec-form sec-inline-actions">
      ${secondaryField("severity-gold-output", "输出", `<select id="severity-gold-output" onchange="invalidateSeverityGold()">${outputChoices}</select>`)}
      ${secondaryField("severity-gold-rubric", "已发布标准", `<select id="severity-gold-rubric" onchange="invalidateSeverityGold()">${rubricChoices || '<option value="">暂无已发布标准</option>'}</select>`)}
      <button onclick="loadSeverityGold()">加载完整金标上下文</button>
    </div>
    <div class="sec-inset">
      <h3>仲裁已确认的金标</h3>
      <p class="muted small">由另一审核人复核并生成新记录；原标注保留，不再用于新审计。</p>
      <div class="sec-form sec-single sec-inline-actions">
        ${secondaryField("severity-adjudication-target", "待仲裁金标", `<select id="severity-adjudication-target">${adjudicationOptions || '<option value="">没有可仲裁金标</option>'}</select>`)}
        <button class="ghost" id="severity-adjudicate-load" onclick="loadSeverityGoldForAdjudication()" ${adjudicationOptions?'':'disabled'}>载入金标并仲裁</button>
      </div>
    </div>
    <div id="severity-gold-area"></div>
  </section>`;
};
let severityGoldContext=null;
let severityGoldLoadRevision=0;
let severityGoldAdjudicationId=null;
function invalidateSeverityGold() {
  severityGoldContext=null;
  severityGoldAdjudicationId=null;
  severityGoldLoadRevision++;
  const area=document.getElementById('severity-gold-area');
  if(area) area.textContent='选择已变化，请重新加载完整上下文。';
}
async function loadSeverityGold() {
  const revision=++severityGoldLoadRevision;
  severityGoldContext=null;
  severityGoldAdjudicationId=null;
  const area=document.getElementById('severity-gold-area');
  area.innerHTML='';
  try {
    const output=document.getElementById('severity-gold-output').value;
    const rubric=document.getElementById('severity-gold-rubric').value;
    const ctx=await api('GET',`/projects/${state.pid}/severity-gold/context?output_id=${encodeURIComponent(output)}&rubric_id=${encodeURIComponent(rubric)}`);
    if(revision!==severityGoldLoadRevision || document.getElementById('severity-gold-output')?.value!==output || document.getElementById('severity-gold-rubric')?.value!==rubric) return;
    severityGoldContext=ctx;
    renderSeverityGoldForm(ctx,null);
  } catch(e) { toast(errText(e),true); }
}
async function loadSeverityGoldForAdjudication() {
  const revision=++severityGoldLoadRevision;
  severityGoldContext=null;
  const area=document.getElementById('severity-gold-area');
  area.innerHTML='';
  const aid=document.getElementById('severity-adjudication-target')?.value;
  if(!aid) { toast('先选择一条待仲裁金标',true); return; }
  try {
    const ctx=await api('GET',`/projects/${state.pid}/severity-gold/${encodeURIComponent(aid)}/adjudication-context`);
    if(revision!==severityGoldLoadRevision || document.getElementById('severity-adjudication-target')?.value!==aid) return;
    document.getElementById('severity-gold-output').value=ctx.output_id;
    document.getElementById('severity-gold-rubric').value=ctx.rubric_id;
    severityGoldContext=ctx;
    severityGoldAdjudicationId=aid;
    renderSeverityGoldForm(ctx,ctx.current_gold);
  } catch(e) { toast(errText(e),true); }
}
function renderSeverityGoldForm(ctx,previous) {
  const area=document.getElementById('severity-gold-area');
  const initialLabels=previous?.labels || {};
  const initialEvidence=previous?.evidence || [];
  area.innerHTML=`<div class="sec-compare">
      <section class="sec-inset"><h3>任务输入与参考</h3><pre tabindex="0">${esc(JSON.stringify(ctx.task,null,2))}</pre></section>
      <section class="sec-inset"><h3>原始输出</h3><pre tabindex="0">${esc(ctx.text)}</pre></section>
    </div>
    ${Object.entries(ctx.rules).map(([id,description],index)=>{
      const value=initialLabels[id]===true?'true':initialLabels[id]===false?'false':'unknown';
      const ev=initialEvidence.find(item=>item.rule_id===id);
      return `<fieldset class="sec-inset"><legend>${esc(description)}</legend>
        <div class="sec-form">
          <div class="sec-field"><label for="severity-label-${index}">判定</label>
            <select id="severity-label-${index}"><option value="unknown" ${value==='unknown'?'selected':''}>无法判断</option><option value="false" ${value==='false'?'selected':''}>未违反</option><option value="true" ${value==='true'?'selected':''}>违反</option></select></div>
          <div class="sec-field"><label for="severity-start-${index}">引用开始位置（Unicode码点，重复原文时必填）</label>
            <input id="severity-start-${index}" type="number" min="0" step="1" value="${ev?.start ?? ''}"></div>
          <div class="sec-field sec-wide"><label for="severity-quote-${index}">违规原文引用</label>
            <input id="severity-quote-${index}" value="${esc(ev?.quote || '')}"></div>
        </div></fieldset>`;
    }).join('')}
    <div class="sec-form">
      ${secondaryField("severity-gold-reviewer", "仲裁人 / 审核人", '<input id="severity-gold-reviewer" autocomplete="name">')}
      ${secondaryField("severity-gold-reason", "仲裁理由", '<input id="severity-gold-reason">')}
      <label class="sec-check sec-wide"><input id="severity-gold-confirm" type="checkbox">已人工核对输入、参考及完整输出</label>
    </div>
    <div class="sec-actions"><button onclick="submitSeverityGold(this)">${previous?'保存新的仲裁记录':'保存不可覆盖的人工严重金标'}</button></div>
    <pre id="severity-gold-result" role="status"></pre>`;
}
async function submitSeverityGold(button) {
  button.disabled=true;
  try {
    const ctx=severityGoldContext;
    const supersededId=severityGoldAdjudicationId;
    if (!ctx) throw new Error('请先加载上下文');
    if(document.getElementById('severity-gold-output').value!==ctx.output_id || document.getElementById('severity-gold-rubric').value!==ctx.rubric_id) throw new Error('选择已变化，请重新加载上下文');
    const labels={},evidence=[],chars=Array.from(ctx.text);
    Object.keys(ctx.rules).forEach((rule,index)=>{
      const value=document.getElementById(`severity-label-${index}`).value;
      labels[rule]=value==='unknown'?null:value==='true';
      if (value==='true') {
        const quote=document.getElementById(`severity-quote-${index}`).value;
        const raw=document.getElementById(`severity-start-${index}`).value.trim();
        const matches=[];
        for(let start=0;start<chars.length;start++) if(quote && chars.slice(start,start+Array.from(quote).length).join('')===quote) matches.push(start);
        const start=raw==='' && matches.length===1 ? matches[0] : Number(raw);
        if(!quote || raw==='' && matches.length!==1 || !Number.isInteger(start) || start<0 || chars.slice(start,start+Array.from(quote).length).join('')!==quote) throw new Error('正例须提供可定位原文；重复引用请明确开始位置');
        evidence.push({rule_id:rule,start,end:start+Array.from(quote).length,quote});
      }
    });
    const reviewer=document.getElementById('severity-gold-reviewer').value.trim();
    const reason=document.getElementById('severity-gold-reason').value.trim();
    const confirmed=document.getElementById('severity-gold-confirm').checked;
    if(!reviewer || !reason || !confirmed) throw new Error('请具名填写原因并确认人工核验');
    const path=severityGoldAdjudicationId
      ? `/projects/${state.pid}/severity-gold/${encodeURIComponent(severityGoldAdjudicationId)}/adjudicate`
      : `/projects/${state.pid}/severity-gold`;
    const result=await api('POST',path,{
      output_id:ctx.output_id,rubric_id:ctx.rubric_id,output_hash:ctx.output_hash,rubric_hash:ctx.rubric_hash,case_hash:ctx.case_hash,
      labels,evidence,reviewer,reason,confirmed_human_review:confirmed});
    document.getElementById('severity-gold-result').textContent=supersededId
      ? `仲裁ID：${result.id}；替代原记录 ${result.supersedes_id}。原金标保留，今后新审计必须使用仲裁结果。`
      : `金标ID：${result.id}；已锁定保存。可用于审计任务绑定。`;
    const target=document.getElementById('severity-adjudication-target');
    if(supersededId && target) Array.from(target.options).find(option=>option.value===supersededId)?.remove();
    if(target && !Array.from(target.options).some(option=>option.value===result.id)) {
      target.add(new Option(`${result.id.slice(0,18)}…（最新人工结论）`,result.id));
    }
    if(target) target.value=result.id;
    const loadAdjudication=document.getElementById('severity-adjudicate-load');
    if(loadAdjudication && target?.options.length) loadAdjudication.disabled=false;
    toast(supersededId?'人工严重金标仲裁已保存':'人工严重金标已保存');
    severityGoldAdjudicationId=null;
  } catch(e) { toast(errText(e),true); }
  finally { button.disabled=false; }
}
async function createPair() {
  const l = document.getElementById("pair-left").value, r = document.getElementById("pair-right").value;
  if (!l || !r) { toast("需要至少两个已存在的输出（先试运行或运行实验）", true); return; }
  const pr = await api("POST", `/projects/${state.pid}/pairs`,
    { left_output_id: l, right_output_id: r, purpose: "blind_ab" });
  document.getElementById("blind-id").value = pr.public_id;
  toast("对比已创建：" + pr.public_id);
  loadBlind();
}
async function loadBlind() {
  const pid = document.getElementById("blind-id").value.trim();
  if (!pid) { toast("请输入 public_id", true); return; }
  const b = await api("GET", `/pairs/${pid}/blind`);
  document.getElementById("blind-area").innerHTML = `
    <div class="sec-compare">
      <section class="sec-inset"><h3>输出 A</h3><div class="sec-readable">${esc(b.left.text)}</div></section>
      <section class="sec-inset"><h3>输出 B</h3><div class="sec-readable">${esc(b.right.text)}</div></section>
    </div>
    <div class="sec-form">
      <div class="sec-field"><label for="blind-pref">偏好</label>
        <select id="blind-pref">
          <option value="A">A 更好</option><option value="B">B 更好</option><option value="tie">相当</option>
          <option value="both_unusable">两边都不可用</option><option value="unknown">无法判断</option>
        </select></div>
      ${secondaryField("blind-reason", "理由（简短）", '<input id="blind-reason">')}
    </div>
    <div class="sec-actions"><button onclick="submitBlind('${pid}')">提交标注</button>
      <button class="ghost" onclick="revealPair('${pid}')">提交后揭示真实版本</button></div>`;
}
async function submitBlind(pid) {
  const payload = { preference: document.getElementById("blind-pref").value,
    scores: {}, evidence: [], reason: document.getElementById("blind-reason").value };
  const r = await api("POST", `/pairs/${pid}/annotations`, payload);
  toast("标注已提交：" + r.id);
}
async function revealPair(pid) {
  const r = await api("POST", `/pairs/${pid}/reveal`);
  toast(`真实映射：左=${r.left_output_id.slice(0, 14)}…，右=${r.right_output_id.slice(0, 14)}…`);
}

/* ---------------- 高级功能：评价器校准 ---------------- */
PAGES.judge = async (p) => {
  const [rs, js, conns] = await Promise.all([
    api("GET", `/projects/${p.id}/rubrics`), api("GET", `/projects/${p.id}/judges`),
    api("GET", "/settings/connections")]);
  const rubOpts = rs.rubrics.filter(r => r.status === "published")
    .map(r => `<option value="${r.id}">v${r.version_no} ${r.id.slice(0, 10)}…</option>`).join("");
  const connOpts = conns.connections.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  const audits = (await Promise.all(js.judges.map(j => api('GET', `/judges/${j.id}/severity-audits`))))
    .flatMap(result => result.tasks);
  const auditCards=await Promise.all(audits.map(async task=>severityAuditCard(task)+await usageReconciliationCard(task.id,'severity-audits')));
  audits.filter(task=>task.state==='running').forEach(task=>setTimeout(()=>{
    if(document.getElementById(`severity-${task.id}`)) pollSeverityAudit(task.id);
  },0));
  const judgeOpts=js.judges.map(j=>`<option value="${esc(j.id)}" data-recheck="${!!j.model_config?.calibration_policy?.blind_recheck}">评价器 v${j.version_no} · ${esc(j.status)}</option>`).join('');
  const rows = js.judges.map(j => `
    <tr><td>v${j.version_no}</td><td>${pill(j.status, j.status === "audited" ? "ok" :
      j.status === "stale" ? "bad" : "warn")}</td>
    <td class="small">构建 ${j.build_refs.length} / 审计 ${j.audit_refs.length}</td>
    <td class="small">${j.metrics && j.metrics.audit ? `审计n=${j.metrics.audit.n}` : "未校准"}${TaskInspector.recheckResult(j)}</td></tr>`).join("");
  const numberField = (id, title, attrs) => secondaryField(id, title, `<input id="${id}" type="number" ${attrs}>`);
  const rubricChoices = rubOpts || '<option value="">暂无已发布标准</option>';
  const connectionChoices = connOpts || '<option value="">暂无可用连接</option>';
  const judgeChoices = judgeOpts || '<option value="">尚未创建评价器</option>';
  return `
  <section class="card sec-card">
    ${secondaryHeading("创建评价器")}
    <p class="small muted">按已发布标准自动评分。准入门槛随创建冻结；未设置的门槛不能取得准入。</p>
    <div class="sec-form">
      ${secondaryField("jdg-rubric", "评价标准（已发布）", `<select id="jdg-rubric">${rubricChoices}</select>`)}
      ${secondaryField("jdg-conn", "评价模型连接", `<select id="jdg-conn">${connectionChoices}</select>`)}
    </div>
    <fieldset class="sec-inset">
      <legend>评分一致性门槛</legend>
      <div class="sec-form sec-three">
        ${numberField("jdg-min-groups", "评分审计最少来源数", 'min="5" step="1"')}
        ${numberField("jdg-exact", "评分完全一致率下限（0–1）", 'min="0" max="1" step="any"')}
        ${numberField("jdg-abstain", "评分弃权率上限（0–1）", 'min="0" max="1" step="any"')}
      </div>
      ${TaskInspector.recheckInfo()}
    </fieldset>
    <fieldset class="sec-inset">
      <legend>严重错误检测门槛</legend>
      <div class="sec-form sec-three">
        ${numberField("sev-positive", "每条严重规则最少正例来源", 'min="1" step="1"')}
        ${numberField("sev-negative", "每条严重规则最少负例来源", 'min="1" step="1"')}
        ${numberField("sev-recall", "严重检测召回率置信下界要求（0–1）", 'min="0" max="1" step="any"')}
        ${numberField("sev-false-positive", "严重检测误报率置信上界要求（0–1）", 'min="0" max="1" step="any"')}
        ${numberField("sev-unknown", "严重检测 unknown 比例上限（0–1）", 'min="0" max="1" step="any"')}
        ${numberField("sev-confidence", "严重审计置信水平（大于 0.5、小于 1）", 'min="0.500001" max="0.999999" step="any"')}
        <label class="sec-check sec-wide"><input id="sev-simultaneous" type="checkbox">同时保护所有严重规则的统计置信度</label>
      </div>
    </fieldset>
    <div class="sec-actions"><button onclick="createJudge()">创建</button>
      <span class="muted small">请按业务要求确定样本数量和可靠性。</span></div>
  </section>
  <section class="card sec-card" id="jdg-out-card">
    ${secondaryHeading("运行评分校准")}
    <p class="muted small">构建集与审计集必须使用不同来源的案例。</p>
    <div class="sec-form">
      <div class="sec-field sec-wide"><label for="jdg-selected">本次校准的评价器</label>
        <select id="jdg-selected" onchange="document.getElementById('jdg-feedback').replaceChildren()">${judgeChoices}</select></div>
      ${secondaryField("jdg-build", "构建集输出ID（每行一个，需人工核验gold）",
        '<textarea id="jdg-build" class="sec-mono" spellcheck="false" placeholder="out_..."></textarea>')}
      ${secondaryField("jdg-audit", "审计集输出ID（独立来源，每行一个）",
        '<textarea id="jdg-audit" class="sec-mono" spellcheck="false"></textarea>')}
    </div>
    <div class="sec-actions"><button onclick="calibrateJudge(this)">运行校准</button></div>
    <div id="jdg-feedback" class="sec-inset" aria-live="polite"></div>
  </section>
  <section class="card sec-card">
    <div class="sec-card-head">${secondaryHeading("评价器列表")}${pill(`共 ${js.judges.length} 个`)}</div>
    ${rows ? secondaryTable("评价器列表", ["版本", "状态", "规模", "指标"], rows)
      : secondaryEmpty("尚无评价器", "创建后可执行评分校准和严重错误审计。")}
  </section>
  <section class="card sec-card">
    ${secondaryHeading("严重错误检测审计任务")}
    <div class="sec-form">
      <div class="sec-field sec-wide"><label for="sev-judge">评价器</label><select id="sev-judge">${judgeChoices}</select></div>
      ${secondaryField("sev-build", "构建集人工严重金标ID（每行一个）",
        '<textarea id="sev-build" class="sec-mono" spellcheck="false"></textarea>')}
      ${secondaryField("sev-audit", "独立审计人工严重金标ID（每行一个，来源不能与构建集重叠）",
        '<textarea id="sev-audit" class="sec-mono" spellcheck="false"></textarea>')}
    </div>
    <fieldset class="sec-inset"><legend>审计预算</legend><div class="sec-form sec-three">
      ${secondaryField("sev-budget-mode", "预算单位", '<select id="sev-budget-mode"><option value="token">token</option><option value="money">金额（需已核实单价）</option></select>')}
      ${secondaryField("sev-total-limit", "总额度", '<input id="sev-total-limit">')}
      ${secondaryField("sev-search-limit", "审计额度", '<input id="sev-search-limit">')}
    </div></fieldset>
    <div class="sec-actions"><button onclick="createSeverityAudit(this)">绑定审计任务（不调用模型）</button></div>
    <p class="sec-note small">统计通过后仍需核验原始证据和评分准入，再由具名审核人激活。停止不能撤回已发送请求，未知费用继续保留。</p>
    ${audits.length ? auditCards.join('') : secondaryEmpty("暂无已绑定任务", "")}
  </section>`;
};

function severityAuditCard(task) {
  const aid = task.id, budget = task.budget;
  const resumable = ['bound', 'paused_budget', 'paused_interrupted'].includes(task.state);
  const labels = {bound:'待执行',running:'执行中',paused_budget:'预算暂停',paused_interrupted:'中断暂停',completed:'已完成',cancelled:'已停止'};
  return `<section class="sec-inset sec-audit" id="severity-${esc(aid)}" data-revision="${task.revision}" data-acceptance-limit="${esc(budget.acceptance_limit)}">
    <div class="sec-card-head"><h3>审计任务 <span class="sec-mono">${esc(aid)}</span></h3>
      ${pill(labels[task.state] || task.state, task.state === "completed" ? "ok" : task.state === "cancelled" ? "" : "warn")}</div>
    ${task.error ? `<p class="sec-note" role="status">${esc(task.error)}</p>` : ""}
    <p class="small muted">构建 ${task.build_count} / 独立审计 ${task.audit_count} / 规则 ${task.rule_count}</p>
    <p class="small">预算单位：${esc(budget.mode === 'money' ? Object.values(budget.prices)[0]?.currency || '金额' : 'token')}；已发生 ${esc(budget.spent.search)}；费用保留 ${esc(budget.reserved.search)}</p>
    <div class="sec-form">
      <label>总额度<input data-field="total_limit" value="${esc(budget.total_limit)}" ${task.state !== 'paused_budget' ? 'disabled' : ''}></label>
      <label>审计额度<input data-field="search_limit" value="${esc(budget.search_limit)}" ${task.state !== 'paused_budget' ? 'disabled' : ''}></label>
      <label>审核人<input data-field="reviewer" autocomplete="name"></label>
      <label>操作原因<input data-field="reason"></label>
    </div>
    <div class="sec-actions">
      ${resumable ? `<button onclick="severityAuditAction('${aid}','execute',this)">执行 / 继续</button>` : ''}
      ${task.state === 'paused_budget' ? `<button onclick="severityAuditAction('${aid}','budget',this)">增加预算</button>` : ''}
      ${!['completed','cancelled'].includes(task.state) ? `<button class="ghost" onclick="severityAuditAction('${aid}','cancel',this)">停止</button>` : ''}
      ${task.state === 'completed' ? `<button class="ghost" onclick="severityAuditAction('${aid}','verify-evidence',this)">核验完整证据</button><button onclick="severityAuditAction('${aid}','activate',this)">正式激活检测器</button>` : ''}
    </div>
    ${task.metrics.audit ? `<p>独立审计统计：${task.metrics.audit.eligible ? '达到冻结门槛' : '未达到冻结门槛'}；激活需另行核验。</p>` : ''}
  </section>`;
}

async function severityAuditAction(aid, action, button) {
  const card = document.getElementById(`severity-${aid}`);
  const field = key => card.querySelector(`[data-field="${key}"]`).value.trim();
  const revision = Number(card.dataset.revision);
  button.disabled = true;
  try {
    let body;
    if (action === 'activate' || action === 'cancel') {
      if (!field('reason') || (action === 'activate' && !field('reviewer'))) throw new Error('请填写操作原因；激活还须填写审核人。');
      body = {revision, reason:field('reason'), ...(action === 'activate' ? {reviewer:field('reviewer')} : {})};
    } else if (action === 'budget') {
      body = {revision, limits:{total_limit:field('total_limit'),search_limit:field('search_limit'),acceptance_limit:card.dataset.acceptanceLimit}};
    }
    const result = await api('POST', `/severity-audits/${aid}/${action === 'execute' ? 'dispatch' : action}`, body);
    toast(action === 'verify-evidence' ? `证据有效；统计${result.statistically_eligible ? '通过' : '未通过'}，核验不会自动激活。` : '操作已保存');
    if (action !== 'verify-evidence') await route();
    if (action === 'execute') pollSeverityAudit(aid);
  } catch (e) {
    toast(errText(e), true);
    if (action === 'execute') await route();
  }
  finally { button.disabled = false; }
}

const severityAuditPolls=new Map();
async function refreshSeverityPagePreservingDrafts() {
  const hash=location.hash;
  const drafts=Array.from(document.querySelectorAll('input,textarea,select')).filter(element=>
    !element.disabled && (element.id || element.closest('[id^="severity-"]'))).map(element=>({
      id:element.id,card:element.closest('[id^="severity-"]')?.id,field:element.dataset.field,
      value:element.value,checked:element.checked,type:element.type}));
  const track=event=>{
    const element=event.target;
    const draft=drafts.find(item=>item.id ? item.id===element.id :
      item.card===element.closest?.('[id^="severity-"]')?.id && item.field===element.dataset?.field);
    if(draft) { draft.value=element.value; draft.checked=element.checked; }
  };
  document.addEventListener('input',track);
  document.addEventListener('change',track);
  try { await route(); }
  finally {
    document.removeEventListener('input',track);
    document.removeEventListener('change',track);
  }
  if(location.hash!==hash) return;
  for(const draft of drafts) {
    const element=draft.id ? document.getElementById(draft.id) :
      document.getElementById(draft.card)?.querySelector(`[data-field="${draft.field}"]`);
    if(!element || element.disabled) continue;
    if(draft.type==='checkbox') element.checked=draft.checked;
    else if(element.tagName!=='SELECT' || Array.from(element.options).some(option=>option.value===draft.value)) element.value=draft.value;
  }
}
async function pollSeverityAudit(aid) {
  if(severityAuditPolls.has(aid)) return;
  const pageHash=location.hash;
  severityAuditPolls.set(aid,true);
  try {
    let previous=null;
    while(location.hash===pageHash && document.getElementById(`severity-${aid}`)) {
      const task=await api('GET',`/severity-audits/${aid}`);
      if(task.revision!==previous) {
        previous=task.revision;
        await refreshSeverityPagePreservingDrafts();
      }
      if(!['bound','running'].includes(task.state)) break;
      await new Promise(resolve=>setTimeout(resolve,1000));
    }
  } catch(e) { toast(errText(e),true); }
  finally { severityAuditPolls.delete(aid); }
}
async function createJudge() {
  const readPolicy = (mapping) => {
    const values=Object.entries(mapping).map(([key,id])=>[key,document.getElementById(id).value.trim()]);
    if (values.every(([,value])=>value==='')) return null;
    if (values.some(([,value])=>value==='' || !Number.isFinite(Number(value)))) throw new Error('一组准入门槛须全部填写为有限数值。');
    return Object.fromEntries(values.map(([key,value])=>[key,Number(value)]));
  };
  try {
  const score=readPolicy({min_groups:'jdg-min-groups',min_exact_rate:'jdg-exact',max_abstain_rate:'jdg-abstain'});
  const severe=readPolicy({min_positive_groups:'sev-positive',min_negative_groups:'sev-negative',min_recall_lower:'sev-recall',max_false_positive_upper:'sev-false-positive',max_unknown_rate:'sev-unknown',confidence:'sev-confidence'});
  if (document.getElementById("jdg-recheck").checked) {
    if (!score) throw new Error("额外复判还需填写来源数、完全一致率和弃权率三项评分门槛。");
    const policy=readPolicy({min_repeat_agreement:"jdg-repeat",min_order_agreement:"jdg-order",min_control_recall:"jdg-control"});
    if (!policy || Object.values(policy).some(v=>v<=0 || v>1)) throw new Error("三项复判门槛须大于 0 且不超过 1。");
    score.blind_recheck = policy;
  }
  const r = await api("POST", `/projects/${state.pid}/judges`, {
    rubric_id: document.getElementById("jdg-rubric").value,
    model_cfg: { connection_id: document.getElementById("jdg-conn").value,
      ...(score ? {calibration_policy:score} : {}),
      ...(severe ? {severity_calibration_policy:{...severe,simultaneous:document.getElementById('sev-simultaneous').checked}} : {})} });
  toast("评价器已创建：" + r.id);
  route();
  } catch (e) { toast(errText(e),true); }
}
async function createSeverityAudit(button) {
  button.disabled=true;
  try {
    const jid=document.getElementById('sev-judge').value;
    if (!jid) throw new Error('请先选择评价器。');
    await api('POST',`/judges/${jid}/severity-audits`,{
      build_gold_ids:linesToIds('sev-build'),audit_gold_ids:linesToIds('sev-audit'),
      budget:{mode:document.getElementById('sev-budget-mode').value,
              total_limit:document.getElementById('sev-total-limit').value.trim(),
              search_limit:document.getElementById('sev-search-limit').value.trim(),acceptance_limit:0}});
    toast('任务已绑定，尚未发送模型请求');
    await route();
  } catch(e) { toast(errText(e),true); }
  finally { button.disabled=false; }
}
function linesToIds(id) {
  return document.getElementById(id).value.split("\n").map(s => s.trim()).filter(Boolean);
}
async function calibrateJudge(button) {
  if (button.disabled) return;
  const current = pageGuard();
  button.disabled = true;
  try {
    const select = document.getElementById("jdg-selected");
    const jid = select.value;
    const live = () => current() && select.isConnected && select.value === jid;
    if (!jid) throw new Error("请先选择评价器。");
    const payload = {build_refs:linesToIds("jdg-build"),audit_refs:linesToIds("jdg-audit")};
    if (select.selectedOptions[0].dataset.recheck==="true") {
      if (!payload.audit_refs.length) throw new Error("请填写独立审计集，每个维度须包含人工 0 分和 3 分对照。");
      const count = 2 * payload.audit_refs.length;
      const go = await uiConfirm({tone:"warn",title:"确认额外复判调用",okText:"确认并运行校准", opener:button, current:live,
        message:`每条审计样本同顺序复判一次，再交换参考与输出顺序复判一次。共额外 ${count} 次模型调用，真实连接可能额外收费。重复检查不增加独立样本数。每个维度须含人工 0 分和 3 分对照。`});
      if (!go || !live()) return;
      payload.confirm_recheck_calls = count;
    }
    const r = await api("POST", `/judges/${jid}/calibrate`,payload);
    if (!live()) return;
    const out = document.getElementById("jdg-feedback");
    const admission = r.metrics?.admission;
    const result = admission?.eligible !== true
      ? "评分资格未通过。请核对独立样本和评分标准，正式验证先用人工盲评。"
      : admission.severe_admission !== true || !r.metrics?.severity_audit?.audit_id
        ? "评分检查通过，尚不能承担正式验证。还需单独完成严重错误审计。"
        : "两项检查已通过，能否用于当前任务仍取决于任务规则和独立验证。";
    out.innerHTML = `<p>${esc(result)}</p>${TaskInspector.recheckResult(r)}
      <details><summary>查看本次校准的完整指标</summary><pre id="jdg-out"></pre></details>`;
    out.querySelector("#jdg-out").textContent = "状态：" + r.status + "\n" + JSON.stringify(r.metrics,null,2);
  } catch (e) { if (current()) toast(errText(e), true); }
  finally { button.disabled = false; }
}

/* ---------------- 高级功能：提示词库 ---------------- */
PAGES.prompts = async (p) => {
  const ps = await api("GET", `/projects/${p.id}/prompts`);
  const rel = await api("GET", `/projects/${p.id}/releases`);
  const rows = ps.prompts.map(v => `
    <tr><td class="small">${esc(v.name)}</td><td>v${v.version_no}</td>
    <td>${pill(v.origin === "optimizer" ? "优化候选" : "人工", v.origin === "optimizer" ? "brand" : "")}</td>
    <td class="small">${esc(v.variables.join("、"))}</td>
    <td class="small">${v.length || v.body.length} 字</td>
    <td class="sec-mono">${esc(v.hash.slice(0, 10))}</td>
    <td>${rel.current && rel.current.prompt_version_id === v.id ? pill("当前使用", "ok") : '<span class="muted">—</span>'}</td>
    <td class="sec-wrap-cell">${esc(v.hypothesis || "—")}</td>
    <td><button class="ghost" onclick="copyPrompt('${v.id}')">复制</button></td></tr>`).join("");
  const runtimeFields = p.contract.runtime_fields.map(f => f.name).join("、");
  return `
  <section class="card sec-card">
    <div class="sec-card-head">${secondaryHeading("提示词版本库")}${pill(`共 ${ps.prompts.length} 个`)}</div>
    <p class="muted small">运行与发布引用明确版本。人工版本和优化候选都保留，新增版本不会改变当前使用版本。</p>
    ${rows ? secondaryTable("提示词版本库", ["名称", "版本", "来源", "变量", "长度", "哈希", "状态", "假设", "操作"], rows, "sec-prompt-table")
      : secondaryEmpty("还没有提示词版本", "可在下方创建人工版本。对比版本在试运行页。")}
  </section>
  <section class="card sec-card">
    ${secondaryHeading("新建版本")}
    <p class="muted small">运行时白名单变量：${esc(runtimeFields || "无")}。</p>
    <div class="sec-form">
      <div class="sec-field sec-wide"><label for="pv-name">名称</label><input id="pv-name" value="人工修改版"></div>
      <div class="sec-field sec-wide"><label for="pv-body">正文（可用 {{变量}}）</label>
        <textarea id="pv-body" class="sec-editor" spellcheck="false"></textarea></div>
      ${secondaryField("pv-vars", "变量（逗号分隔，必须属于白名单）",
        `<input id="pv-vars" class="sec-mono" value="${esc(runtimeFields)}">`)}
      ${secondaryField("pv-frozen", "冻结组件（JSON数组，可空）", '<input id="pv-frozen" class="sec-mono" value="[]">')}
    </div>
    <div class="sec-actions"><button onclick="createPromptAdv()">创建新版本</button></div>
  </section>`;
};
async function createPromptAdv() {
  const frozen = document.getElementById("pv-frozen").value.trim();
  try {
    await api("POST", `/projects/${state.pid}/prompts`, {
      name: document.getElementById("pv-name").value.trim() || "默认提示词",
      body: document.getElementById("pv-body").value,
      variables: document.getElementById("pv-vars").value.split(",").map(s => s.trim()).filter(Boolean),
      frozen_segments: frozen ? JSON.parse(frozen) : [], params: {} });
    toast("新版本已创建（不改变当前使用指针）");
    route();
  } catch (e) { toast(errText(e), true); }
}

/* ---------------- 高级功能：试运行 ---------------- */
PAGES.playground = async (p) => {
  const [ps, items] = await Promise.all([
    api("GET", `/projects/${p.id}/prompts`), api("GET", `/projects/${p.id}/items?size=100`)]);
  const pvOpts = ps.prompts.map(v =>
    `<option value="${v.id}">${esc(v.name)} v${v.version_no}（${esc(originLabel(v.origin))}）</option>`).join("");
  const itOpts = items.items.map(i =>
    `<option value="${i.id}">${esc(i.case_id)}</option>`).join("");
  const versions = pvOpts || '<option value="">暂无提示词版本</option>';
  const cases = itOpts || '<option value="">暂无可用案例</option>';
  return `
  <section class="card sec-card">
    ${secondaryHeading("单条试运行")}
    <p class="muted small">选择一个版本和一条案例，即可快速核对格式和输出。每次请求都计入账本。</p>
    <div class="sec-form sec-inline-actions">
      ${secondaryField("tr-pv", "提示词版本", `<select id="tr-pv">${versions}</select>`)}
      ${secondaryField("tr-item", "案例", `<select id="tr-item">${cases}</select>`)}
      <button onclick="trial()" ${pvOpts && itOpts ? "" : "disabled"}>执行试运行</button>
    </div>
    ${pvOpts && itOpts ? "" : '<p class="sec-note">需要至少一个提示词版本和一条案例。</p>'}
    <div id="tr-out" aria-live="polite"></div>
  </section>
  <section class="card sec-card">
    ${secondaryHeading("版本对比")}
    <div class="sec-form sec-inline-actions">
      ${secondaryField("df-a", "版本 A", `<select id="df-a">${versions}</select>`)}
      ${secondaryField("df-b", "版本 B", `<select id="df-b">${versions}</select>`)}
      <button class="ghost" onclick="diffPrompt()" ${pvOpts ? "" : "disabled"}>对比</button>
    </div>
    <pre id="df-out" class="hidden" tabindex="0" aria-label="版本差异"></pre>
  </section>`;
};
async function trial() {
  const r = await api("POST", `/prompts/${document.getElementById("tr-pv").value}/trial`,
    { item_id: document.getElementById("tr-item").value });
  document.getElementById("tr-out").innerHTML = `
    <section class="sec-inset">
      <div class="sec-card-head"><h3>输出</h3>${pill(r.generation.status)}</div>
      <div class="sec-readable">${esc(r.generation.text || r.generation.error || "")}</div>
      ${r.evaluation ? `<details class="sec-fold"><summary>查看评价</summary><pre tabindex="0">${esc(JSON.stringify(r.evaluation, null, 2))}</pre></details>` : ""}
    </section>`;
}
async function diffPrompt() {
  const a = document.getElementById("df-a").value, b = document.getElementById("df-b").value;
  const d = await api("GET", `/prompts/${a}/diff?b_id=${encodeURIComponent(b)}`);
  const out = document.getElementById("df-out");
  out.classList.remove("hidden");
  out.textContent = `正文不同：${d.body_changed}；参数不同：${d.params_changed}；冻结段不同：${d.frozen_changed}\n\n` +
    editDiffText(d.body_diff) + "\n\n" +
    `--- A 正文 ---\n${d.a_body}\n\n--- B 正文 ---\n${d.b_body}`;
}

/* ---------------- 高级功能：实验配置 ---------------- */
PAGES.experiment = async (p,inspection) => {
  const [ps, mans, rs, js, conns, prices] = await Promise.all([
    api("GET", `/projects/${p.id}/prompts`), api("GET", `/projects/${p.id}/manifests`),
    api("GET", `/projects/${p.id}/rubrics`), api("GET", `/projects/${p.id}/judges`),
    api("GET", "/settings/connections"), api("GET", "/settings/prices")]);
  const devItems = await api("GET", `/projects/${p.id}/items?split=dev&size=100`);
  const selItems = await api("GET", `/projects/${p.id}/items?split=select&size=100`);
  const pvOpts = ps.prompts.map(v => `<option value="${v.id}">${esc(v.name)} v${v.version_no}</option>`).join("");
  const manOpts = mans.manifests.map(m => `<option value="${m.id}">${esc(m.id)}</option>`).join("");
  const rubOpts = rs.rubrics.filter(r => r.status === "published")
    .map(r => `<option value="${r.id}">v${r.version_no}</option>`).join("");
  const judgeOpts = `<option value="">（探索模式：不用评价器）</option>` + js.judges
    .map(j => `<option value="${j.id}">v${j.version_no}（${esc(j.status)}）</option>`).join("");
  const connOpts = conns.connections.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  const devIds = devItems.items.map(i => i.id), selIds = selItems.items.map(i => i.id);
  window._devIds = devIds; window._selIds = selIds;
  window._budgetConnections = conns.connections;
  window._budgetPrices = prices.prices;
  window._budgetMode = "token";
  window._budgetDrafts = {};
  return `
  ${TaskInspector.gate(p,inspection)}
  <section class="card sec-card sec-experiment">
    ${secondaryHeading("配置与启动")}
    <p class="muted small">常规使用建议走六步流程。这里可冻结完整的配置快照，分别设置搜索和独立验收预算；同一键重复点击只创建一次运行。</p>
    <fieldset class="sec-inset"><legend>版本与模式</legend><div class="sec-form">
      <div><label for="ex-pv">基线提示词版本</label><select id="ex-pv">${pvOpts || '<option value="">暂无基线提示词</option>'}</select></div>
      <div><label for="ex-man">切分清单</label><select id="ex-man">${manOpts || '<option value="">暂无冻结清单</option>'}</select></div>
      <div><label for="ex-rubric">评价标准</label><select id="ex-rubric">${rubOpts || '<option value="">暂无已发布标准</option>'}</select></div>
      <div><label for="ex-judge">评价器（批量模式必须通过校准准入）</label><select id="ex-judge">${judgeOpts}</select></div>
      <div><label for="ex-mode">模式</label><select id="ex-mode"><option value="explore">explore 探索</option>
        <option value="batch">batch 批量</option></select></div>
      <div><label for="ex-conn">生成/评价/优化连接</label><select id="ex-conn" onchange="updateBudgetUnit()">${connOpts || '<option value="">暂无可用连接</option>'}</select></div>
      <div class="sec-note sec-wide">写入快照：开发集 <b>${devIds.length}</b> 条 / 选择集 <b>${selIds.length}</b> 条</div>
    </div></fieldset>
    <fieldset class="sec-inset"><legend>搜索策略</legend><div class="sec-form">
      <div><label for="ex-strategy">搜索策略</label><select id="ex-strategy" onchange="updateAdvancedOptimizationStrategy()">
        <option value="reflection">反思式逐轮优化</option><option value="single">单次反思改写</option>
        <option value="gepa">GEPA 前沿搜索（可选扩展）</option></select></div>
      <div><label for="ex-cand">优化轮数上限</label><input id="ex-cand" type="number" min="0" max="10000" value="3"></div>
      <div hidden><label for="ex-gepa-rounds">GEPA 迭代上限（轮）</label><input id="ex-gepa-rounds" type="number" min="1" max="10000" value="3" disabled>
        <p class="muted small">未产生候选也算一轮。连续无改善指完整可评的选择集平均分未提高。</p></div>
      <div class="sec-wide" hidden><label for="ex-gepa-calls">GEPA 案例评价上限（次）</label><input id="ex-gepa-calls" type="number" min="1" max="10000" value="40" disabled>
        <p class="muted small">这不是模型请求数。最低为选择案例数 × 2 + 2。默认每批 3 条，首轮额度紧时预先改为 1 或 2 条；不拆开配对或选择集。生成、改写和完整复核另受模型请求与费用预算限制。</p></div>
      <div><label for="ex-sample">开发集抽样</label><input id="ex-sample" type="number" value="8"></div>
      <div><label for="ex-delta">最小提升阈值</label><input id="ex-delta" type="number" step="0.01" value="0.05"></div>
      <div><label for="ex-stall">连续无改善停止（轮）</label><input id="ex-stall" type="number" min="1" max="10000" value="2"></div>
      <div><label for="ex-len">提示词长度上限（字）</label><input id="ex-len" type="number" value="4000"></div>
    </div>${searchLimitFields("ex")}</fieldset>
    <fieldset class="sec-inset"><legend>人工参与与最终评价</legend><div class="sec-form">
      <div><label for="ex-human">人工参与模式</label><select id="ex-human"><option value="">自动连续执行</option>
        <option value="1">每轮等待人工评价</option></select><p class="muted small">GEPA 目前连续搜索，不支持逐轮人工暂停。</p></div>
      <div><label for="ex-final-eval">独立考试的最终评价</label><select id="ex-final-eval"><option value="human">人工逐侧盲评</option><option value="model">模型评价（须选定已校准且通过严重风险审计的评价器）</option></select></div>
    </div></fieldset>
    <fieldset class="sec-inset"><legend>预算</legend><div class="sec-form">
      <div class="sec-wide"><label for="ex-bmode">预算模式</label><select id="ex-bmode" onchange="changeBudgetMode()"><option value="token">Token 用量</option>
        <option value="money">金额估算</option></select></div>
    </div><div class="sec-form sec-three">
      <div><label id="ex-total-label" for="ex-btotal">总额度（token）</label><input id="ex-btotal" type="number" min="0" value="2000000"></div>
      <div><label id="ex-search-label" for="ex-bsearch">搜索额度（token）</label><input id="ex-bsearch" type="number" min="0" value="1200000"></div>
      <div><label id="ex-accept-label" for="ex-baccept">验收预留（token）</label><input id="ex-baccept" type="number" min="0" value="600000"></div>
    </div>
      <p id="ex-budget-help" class="small muted">Token额度包含输入与输出；在途和费用未知请求会保留预留。</p>
    </fieldset>
    <div class="sec-actions">
      <button class="ghost" data-new-run onclick="validateRun()">校验并预估</button>
      <button data-new-run onclick="startRunAdv()">启动实验</button>
    </div>
    <pre id="ex-out" class="hidden" tabindex="0" aria-label="配置校验结果"></pre>
  </section>`;
};
function updateAdvancedOptimizationStrategy() {
  const strategy = document.getElementById("ex-strategy").value;
  const rounds = document.getElementById("ex-cand");
  rounds.disabled = strategy === "single" || strategy === "gepa";
  if (strategy === "single") rounds.value = "1";
  if (strategy === "reflection") rounds.value = "3";
  const human = document.getElementById("ex-human");
  human.disabled = strategy === "gepa";
  if (strategy === "gepa") human.value = "";
  document.getElementById("ex-gepa-calls").disabled = strategy !== "gepa";
  searchModeFields("ex", strategy);
}
function changeBudgetMode() {
  const ids = ["ex-btotal", "ex-bsearch", "ex-baccept"];
  const mode = document.getElementById("ex-bmode").value;
  window._budgetDrafts[window._budgetMode] = ids.map(id => document.getElementById(id).value);
  const values = window._budgetDrafts[mode] || (mode === "token" ? ["2000000", "1200000", "600000"] : ["", "", "0"]);
  ids.forEach((id, index) => { document.getElementById(id).value = values[index]; });
  window._budgetMode = mode;
  updateBudgetUnit();
}
function updateBudgetUnit() {
  const money = document.getElementById("ex-bmode").value === "money";
  const connection = (window._budgetConnections || []).find(c => c.id === document.getElementById("ex-conn").value);
  const price = (window._budgetPrices || {})[connection?.model];
  const unit = money ? (price?.currency || "先配置单价和币种") : "token";
  [["ex-total-label", "总额度"], ["ex-search-label", "搜索额度"], ["ex-accept-label", "验收预留"]].forEach(([id, label]) => {
    document.getElementById(id).textContent = `${label}（${unit}）`;
  });
  ["ex-btotal", "ex-bsearch", "ex-baccept"].forEach(id => { document.getElementById(id).step = money ? "any" : "1"; });
  document.getElementById("ex-budget-help").textContent = money
    ? `按模型 ${connection?.model || "未选择"} 的单价估算；${price ? "币种 " + unit : "请先在设置页配置输入/输出单价与币种"}。金额由你填写，启动时冻结价格。费用未知保留预留；此处不核验供应商账单或账户余额。`
    : "Token额度包含输入与输出；在途和费用未知请求会保留预留。";
}
function collectDraft() {
  const conn = document.getElementById("ex-conn").value;
  return {
    mode: document.getElementById("ex-mode").value,
    prompt: { baseline_id: document.getElementById("ex-pv").value },
    manifest_id: document.getElementById("ex-man").value,
    rubric_id: document.getElementById("ex-rubric").value,
    judge_id: document.getElementById("ex-judge").value || null,
    acceptance: { evaluation_source: document.getElementById("ex-final-eval").value },
    data: { dev_item_ids: window._devIds, select_item_ids: window._selIds },
    models: { generation: { connection_id: conn }, evaluation: { connection_id: conn },
              optimizer: { connection_id: conn } },
    optimization: { strategy: document.getElementById("ex-strategy").value,
      ...collectSearchLimits("ex", document.getElementById("ex-strategy").value),
      dev_sample_size: +document.getElementById("ex-sample").value,
      min_delta: +document.getElementById("ex-delta").value,
      length_limit_chars: +document.getElementById("ex-len").value,
      human_in_loop: !!document.getElementById("ex-human").value },
    budget: { mode: document.getElementById("ex-bmode").value,
      total_limit: document.getElementById("ex-btotal").value.trim(),
      search_limit: document.getElementById("ex-bsearch").value.trim(),
      acceptance_limit: document.getElementById("ex-baccept").value.trim() },
  };
}
async function validateRun() {
  try {
    const r = await api("POST", `/projects/${state.pid}/runs/validate`, TaskInspector.bindRun(state.pid,collectDraft()));
    document.getElementById("ex-out").classList.remove("hidden");
    document.getElementById("ex-out").textContent =
      "校验通过。\n预算与冻结价格：\n" + JSON.stringify(r.snapshot.budget, null, 2) +
      "\n调用与人工工作量估算：\n" + JSON.stringify(r.estimate, null, 2);
  } catch (e) {
    document.getElementById("ex-out").classList.remove("hidden");
    document.getElementById("ex-out").textContent = errText(e);
  }
}
async function startRunAdv() {
  try {
    const r = await submitRunOnce((pid, current) =>
      createRunRequest(pid, TaskInspector.bindRun(pid, collectDraft()), current));
    toast("实验已启动：" + r.id);
    location.hash = `#/proj/${state.pid}/run/${r.id}`;
  } catch (e) { toast(errText(e), true); }
}

/* ---------------- 高级功能：验收报告 ---------------- */
PAGES.acceptance = async (p,inspection) => {
  const [runs, reps] = await Promise.all([
    api("GET", `/projects/${p.id}/runs`), api("GET", `/projects/${p.id}/reports`)]);
  const done = runs.runs.filter(r => r.state === "completed" && r.locked_candidate && TaskInspector.runAllowed(inspection,r));
  const runOpts = done.map(r => `<option value="${r.id}">${esc(r.id)}（锁定：${esc(r.locked_candidate || "未锁定")}）</option>`).join("");
  const repRows = reps.reports.map(r=>reportRow(p.id,r,false)).join("");
  return `
  ${TaskInspector.gate(p,inspection)}
  <section class="card sec-card">
    ${secondaryHeading("独立验收")}
    <p class="muted small">先在运行详情锁定候选。解封后考题一次性消耗；第五步「用新例子验证」提供更完整的报告解读。</p>
    <div class="sec-form sec-single sec-inline-actions">
      ${secondaryField("acc-run", "已完成并锁定的运行", `<select id="acc-run" ${done.length?'':'disabled'}>${runOpts || '<option value="">暂无可验证运行</option>'}</select>`)}
      <button data-new-run onclick="acceptRun()" ${done.length?'':'disabled'}>查看任务或前往验证</button>
    </div>
  </section>
  <section class="card sec-card">
    <div class="sec-card-head">${secondaryHeading("验收报告")}${pill(`共 ${reps.reports.length} 份`)}</div>
    ${repRows ? secondaryTable("验收报告", ["报告", "结论", "配对差异", "规模"], repRows)
      : secondaryEmpty("暂无验收报告", "完成独立验收后会生成报告。")}
  </section>`;
};

/* ---------------- 高级功能：使用与反馈 ---------------- */
PAGES.learning = async (p) => {
  const progress=await getProgress(p.id);
  if (!progress.report_id) return `<section class="card sec-card">
    ${secondaryHeading("验收观察")}
    ${secondaryEmpty("本轮没有已结束的验收报告", "先完成独立验收，才可使用已暴露的结果。")}
    <div class="sec-actions"><a href="#/proj/${esc(p.id)}/verify">前往用新例子验证</a></div>
  </section>`;
  const view=await api('GET',`/projects/${p.id}/reports/${progress.report_id}/learning`);
  window._learningContext={pid:p.id,...view};
  return `<section class="card sec-card">
      <div class="sec-card-head">${secondaryHeading("把验收观察用于下一轮开发")}${pill(`共 ${view.items.length} 个案例`)}</div>
      <p>${esc(view.note)}</p>
      <p class="muted small">只转入明确选择的案例，保留原参考资料，不将 AI 输出当作答案。“可能原因”仍需复测。转入后回第二步冻结用途，再启动下一轮。</p>
      ${view.items.length ? "" : secondaryEmpty("没有可转入的案例", "原报告和制品保持不变。")}
    </section>
    ${view.items.map((item,index)=>`<section class="card sec-card">
      <div class="sec-card-head">${secondaryHeading(`案例 ${item.case_id}`)}${item.transfer ? pill("已转入练习","ok") : ""}</div>
      <p class="small muted">原来源：<span class="sec-mono">${esc(item.source_group_id)}</span></p>
      <details class="sec-fold"><summary>查看原输入与已结束的输出</summary>
        <h3>原输入</h3><pre tabindex="0">${esc(JSON.stringify(item.runtime_input,null,2))}</pre>
        <div class="sec-compare">${item.outputs.map(output=>`<section>
          <div class="sec-card-head"><h3>${output.role==='candidate'?'候选输出':'原版输出'}</h3>${pill(output.status)}</div>
          <div class="sec-readable">${esc(output.text)}</div>
        </section>`).join('')}</div></details>
      ${item.transfer ? `<p id="learning-saved-${index}">已转入练习，原制品和报告保持不变。</p>` : `<div class="sec-form">
        ${secondaryField(`learning-problem-${index}`, "你观察到的具体问题", `<textarea id="learning-problem-${index}"></textarea>`)}
        ${secondaryField(`learning-expected-${index}`, "下一轮希望达到的表现", `<textarea id="learning-expected-${index}"></textarea>`)}
        <label class="sec-check sec-wide"><input type="checkbox" id="learning-confirm-${index}">确认用于开发；该来源及同内容不能再次作为新验证证据</label>
      </div>
      <div class="sec-actions"><button id="learning-transfer-${index}" onclick="transferLearning(${index})">确认转入下一轮练习</button></div>`}
    </section>`).join('')}
    <div class="sec-actions"><a href="#/proj/${p.id}/evaluate" role="button" class="nav-button">返回第二步，冻结用途并准备下一轮</a></div>`;
};
async function transferLearning(index) {
  const context=window._learningContext;
  if(!context || context.pid!==state.pid) return toast('任务已变化，请重新加载',true);
  const button=document.getElementById('learning-transfer-'+index);
  button.disabled=true;
  try {
    await api('POST',`/projects/${state.pid}/reports/${context.report_id}/learning`,{
      context_hash:context.context_hash,item_id:context.items[index].item_id,
      problem:document.getElementById('learning-problem-'+index).value,
      expected:document.getElementById('learning-expected-'+index).value,
      confirm_development_use:document.getElementById('learning-confirm-'+index).checked});
    toast('已另建练习副本并保留来源与原意见；原考试材料未改写');route();
  } catch(error) { toast(errText(error),true);button.disabled=false; }
}
PAGES.decide = async (p,inspection) => {
  const progress = await getProgress(p.id);
  const run = progress.run_id ? await api('GET', `/runs/${progress.run_id}`) : null;
  const report = progress.report_id ? await api('GET', `/reports/${progress.report_id}`) : null;
  const eligible = (run?.candidates || []).filter(c=>['kept','retained_alt'].includes(c.decision));
  const trialAllowed = !!eligible.length && !progress.goal_confirmation_required;
  const adopted = trialAllowed && TaskInspector.reportAllowed(inspection,report) && eligible.some(c=>c.prompt_version_id===report.candidate_ref);
  window._decisionContext = {pid:p.id, run_id:run?.id, context_hash:progress.context_hash, report_id:report?.id || ''};
  const pending = `
    ${progress.active_task ? `<div class="card"><b>还有任务需要处理</b><p>${esc(progress.next_action)}</p><a href="#/proj/${p.id}/${progress.next_page}">返回当前任务</a></div>` : ''}
    ${TaskInspector.gate(p,inspection)}`;
  const actions = `<section class="card wf-card wf-decision">
      <h2 class="wf-heading">选择处理方式</h2>
      ${progress.decision ? `<p id="decision-saved">已保存：${esc(({keep_original:'维持原版，不切换使用指针',save_trial:'保存试用，尚未独立验证',adopt:'依据本轮合格报告采用'})[progress.decision.decision])}</p>` : ''}
      ${run && !progress.decision && !progress.active_task ? `<label for="decision-candidate">可供试用或采用的候选</label><select id="decision-candidate" onchange="document.getElementById('decision-adopt').disabled = this.selectedOptions[0]?.dataset.eligible !== 'true'">${eligible.map(c=>`<option value="${esc(c.candidate_id)}" data-eligible="${adopted && c.prompt_version_id===report.candidate_ref}" ${adopted && c.prompt_version_id===report.candidate_ref ? 'selected' : ''}>${esc(c.candidate_id)}：${esc(c.rationale || '')}</option>`).join('') || '<option value="">没有值得保留的改写</option>'}</select>
      <div class="wf-actions"><button id="decision-keep" onclick="saveWorkflowDecision('keep_original')">维持原版，不切换版本</button>
      <button class="grey" id="decision-trial" onclick="saveWorkflowDecision('save_trial')" ${trialAllowed ? '' : 'disabled'}>保存试用（未验证）</button>
      <button id="decision-adopt" onclick="saveWorkflowDecision('adopt')" ${adopted ? '' : 'disabled'}>依据合格报告采用</button></div>
      <p class="small muted">保存试用不会改变当前正式使用版本。正式采用由服务器重新核验报告、正文、协议、风险与评价证据，不靠按钮状态放行。</p>` : !run ? `<p>请先完成本轮搜索。<a href="#/proj/${p.id}/optimize">返回自动优化</a></p>` : ''}
      <a href="#/proj/${p.id}/usage">查看使用安排、回滚和反馈</a>
      ${report ? `<p><a href="#/proj/${p.id}/learning">把本轮验收观察转入下一轮开发 →</a></p>` : ''}
      ${progress.decision ? `<p class="small muted">开始下一轮时，先检查目标与标准，再为下一次独立验证补充新来源。原报告和决定始终保留。</p><a href="#/proj/${p.id}/evaluate" role="button" class="nav-button grey">准备下一轮材料与标准 →</a>` : ''}
  </section>`;
  const content = report
    ? await renderWorkflowReport(p.id, report.id, {decision:true, canAdopt:adopted, actions})
    : `<section class="card wf-card">
        <h2 class="wf-heading">本轮尚未独立验证</h2>
        <p>练习和比较结果不能证明新版更好。没有可验证的改写时，保留原版是正常结果；保存试用会明确保留未验证身份。</p>
      </section>${actions}`;
  return pending + content + stepBar(progress,p.id);
};
async function saveWorkflowDecision(decision) {
  const context = window._decisionContext;
  if (!context || context.pid !== state.pid || !context.run_id) return toast('当前运行已变化，请刷新', true);
  // Disable only live controls. On failure a previously blocked action
  // must never be enabled (including when another tab changed the goal).
  const controls = [...document.querySelectorAll('button[id^="decision-"]:enabled, #decision-candidate:enabled')];
  controls.forEach(control=>control.disabled=true);
  try {
    const saved = await api('POST', `/projects/${context.pid}/workflow/decision`, {...context,decision,
      candidate_id:document.getElementById('decision-candidate')?.value || ''});
    let note = '本轮决定已保存，使用与验证状态分别保留';
    if (decision !== 'keep_original') {
      const snapshot = await api('GET', `/projects/${context.pid}/releases`);
      const linked = decision === 'adopt' ? snapshot.current :
        snapshot.history.find(h => h.id === saved.release_ref && h.status === 'trial');
      if (!linked || linked.id !== saved.release_ref || linked.prompt_version_id !== saved.candidate_ref ||
          linked.report_ref !== saved.report_ref) {
        note = '历史决定已保留，但当前记录已变化，请到使用与反馈核对。';
      }
    }
    if (context !== window._decisionContext || state.pid !== context.pid ||
        location.hash !== `#/proj/${context.pid}/decide`) return;
    toast(note);
    route();
  } catch (error) {
    controls.forEach(control=>control.disabled=false);
    if (context === window._decisionContext && ['WORKFLOW_CONTEXT_CHANGED','WORKFLOW_DECISION_LOCKED',
        'GOAL_PROTOCOL_CONFIRMATION_REQUIRED','WORKFLOW_TASK_PENDING'].includes(error.body?.code)) await route();
    toast(errText(error),true);
  }
}
PAGES.usage = async (p, inspection) => {
  const [rel, reps, ps, fb] = await Promise.all([
    api("GET", `/projects/${p.id}/releases`), api("GET", `/projects/${p.id}/reports`),
    api("GET", `/projects/${p.id}/prompts`), api("GET", `/projects/${p.id}/feedback`)]);
  const archived = p.status !== "active", current = rel.current;
  const versions = new Map(ps.prompts.map(v => [v.id, `${v.name} v${v.version_no}`]));
  const reports = new Map(reps.reports.map(r => [r.id, r]));
  const label = id => versions.get(id) || id;
  const qualified = h => {
    const r = reports.get(h.report_ref);
    return !!r && r.candidate_ref === h.prompt_version_id && TaskInspector.reportAllowed(inspection, r);
  };
  const reportRef = id => id && reports.has(id) && typeof reportLink === 'function' ? reportLink(p.id, id) : esc(id || "无报告");
  const pvOpts = ps.prompts.map(v => `<option value="${esc(v.id)}">${esc(label(v.id))}</option>`).join("");
  const repOpts = `<option value="">不绑定报告（仅供试用）</option>` + reps.reports.map(r => {
    const eligible = TaskInspector.reportAllowed(inspection, r);
    return `<option value="${esc(r.id)}" data-candidate="${esc(r.candidate_ref)}" data-eligible="${eligible}">${esc(label(r.candidate_ref))} · ${eligible ? '可采用' : '仅参考'} · ${esc(r.id.slice(-6))}</option>`;
  }).join("");
  const hist = rel.history.map(h => {
    const status = {active:"当前使用",trial:"仅试用",superseded:"已替换",rolled_back:"已回滚"}[h.status] || "历史记录";
    const isSame = current && current.prompt_version_id === h.prompt_version_id && current.report_ref === h.report_ref;
    const allowed = qualified(h);
    const canRestore = !archived && current && !isSame && allowed && ["superseded","rolled_back"].includes(h.status);
    const why = archived ? "已归档" : h.status === "trial" ? "不能回滚" : !allowed ? "需重新验收" :
      isSame ? (current.id === h.id ? "正在使用" : "与当前相同") : "暂无正式版本";
    return `<tr data-release-id="${esc(h.id)}">
      <td><b>${esc(label(h.prompt_version_id))}</b>
        <details class="sec-tiny-fold"><summary>记录与报告 · ${esc(h.id.slice(-6))}</summary>
          <dl class="sec-meta"><div><dt>发布</dt><dd>${esc(h.id)}</dd></div>
            <div><dt>版本</dt><dd>${esc(h.prompt_version_id)}</dd></div>
            <div><dt>模型</dt><dd>${esc(h.model_config?.model || "未记录")}</dd></div>
            <div><dt>报告</dt><dd>${reportRef(h.report_ref)}</dd></div>
          </dl>
        </details></td>
      <td>${pill(status, h.status === "trial" || !allowed ? "warn" : h.status === "active" ? "ok" : "")}</td>
      <td class="sec-mono">${esc(fmtTime(h.created_at))}</td>
      <td>${canRestore ? `<button class="ghost" data-rollback="${esc(h.id)}" data-version="${esc(h.prompt_version_id)}"
        data-label="${esc(label(h.prompt_version_id))}" data-report="${esc(h.report_ref)}"
        aria-label="回滚到${esc(label(h.prompt_version_id))}，记录${esc(h.id.slice(-6))}" onclick="release('rollback',this)">回滚到此版</button>` : `<span class="small muted">${why}</span>`}</td>
    </tr>`;
  }).join("");
  const fbRows = fb.feedback.map(f => `
    <tr><td>${esc({direct:"直接采用",minor_edit:"轻微修改",major_edit:"实质修改",abandoned:"放弃"}[f.adoption] || f.adoption)}</td><td>${esc(f.reason)}</td>
    <td>${pill(f.status === "pending_review" ? "待核验" : f.status, f.status === "pending_review" ? "warn" : "")}</td>
    <td class="sec-mono">${esc(fmtTime(f.created_at))}</td></tr>`).join("");
  return `
  ${TaskInspector.gate(p,inspection)}
  <section id="release-panel" data-project="${esc(p.id)}" data-archived="${archived}"
    data-current="${esc(current?.id || '')}" data-revision="${current?.revision || 0}"
    data-version="${esc(current?.prompt_version_id)}" data-report="${esc(current?.report_ref)}"
    data-label="${esc(current ? label(current.prompt_version_id) : '尚无正式版本')}">
    <section class="card sec-card sec-feature">${secondaryHeading("当前使用版本")}
      ${current ? `<div class="sec-card-head"><h3 class="sec-version">${esc(label(current.prompt_version_id))}</h3>
          ${qualified(current) ? pill("报告核验通过","ok") : pill("历史采用，需重新验收","warn")}</div>
        <dl class="sec-meta"><div><dt>模型</dt><dd>${esc(current.model_config?.model || "模型未记录")}</dd></div>
        <div><dt>绑定报告</dt><dd>${reportRef(current.report_ref)}</dd></div>
        <div><dt>发布</dt><dd>${esc(current.id)} · ${esc(fmtTime(current.created_at))}</dd></div></dl>`
        : '<p class="muted">尚未正式采用任何版本。</p>'}
    </section>
    <section class="card sec-card">${secondaryHeading("发布版本")}
      <p class="muted small">正式采用和回滚只切换本项目的使用版本。试用不会替换正式版本，所有历史记录都会保留。</p>
      <div class="sec-form">
        ${secondaryField("rel-pv", "提示词版本", `<select id="rel-pv" onchange="updateReleaseEligibility()">${pvOpts || '<option value="">暂无提示词版本</option>'}</select>`)}
        ${secondaryField("rel-rep", "验收报告", `<select id="rel-rep" onchange="updateReleaseEligibility()">${repOpts}</select>`)}
      </div>
      <p class="sec-note small" role="status" id="release-note">${archived ? "项目已归档，使用记录仅供查看。" :
        !ps.prompts.length ? "请先创建提示词版本。" : "正式采用需选择同一版本的合格报告。不选报告时只能试用。"}</p>
      <div class="sec-actions"><button id="rel-active" disabled onclick="release('active',this)">正式采用</button>
        <button class="ghost" id="rel-trial" ${archived || !ps.prompts.length ? 'disabled' : ''} onclick="release('trial',this)">另存试用</button></div>
    </section>
    <section class="card sec-card">
      <div class="sec-card-head">${secondaryHeading("发布历史与回滚")}${pill(`共 ${rel.history.length} 条`)}</div>
      <p class="muted small">仅可回滚到仍通过核验的历史正式版本；恢复提示词和模型配置后会生成新的正式记录。</p>
      ${hist ? `<table id="release-history" class="sec-table" aria-label="发布历史">
        <thead><tr><th scope="col">提示词版本</th><th scope="col">状态</th><th scope="col">记录时间</th><th scope="col">操作</th></tr></thead>
        <tbody>${hist}</tbody></table>` : `<div id="release-history">${secondaryEmpty("尚无发布记录", "试用和正式采用后会保留历史。")}</div>`}
    </section>
  </section>
  <section class="card sec-card">
    ${secondaryHeading("使用反馈")}
    <p class="muted small">反馈先进入待核验池。人工核验后才可能成为练习案例，不会自动视为标准答案。</p>
    <div class="sec-form">
      ${secondaryField("fb-rel", "针对发布 ID", `<input id="fb-rel" class="sec-mono" value="${esc(current?.id || '')}">`)}
      ${secondaryField("fb-adopt", "采用状态", `<select id="fb-adopt"><option value="direct">直接采用</option>
        <option value="minor_edit">轻微修改</option><option value="major_edit">实质修改</option>
        <option value="abandoned">放弃</option></select>`)}
      <div class="sec-field sec-wide"><label for="fb-reason">原因</label><input id="fb-reason"></div>
    </div>
    <div class="sec-actions"><button onclick="sendFeedback()">提交反馈</button></div>
    ${fbRows ? secondaryTable("使用反馈", ["采用", "原因", "状态", "时间"], fbRows)
      : secondaryEmpty("暂无反馈", "使用后可以回来记录实际效果。")}
  </section>`;
};
function updateReleaseEligibility() {
  const panel = document.getElementById("release-panel");
  if (!panel || panel.dataset.archived === "true" || panel.getAttribute("aria-busy") === "true") return;
  const version = document.getElementById("rel-pv").value;
  const option = document.getElementById("rel-rep").selectedOptions[0];
  const mismatch = !!option?.value && option.dataset.candidate !== version;
  const eligible = !mismatch && !!version && option?.dataset.eligible === "true";
  document.getElementById("rel-active").disabled = !eligible;
  document.getElementById("rel-trial").disabled = mismatch || !version;
  document.getElementById("release-note").textContent = !version ? "请先创建提示词版本。" :
    mismatch ? "所选版本与报告不匹配。请选择报告对应的提示词版本，或取消绑定报告后试用。" :
    !eligible ? "缺少该版本的合格报告，目前只能试用。" :
    panel.dataset.version === version && panel.dataset.report === option.value
      ? "已在使用该版本和报告。再次确认不会新增发布记录。"
      : "报告与提示词版本匹配，正式采用时将再次核验。";
}

// Keep only IDs and a random request key in this tab until the result is confirmed.
// No prompt, model connection, evaluation content or feedback is stored here.
const pendingReleases = new Set(), releaseKeys = new Map();
function releaseIntent(path, payload) {
  const slot = "release-intent:" + JSON.stringify([path, payload]);
  let key = releaseKeys.get(slot);
  try { key ||= sessionStorage.getItem(slot); } catch (_) { /* memory fallback */ }
  if (!key) key = "release-" + crypto.getRandomValues(new Uint32Array(4)).join("-");
  releaseKeys.set(slot, key);
  try { sessionStorage.setItem(slot, key); } catch (_) { /* memory fallback */ }
  return {key, clear() {
    releaseKeys.delete(slot);
    try { sessionStorage.removeItem(slot); } catch (_) { /* memory fallback */ }
  }};
}
async function release(mode, button) {
  const panel = document.getElementById("release-panel");
  if (!panel || !button || button.disabled || !panel.contains(button)) return;
  const {project:pid, current, revision, label:from} = panel.dataset;
  const live = () => panel.isConnected && state.pid === pid && location.hash === `#/proj/${pid}/usage`;
  if (!live() || pendingReleases.has(pid) || panel.dataset.archived === "true") return;
  const rollback = mode === "rollback", trial = mode === "trial";
  const option = panel.querySelector("#rel-pv").selectedOptions[0];
  const version = rollback ? button.dataset.version : option?.value;
  const report = rollback ? button.dataset.report : panel.querySelector("#rel-rep").value;
  const to = rollback ? button.dataset.label : option?.textContent;
  if (!version || (!trial && !report)) return;
  const path = rollback ? `/releases/${current}/rollback` : `/projects/${pid}/releases`;
  const payload = rollback ? {target_release_id:button.dataset.rollback} : {
    prompt_version_id:version, report_ref:report, mode,
    expected_current_release_id:current, expected_revision:Number(revision)};
  const controls = [...panel.querySelectorAll("button:enabled, select:enabled")];
  pendingReleases.add(pid);
  document.getElementById("toast")?.classList.add("hidden");
  panel.setAttribute("aria-busy", "true");
  controls.forEach(control => control.disabled = true);
  let intent, written = false;
  try {
    if (rollback || (!trial && (panel.dataset.version !== version || panel.dataset.report !== report))) {
      const ok = await uiConfirm({tone:"warn", title:rollback ? "确认回滚" : "确认正式采用", opener:button, current:live,
        okText:rollback ? "确认回滚" : "确认采用",
        message:`当前：${from}\n目标：${to}\n目标报告：${report}\n将切换正式使用的提示词与模型配置，保留原记录。`});
      if (!ok || !live()) return;
    }
    intent = releaseIntent(path, payload);
    const saved = await api("POST", path, payload, {"Idempotency-Key":intent.key});
    written = true;
    const snapshot = await api("GET", `/projects/${pid}/releases`);
    const actual = trial ? snapshot.history.find(row => row.id === saved.id && row.status === "trial") : snapshot.current;
    if (!actual || actual.id !== saved.id || actual.prompt_version_id !== version || actual.report_ref !== report) {
      throw new Error("当前记录与提交结果不一致，请刷新查看最新使用版本。");
    }
    intent.clear();
    if (!live()) return;
    const note = saved.idempotent ? (trial ? "已核对试用记录，没有重复发布。" : `已核对：正在使用${to}，没有重复发布。`) :
      trial ? "已保存试用，不会切换正式版本。" : rollback ? `已回滚到${to}。` : `已正式采用${to}。`;
    await route();
    if (state.pid === pid && location.hash === `#/proj/${pid}/usage`) toast(note);
  } catch (error) {
    const rejected = !written && error.body?.code && error.body.code !== "INTERNAL";
    if (rejected) intent?.clear();
    if (!live()) return;
    const note = rejected ? errText(error) : "尚未确认操作结果。请刷新核对，或按原选择重试，不会重复发布。";
    if (rejected) {
      try { await route(); } catch (_) { /* keep the original server rejection visible */ }
    }
    if (state.pid !== pid || location.hash !== `#/proj/${pid}/usage`) return;
    const status = document.getElementById("release-note");
    if (status) status.textContent = note;
    toast(note, true);
  } finally {
    pendingReleases.delete(pid);
    if (live()) {
      controls.forEach(control => control.disabled = false);
      panel.removeAttribute("aria-busy");
      button.focus();
    }
  }
}
async function sendFeedback() {
  try {
    await api("POST", `/releases/${document.getElementById("fb-rel").value}/feedback`, {
      adoption: document.getElementById("fb-adopt").value,
      reason: document.getElementById("fb-reason").value });
    toast("反馈已记录（进入待核验池）");
    route();
  } catch (e) { toast(errText(e), true); }
}

/* ---------------- 模型设置（项目内外均可用，§4.1） ---------------- */
async function settingsHtml() {
  const [conns, prices] = await Promise.all([
    api("GET", "/settings/connections"), api("GET", "/settings/prices")]);
  const rows = conns.connections.map(c => `
    <tr><td class="small">${esc(c.id)}</td><td>${esc(c.name)}</td>
    <td>${pill(c.provider, c.provider === "mock" ? "warn" : "brand")}</td>
    <td class="small">${esc(c.model || "-")}</td>
    <td class="small">${c.api_key ? pill("密钥已配置", "ok") : pill("无密钥", "")}</td>
    <td><button class="ghost" data-connection-id="${esc(c.id)}" onclick="testConn(this.dataset.connectionId)">测试</button></td></tr>`).join("");
  return `
  <div class="detail-stack detail-settings">
    <section class="card detail-group">
      <h2>已配置连接</h2>
      <table>
        <thead><tr><th>连接 ID</th><th>名称</th><th>类型</th><th>默认模型</th><th>密钥状态</th><th>操作</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="6">还没有配置模型连接。</td></tr>'}</tbody>
      </table>
      <p class="muted small">内置模拟供应商支持离线演示，不产生模型费用。真实使用时请添加 OpenAI 兼容连接。</p>
    </section>
    <section class="card detail-group">
      <h2>新增模型连接</h2>
      <div class="detail-pair">
        <div><label for="cn-name">名称</label><input id="cn-name" placeholder="例如：智谱 GLM"></div>
        <div><label for="cn-provider">类型</label><select id="cn-provider">
          <option value="openai_compat">openai_compat</option>
          <option value="mock">mock</option></select></div>
        <div><label for="cn-url">Base URL</label><input id="cn-url" placeholder="https://open.bigmodel.cn/api/paas/v4"></div>
        <div><label for="cn-model">模型名</label><input id="cn-model" placeholder="glm-4-flash"></div>
      </div>
      <div><label for="cn-key">API Key</label>
        <input id="cn-key" type="password" autocomplete="off" placeholder="只写不显示" aria-describedby="key-privacy">
      </div>
      <div class="detail-bar">
        <p class="muted small" id="key-privacy">密钥只保存在本机数据库，导出与日志不含密钥。</p>
        <button onclick="addConn()">保存连接</button>
      </div>
    </section>
    <section class="card detail-group">
      <h2 id="prices-heading">价格表</h2>
      <textarea id="price-json" aria-labelledby="prices-heading" aria-describedby="price-help" spellcheck="false">${esc(JSON.stringify(prices.prices, null, 2))}</textarea>
      <div class="detail-bar">
        <div class="small muted" id="price-help">按金额设预算上限时，每个在用模型都需要已核实的单价。
          <details><summary>查看 JSON 格式示例</summary><code>{"模型名": {"in_per_1k": 0.001, "out_per_1k": 0.002, "currency": "CNY"}}</code></details>
        </div>
        <button class="ghost" onclick="savePrices()">保存价格表</button>
      </div>
    </section>
  </div>`;
}
async function pageSettingsGlobal() {
  const current = pageGuard();
  const settings = await settingsHtml();
  if (!current()) return;
  setMain(`<header class="detail-bar settings-head"><h1>模型设置</h1>
    <a href="#/projects">← 返回项目列表</a></header>` + settings);
}
PAGES.settings = async (p) => settingsHtml();
async function addConn() {
  const current = pageGuard();
  try {
    await api("PUT", "/settings/connections", {
      name: document.getElementById("cn-name").value,
      provider: document.getElementById("cn-provider").value,
      base_url: document.getElementById("cn-url").value,
      model: document.getElementById("cn-model").value,
      api_key: document.getElementById("cn-key").value });
    if (!current()) return;
    toast("连接已保存");
    route();
  } catch (e) { if (current()) toast(errText(e), true); }
}
async function testConn(cid) {
  const current = pageGuard();
  try {
    const r = await api("POST", `/settings/connections/${cid}/test`);
    if (current()) toast(r.ok ? `连接正常，样例输出：${r.sample}` : `连接失败：${r.error}`, !r.ok);
  } catch (e) { if (current()) toast(errText(e), true); }
}
async function savePrices() {
  const current = pageGuard();
  try {
    const prices = JSON.parse(document.getElementById("price-json").value);
    await api("PUT", "/settings/prices", prices);
    if (current()) toast("价格表已保存");
  } catch (e) {
    if (current()) toast(e instanceof SyntaxError ? "JSON 解析失败：" + e.message : errText(e), true);
  }
}

/* ---------------- 启动 ---------------- */
window.addEventListener("hashchange", route);
route();
