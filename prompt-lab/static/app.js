/* 提示词优化实验室 · 单机版 前端逻辑（无框架，无构建） */
"use strict";

var $app = document.getElementById("app");
var USABLE = [
  ["usable", "能直接用"],
  ["minor", "改改能用"],
  ["unusable", "不能用"],
  ["unknown", "说不上来"]
];
var PREF = [
  ["a", "甲更好"],
  ["b", "乙更好"],
  ["tie", "差不多"],
  ["unknown", "说不清"]
];
var RUN_STATE_LABEL = {
  ready: "还没开始",
  generating_base: "正在生成原版的输出…",
  rating_base: "等你评价原版的输出",
  candidate_ready: "新版已生成，等你确认",
  generating_candidate: "正在生成新版的输出…",
  comparing: "等你逐份盲评比较",
  done: "已完成",
  paused_cap: "到了上限，已暂停",
  paused_unknown: "结果待核对，已暂停",
  stopping: "正在停止…",
  stopped: "已停止",
  failed: "出错了"
};
var ORIGIN_LABEL = { import: "最初贴入", improve: "优化生成", manual: "手动新建" };

/* ---------- 基础工具 ---------- */

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function api(path, opts) {
  opts = opts || {};
  var init = { method: opts.method || "GET", headers: {} };
  if (opts.body !== undefined) {
    init.method = opts.method || "POST";
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  var res;
  try {
    res = await fetch(path, init);
  } catch (e) {
    throw new Error("连不上本机服务。请确认「启动」的黑窗口还开着。");
  }
  var data = null;
  try { data = await res.json(); } catch (e) { /* 忽略 */ }
  if (!res.ok || (data && data.ok === false)) {
    if (res.status === 409 && data && data.retry_of && opts.body && !opts.body.retry_of) {
      if (!window.confirm(data.message)) throw new Error("已取消，未重新发送。");
      var authorized = Object.assign({}, opts.body, { retry_of: data.retry_of, confirmed_possible_duplicate: true });
      return api(path, Object.assign({}, opts, { body: authorized }));
    }
    throw new Error((data && data.message) || ("请求失败（" + res.status + "）"));
  }
  return data;
}

var toastTimer = null;
function toast(msg) {
  var t = document.getElementById("toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(function () { t.classList.add("hidden"); }, 3600);
}

/* 防重复点击：同名的动作在完成前只允许触发一次 */
function once(key, fn) {
  if (window["_busy_" + key]) return Promise.resolve();
  window["_busy_" + key] = true;
  var done = function () { window["_busy_" + key] = false; };
  var p;
  try {
    p = fn();
  } catch (e) { done(); throw e; }
  if (p && typeof p.then === "function") return p.then(function (value) {
    done();
    return value;
  }, function (e) { done(); toast(e.message); });
  done();
  return p;
}

function setNav(name) {
  var links = document.querySelectorAll("#nav a");
  for (var i = 0; i < links.length; i++) {
    var active = links[i].getAttribute("data-nav") === name;
    links[i].classList.toggle("active", active);
    if (active) links[i].setAttribute("aria-current", "page");
    else links[i].removeAttribute("aria-current");
  }
}

function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(function () { toast("已复制。"); },
      function () { toast("复制失败，请手动选择复制。"); });
  } else {
    var ta = document.createElement("textarea");
    ta.value = text; document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); toast("已复制。"); } catch (e) { toast("复制失败，请手动复制。"); }
    document.body.removeChild(ta);
  }
}

function fmtCost(v) {
  if (v == null) return "—";
  if (v < 0.01) return "不足 1 分钱";
  return "约 " + (Math.round(v * 100) / 100) + " 元";
}

/* ---------- 路由 ---------- */

var pollTimer = null;
function stopPoll() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }

async function route() {
  stopPoll();
  var hash = location.hash || "#/";
  var seg = hash.slice(2).split("/"); // 去掉 "#/"
  setNav(seg[0] === "prompt" ? "home" : seg[0] || "home");
  try {
    if (hash === "#/" || hash === "#") return await viewHome();
    if (seg[0] === "new") return await viewNew();
    if (seg[0] === "prompt" && seg[1]) return await viewPrompt(parseInt(seg[1], 10));
    if (seg[0] === "run" && seg[1]) return await viewRun(parseInt(seg[1], 10));
    if (seg[0] === "use") return await viewUse(seg[1]);
    if (seg[0] === "exams") return await viewExams();
    if (seg[0] === "ledger") return await viewLedger();
    if (seg[0] === "settings") return await viewSettings();
    return await viewHome();
  } catch (e) {
    $app.innerHTML = '<div class="banner warn">' + esc(e.message) +
      ' <a href="#/">回首页</a></div>';
  }
}
window.addEventListener("hashchange", function () {
  window.scrollTo(0, 0);
  route();
});
// A previous page's receipt should not cover or describe the newly selected task.
document.getElementById("nav").addEventListener("click", function () {
  clearTimeout(toastTimer);
  document.getElementById("toast").classList.add("hidden");
});

/* ---------- 首页 ---------- */

async function viewHome() {
  var state = await api("/api/state");
  var data = await api("/api/prompts");
  var html = "<h1>我的提示词</h1>";
  if (!state.configured) {
    html += '<div class="banner">第一次用？先去 <a href="#/settings">设置</a> 里填好 AI 接口地址、密钥和模型名（约 1 分钟），再回来点「新建优化」。</div>';
  }
  html += '<div class="btn-row" style="margin-bottom:16px"><a class="btn primary big" href="#/new">＋ 新建优化</a>' +
    '<span class="muted small">把你在用的提示词贴进来，贴几个真实例子，看它哪里不行，改好给你对比。</span></div>';
  if (!data.prompts.length) {
    html += '<div class="empty"><div class="big">这里还是空的</div>' +
      '点上面「新建优化」：贴一条你在用的提示词，再贴 2—3 个真实任务的输入，就能看到第一轮对比。</div>';
    $app.innerHTML = html;
    return;
  }
  for (var i = 0; i < data.prompts.length; i++) {
    var p = data.prompts[i];
    var tags = "";
    if (p.official_v != null) tags += '<span class="badge official">使用中 v' + p.official_v + "（未独立验证）</span>";
    if (p.trial_v != null) tags += '<span class="badge trial">试用 v' + p.trial_v + "（未独立验证）</span>";
    if (!tags) tags = '<span class="badge gray">还没有正式版或试用版</span>';
    var todo = "";
    if (p.pending_runs && p.pending_runs.length) {
      todo = "有 " + p.pending_runs.length + " 轮优化没走完（" +
        (RUN_STATE_LABEL[p.pending_runs[0].state] || p.pending_runs[0].state) + "）";
    } else if (p.trial_v != null && !p.exams_done) {
      todo = "试用版还没考过试，攒够新例子就可以「考个试」";
    }
    html += '<div class="list-item"><div class="title">' + esc(p.name) + tags + "</div>" +
      '<div class="meta">例子 ' + p.cases + " 条 · 日常用过 " + p.usage + " 次</div>" +
      (todo ? '<div class="meta" style="color:var(--warn)">' + esc(todo) + "</div>" : "") +
      '<div class="btn-row"><a class="btn" href="#/prompt/' + p.id + '">打开</a>' +
      '<a class="btn" href="#/use/' + p.id + '">用一用</a></div></div>';
  }
  $app.innerHTML = html;
}

/* ---------- 新建优化 ---------- */

function exampleBlocks(n, offset) {
  var html = "";
  for (var i = 0; i < n; i++) {
    var number = (offset || 0) + i + 1;
    html += '<div class="example">' +
      '<label class="field"><span>例子 <span class="example-number">' + number + '</span>（真实任务的完整输入）</span>' +
      '<textarea name="ex-in" placeholder="把一条真实任务的输入原样贴到这里"></textarea></label>' +
      '<label class="field"><span class="hint">可选：如果有参考答案或核对材料，贴到下面，将来判断时用得上。</span>' +
      '<textarea name="ex-ref" placeholder="参考材料（可留空）"></textarea></label>' +
      '<button class="btn danger" type="button" aria-label="删除例子 ' + number + '" onclick="removeExample(this)">删除</button></div>';
  }
  return html;
}
window.removeExample = function (el) {
  var field = el.closest(".example");
  if (!field) return;
  var sibling = field.nextElementSibling || field.previousElementSibling;
  field.remove();
  // Only update the captions, never rebuild or reorder the remaining inputs.
  document.querySelectorAll("#examples .example").forEach(function (item, index) {
    item.querySelector(".example-number").textContent = index + 1;
    item.querySelector("button").setAttribute("aria-label", "删除例子 " + (index + 1));
  });
  (sibling ? sibling.querySelector("textarea") : document.getElementById("add-example")).focus();
};
window.addExample = function () {
  var box = document.getElementById("examples");
  var count = box.querySelectorAll("textarea[name=ex-in]").length;
  if (count >= 8) { toast("探索比较 2—8 个例子就够，多了白花钱。"); return; }
  box.insertAdjacentHTML("beforeend", exampleBlocks(1, count));
  box.lastElementChild.querySelector("textarea").focus();
};

async function viewNew() {
  var state = await api("/api/state");
  $app.innerHTML =
    "<h1>新建优化</h1>" +
    '<p class="sub">四步：贴提示词 → 贴几个真实例子 → 指出问题 → 比一比。实际费用取决于模型和用量，可在设置中调整上限。</p>' +
    (state.configured ? "" :
      '<div class="banner warn">还没配置 AI 接口，这份表单填完也跑不起来。建议先去 <a href="#/settings">设置</a> 填好接口地址、密钥和模型名。</div>') +
    '<div class="card">' +
    '<label class="field"><span>给它起个名字</span>' +
    '<input type="text" id="np-name" placeholder="给它起个好认的名字，随你取" maxlength="50"></label>' +
    '<label class="field"><span>你现在在用的提示词（原样贴进来，不用整理）</span>' +
    '<textarea id="np-content" style="min-height:160px" placeholder="把你反复在用的那条提示词，原样复制到这里。"></textarea>' +
    '<div class="hint">如果你的提示词里写了 {输入} 两个花括号占位，系统会把每个例子替换到那个位置；没写也没关系，例子会自动附在提示词后面。</div></label>' +
    '<div class="field-label">贴 2—8 个真实例子（每个例子就是一次真实任务的输入）</div>' +
    '<div id="examples">' + exampleBlocks(3) + "</div>" +
    '<div class="btn-row"><button id="add-example" class="btn" onclick="addExample()">＋ 再加一个例子</button></div>' +
    '<div class="btn-row" style="margin-top:20px">' +
    '<button class="btn primary big" onclick="submitNew()">创建并开始：先看看现在的水平</button>' +
    '<span class="muted small">下一步会先给每个例子生成一次输出，让你看清现状。</span></div>' +
    "</div>";
}
window.submitNew = function () {
  return once("new", async function () {
    var name = document.getElementById("np-name").value.trim() || "未命名提示词";
    var content = document.getElementById("np-content").value.trim();
    if (!content) { toast("先把你在用的提示词贴进来。"); return; }
    var ins = document.querySelectorAll("textarea[name=ex-in]");
    var refs = document.querySelectorAll("textarea[name=ex-ref]");
    var cases = [];
    for (var i = 0; i < ins.length; i++) {
      var t = ins[i].value.trim();
      if (t) cases.push({ input: t, reference: refs[i] ? refs[i].value.trim() : "" });
    }
    if (cases.length < 2) { toast("至少贴 2 个例子，才能看出问题是不是反复出现。"); return; }
    var p = await api("/api/prompts", { body: { name: name, content: content } });
    await api("/api/prompts/" + p.prompt_id + "/cases", { body: { cases: cases } });
    var detail = await api("/api/prompts/" + p.prompt_id);
    var ids = detail.cases.map(function (c) { return c.id; }).reverse().slice(0, cases.length);
    var r;
    try {
      r = await api("/api/runs", { body: {
        prompt_id: p.prompt_id, kind: "explore",
        base_version_id: p.version_id, case_ids: ids } });
    } catch (e2) {
      toast(e2.message + "（提示词和例子已保存，可到「我的提示词」里继续）");
      location.hash = "#/prompt/" + p.prompt_id;
      return;
    }
    try { await api("/api/runs/" + r.run_id + "/step/base", { body: {} }); } catch (e3) { /* 留在就绪页显示原因 */ }
    location.hash = "#/run/" + r.run_id;
  });
};

/* ---------- 运行页（探索与考试共用） ---------- */

function progressBar(done, total) {
  var pct = total ? Math.round(done / total * 100) : 0;
  return '<div class="progress-bar"><div style="width:' + pct + '%"></div></div>' +
    '<div class="muted small">已完成 ' + done + " / " + total + "</div>";
}

async function viewRun(runId) {
  var data = await api("/api/runs/" + runId);
  if (location.hash !== "#/run/" + runId) return;
  stopPoll();
  renderRun(runId, data);
}

function renderRun(runId, data) {
  var run = data.run;
  var kindLabel = run.kind === "validate" ? "考个试" : "探索比较";
  var head = "<h1>" + kindLabel + " <span class=\"badge gray\">" +
    (RUN_STATE_LABEL[run.state] || run.state) + "</span></h1>" +
    '<p class="sub"><a href="#/prompt/' + run.prompt_id + '">← 回到这条提示词</a></p>';
  var body = "";
  var st = run.state;

  if (st === "ready") {
    var n = JSON.parse(run.case_ids || "[]").length;
    var est = run.kind === "validate" ? n * 2 : n;
    body = '<div class="card"><p>准备就绪。接下来会调用 AI 给每条例子生成输出' +
      (run.kind === "validate" ? "（原版和新版各一遍）" : "") +
      "，预计约 " + est + " 次调用，上限是 " +
      (run.cap_type === "money" ? ("约 " + run.cap_value + " 元") : (run.cap_value + " 次")) +
      "，到上限会自动停。</p>" +
      (run.kind === "explore" ? '<p class="hint">如继续改写并对比，完整一轮预计 ' + (n * 2 + 1) + " 次（不含重试）。</p>" : "") +
      '<div class="btn-row"><button class="btn primary big" onclick="startBase(' + runId + ')">' +
      (run.kind === "validate" ? "开始考试" : "开始生成") + "</button></div></div>";
  } else if (st === "generating_base" || st === "generating_candidate" || st === "stopping") {
    var showingBase = st === "generating_base" || (st === "stopping" && data.base_done < data.cases_total);
    var done = showingBase ? data.base_done : (data.cand_done || 0);
    body = '<div class="card"><div id="run-progress" role="status">' + progressBar(done, data.cases_total) + "</div>" +
      '<p class="muted small">关掉这个页面没关系，后台会继续；回来刷新就能看到。</p>' +
      '<div class="btn-row"><button class="btn" ' + (st === "stopping" ? "disabled " : "") +
      'onclick="stopRun(' + runId + ')">停止新的调用</button>' +
      '<span class="muted small">已发出的调用会照常计费结算。</span></div></div>';
    var polling = false;
    var timer = pollTimer = setInterval(async function () {
      if (polling) return;
      polling = true;
      try {
        var d2 = await api("/api/runs/" + runId);
        if (timer !== pollTimer || location.hash !== "#/run/" + runId) return;
        if (d2.run.state !== st) { stopPoll(); renderRun(runId, d2); return; }
        var count = showingBase ? d2.base_done : (d2.cand_done || 0);
        document.getElementById("run-progress").innerHTML = progressBar(count, d2.cases_total);
      } catch (e) { /* 下轮再试 */ }
      finally { polling = false; }
    }, 2000);
  } else if (st === "rating_base" && run.kind === "explore") {
    pollTimer = null;
    return renderRating(runId);
  } else if (st === "candidate_ready") {
    return renderCandidate(runId);
  } else if (st === "comparing") {
    return renderCompare(runId);
  } else if (st === "done") {
    return renderVerdict(runId);
  } else if (st === "paused_unknown") {
    var side = run.paused_version === run.candidate_version_id ? "candidate" : "base";
    body = '<div class="card"><p>' + esc(run.error) + "</p>" +
      '<p class="muted small">跳过后，这条结果仍记为未知，不会重发。剩余样本将继续调用模型，可能产生新费用。</p>' +
      '<div class="btn-row"><a class="btn" href="#/ledger">查看调用记录</a>' +
      '<button class="btn" onclick="skipUnknown(' + runId + ', ' + run.paused_output + ', &quot;' + side +
      '&quot;)">跳过这条，继续剩余样本</button></div></div>';
  } else if (st === "paused_cap" || st === "failed" || st === "stopped") {
    var capBtn = st === "paused_cap"
      ? '<button class="btn primary" onclick="raiseCapAndResume(' + runId + ',' + Number(run.cap_value) +
        ',' + (run.cap_type === "requests") + ')">提高上限并继续</button>'
      : "";
    var retryLabel = st === "failed" ? "重试" : "继续（上限没变）";
    var goSettings = st === "failed" ? '<a class="btn" href="#/settings">去设置检查接口</a>' :
      st === "paused_cap" && run.cap_type === "money" ? '<a class="btn" href="#/settings">去设置核对单价</a>' : "";
    body = '<div class="card"><p>' + esc(run.error || "已停止。") + "</p>" +
      '<div class="btn-row">' + capBtn +
      (st === "paused_cap" && run.cap_type === "requests" ? '<span class="hint">本轮上限单独设置。已完成的结果会保留。</span>' :
        '<button class="btn" onclick="resumeRun(' + runId + ')">' + retryLabel + "</button>") +
      goSettings + "</div></div>";
  } else {
    body = '<div class="card"><p class="muted">' + (RUN_STATE_LABEL[st] || st) + "</p></div>";
  }
  $app.innerHTML = head + body;
}

window.skipUnknown = function (runId, outputId, side) {
  return once("skip-unknown", async function () {
    try {
      await api("/api/runs/" + runId + "/step/" + side, { body: { skip_unknown: outputId } });
      viewRun(runId);
    } catch (e) { toast(e.message); }
  });
};
window.startBase = function (runId) {
  return once("sbase", async function () {
  try {
    await api("/api/runs/" + runId + "/step/base", { body: {} });
    viewRun(runId);
  } catch (e) { toast(e.message); }
  });
};
window.stopRun = async function (runId) {
  try { var r = await api("/api/runs/" + runId + "/stop", { body: {} }); toast(r.message); }
  catch (e) { toast(e.message); }
};
window.raiseCapAndResume = async function (runId, cap, requests) {
  try {
    var v = window.prompt("本轮上限为 " + cap + (requests ? " 次" : " 元") +
      "。输入新上限，确认后将继续调用，可能产生费用。");
    if (v == null) return;
    var n = Number(v);
    if (!Number.isFinite(n) || n <= cap || (requests && !Number.isInteger(n))) {
      toast("请填写比当前上限更大的" + (requests ? "整数次数。" : "金额。")); return;
    }
    await api("/api/runs/" + runId + "/cap", { body: { cap_value: n } });
    toast("本轮上限已调整，正在继续。");
    await resumeRun(runId);
  } catch (e) { toast(e.message); }
};
window.resumeRun = async function (runId) {
  try {
    var d = await api("/api/runs/" + runId);
    var run = d.run;
    var baseNeed = d.base_done < d.cases_total;
    if (baseNeed) {
      await api("/api/runs/" + runId + "/step/base", { body: {} });
    } else if (run.candidate_version_id && (d.cand_done == null || d.cand_done < d.cases_total)) {
      await api("/api/runs/" + runId + "/step/candidate", { body: {} });
    } else {
      // The last result can settle just before stop or restart. Finish the stage without re-sending.
      await api("/api/runs/" + runId + "/step/" + (run.candidate_version_id ? "candidate" : "base"),
        { body: {} });
    }
    viewRun(runId);
  } catch (e) { toast(e.message); }
};

/* ----- 评价原版输出 ----- */

async function renderRating(runId) {
  var d = await api("/api/runs/" + runId + "/outputs");
  var outs = d.outputs;
  var html = "<h1>先看看现在的水平</h1>" +
    '<p class="sub">下面是「你现在的提示词」给每个例子生成的输出。逐份判断：<b>能直接用吗？</b>如果不行，顺手写一句最要紧的问题。</p>';
  for (var i = 0; i < outs.length; i++) {
    var o = outs[i];
    html += '<div class="card" data-oid="' + o.id + '">' +
      '<details' + (o.status !== "ok" ? "" : "") + ' open><summary class="field-label">例子 ' + (i + 1) +
      "（点开/收起输入）</summary>" +
      '<div class="output-box compact">' + esc(o.input_text) + "</div></details>";
    if (o.status !== "ok") {
      html += '<p class="small" style="color:var(--bad)">这条没生成出来：' + esc(o.error || "未知原因") + "。不影响其他条，先评其他的。</p></div>";
      continue;
    }
    html += '<div class="field-label mt">AI 的输出：</div><div class="output-box">' + esc(o.content) + "</div>" +
      '<div class="field-label mt">这份能直接用吗？</div><div class="opt-row" data-role="usable">';
    for (var j = 0; j < USABLE.length; j++) {
      html += '<button class="opt" aria-pressed="false" onclick="pickOpt(this)" data-v="' + USABLE[j][0] + '">' + USABLE[j][1] + "</button>";
    }
    html += "</div>" +
      '<label class="field mt"><span class="muted small">最要紧的问题（可留空，一句话就够）</span>' +
      '<input type="text" data-role="note" placeholder="例如：把学生写对的答案判成了错的"></label>' +
      "</div>";
  }
  html += '<div class="card"><div class="btn-row"><button class="btn primary big" onclick="submitRatings(' + runId + ')">评完了，下一步：改一版试试</button></div>' +
    '<div class="hint mt">每份都要选一个（可以选「说不上来」）。下一步只需 1 次调用，让 AI 针对你指出的问题改出一版新提示词，改完你还能手动再改。</div></div>';
  $app.innerHTML = html;
}
window.pickOpt = function (btn) {
  var row = btn.closest(".opt-row");
  var btns = row.querySelectorAll(".opt");
  for (var i = 0; i < btns.length; i++) {
    btns[i].classList.toggle("sel", btns[i] === btn);
    btns[i].setAttribute("aria-pressed", String(btns[i] === btn));
  }
};
window.submitRatings = async function (runId) {
  var cards = document.querySelectorAll(".card[data-oid]");
  var ratings = [];
  var skipped = 0;
  for (var i = 0; i < cards.length; i++) {
    var c = cards[i];
    var sel = c.querySelector(".opt-row .opt.sel");
    if (!c.querySelector(".opt-row")) { skipped++; continue; } // 生成失败的输出不用评
    if (!sel) { toast("还有一份没选「能不能用」（可以选「说不上来」）。"); return; }
    var note = c.querySelector("input[data-role=note]");
    ratings.push({ output_id: parseInt(c.getAttribute("data-oid"), 10),
      usable: sel.getAttribute("data-v"),
      problem_note: note ? note.value.trim() : "" });
  }
  if (!ratings.length) {
    toast("这一轮没有生成成功的输出，没法继续改写。请回提示词页检查接口后重新开始一轮。");
    return;
  }
  await api("/api/runs/" + runId + "/ratings", { body: { ratings: ratings } });
  if (skipped) toast("有 " + skipped + " 条没生成成功，已跳过，不影响其余的。");
  renderImprove(runId);
};

/* ----- 问题汇总与生成改进版 ----- */

async function renderImprove(runId) {
  var d = await api("/api/runs/" + runId + "/outputs");
  var notes = [];
  for (var i = 0; i < d.outputs.length; i++) {
    var o = d.outputs[i];
    if (o.problem_note) notes.push(o.problem_note);
  }
  var prefill = Array.from(new Set(notes)).join("；");
  $app.innerHTML = "<h1>这一轮最想解决什么？</h1>" +
    '<p class="sub">把你指出的摆放在一起，你来概括一两句。AI 会据此改出一版新提示词。</p>' +
    '<div class="card">' +
    '<label class="field"><span>你最想解决的问题（一两句话）</span>' +
    '<textarea id="imp-problem" style="min-height:70px">' + esc(prefill) + "</textarea></label>" +
    '<div class="btn-row"><button class="btn primary big" onclick="doImprove(' + runId + ')">生成改进版（约 1 次调用）</button></div>' +
    "</div>";
}
window.doImprove = async function (runId) {
  var problem = document.getElementById("imp-problem").value.trim();
  if (!problem) { toast("先写一两句你最想解决的问题。"); return; }
  $app.innerHTML = '<div class="card"><p>正在生成改进版…（约十几秒）</p></div>';
  try {
    await api("/api/runs/" + runId + "/improve", { body: { problem_summary: problem } });
    if (location.hash === "#/run/" + runId) renderCandidate(runId);
  } catch (e) {
    if (location.hash !== "#/run/" + runId) return;
    toast(e.message);
    await renderImprove(runId);
    var field = document.getElementById("imp-problem");
    if (field) field.value = problem;
  }
};

/* ----- 确认新版本 ----- */

async function renderCandidate(runId) {
  var d = await api("/api/runs/" + runId);
  var run = d.run;
  var v = await api("/api/prompts/" + run.prompt_id + "/versions/" + run.candidate_version_id);
  var note = v.version.note || "";
  $app.innerHTML = "<h1>新版本出来了，先过目</h1>" +
    '<p class="sub">下面是 AI 改出的新提示词。<b>你可以直接改它</b>，改完再比。改动说明可能不完整，请以新提示词为准。</p>' +
    (note ? '<div class="prompt-box" style="margin-bottom:12px">' + esc(note) + "</div>" : "") +
    '<div class="card">' +
    '<label class="field"><span>新提示词（可编辑）</span>' +
    '<textarea id="cand-content" style="min-height:220px">' + esc(v.version.content) + "</textarea></label>" +
    '<div class="btn-row"><button class="btn primary big" onclick="confirmCandidate(' + runId + ')">就用这版，开始比一比</button>' +
    '<a class="btn" href="#/prompt/' + run.prompt_id + '">先不要了</a>' +
    '<span class="muted small">接下来会给同样几个例子生成新版的输出，然后左右打乱让你盲评。</span></div>' +
    "</div>";
}
window.confirmCandidate = function (runId) {
  return once("cand", async function () {
  var content = document.getElementById("cand-content").value.trim();
  if (!content) { toast("新提示词内容不能为空。"); return; }
  try {
    await api("/api/runs/" + runId + "/candidate", { body: { content: content } });
    await api("/api/runs/" + runId + "/step/candidate", { body: {} });
    viewRun(runId);
  } catch (e) { toast(e.message); }
  });
};

/* ----- 盲评比较 ----- */

async function renderCompare(runId) {
  var d = await api("/api/runs/" + runId + "/pairs");
  if (!d.pairs.length) {
    $app.innerHTML = '<div class="banner warn">这轮没有可比较的成品（生成失败太多）。<a href="#/prompt/' +
      (await api("/api/runs/" + runId)).run.prompt_id + '">回去看看</a></div>';
    return;
  }
  var firstUndone = 0;
  for (var i = 0; i < d.pairs.length; i++) {
    if (!d.pairs[i].judged) { firstUndone = i; break; }
  }
  window._cmp = { pairs: d.pairs, idx: firstUndone, runId: runId };
  drawPair();
}
function drawPair() {
  var c = window._cmp;
  if (c.idx >= c.pairs.length) {
    var runId = c.runId;
    $app.innerHTML = '<div class="card"><p>全部比完了，正在算结论…</p></div>';
    setTimeout(async function () { viewRun(runId); }, 600);
    return;
  }
  var p = c.pairs[c.idx];
  var html = "<h1>比一比：第 " + (c.idx + 1) + " / " + c.pairs.length + " 份</h1>" +
    '<p class="sub">甲、乙两份输出，一份来自原版、一份来自新版，顺序已打乱。分别判断能不能用，再说哪份好。提交后才揭晓，不能改评。</p>' +
    '<div class="card"><details open><summary class="field-label">这轮的输入（点开/收起）</summary>' +
    '<div class="output-box compact">' + esc(p.input) + "</div>" +
    (p.reference ? '<div class="field-label mt">参考材料：</div><div class="output-box compact">' + esc(p.reference) + "</div>" : "") +
    "</details></div>" +
    '<div class="compare-grid">' + paneHtml("甲", "a", p.a) + paneHtml("乙", "b", p.b) + "</div>" +
    '<div class="card mt"><div class="field-label">整体哪份更好？</div><div class="opt-row" data-role="pref">';
  for (var j = 0; j < PREF.length; j++) {
    html += '<button class="opt" aria-pressed="false" onclick="pickOpt(this)" data-v="' + PREF[j][0] + '">' + PREF[j][1] + "</button>";
  }
  html += "</div><div class=\"btn-row\"><button class=\"btn primary big\" onclick=\"submitPair()\">提交这份（两边都选完才能提交）</button></div></div>";
  $app.innerHTML = html;
}
function paneHtml(title, side, content) {
  var html = '<div class="pane"><div class="pane-title">' + title + " 的输出</div>" +
    '<div class="output-box">' + esc(content) + "</div>" +
    '<div class="field-label mt">' + title + " 能直接用吗？</div>" +
    '<div class="opt-row" data-role="rating" data-side="' + side + '">';
  for (var j = 0; j < USABLE.length; j++) {
    html += '<button class="opt" aria-pressed="false" onclick="pickOpt(this)" data-v="' + USABLE[j][0] + '">' + USABLE[j][1] + "</button>";
  }
  html += "</div></div>";
  return html;
}
window.submitPair = async function () {
  var c = window._cmp;
  var p = c.pairs[c.idx];
  if (!p || c.submitting || c.revealed) return;
  var ra = document.querySelector('.opt-row[data-side="a"] .opt.sel');
  var rb = document.querySelector('.opt-row[data-side="b"] .opt.sel');
  var pref = document.querySelector('.opt-row[data-role="pref"] .opt.sel');
  if (!ra || !rb || !pref) { toast("两边「能不能用」和「哪份更好」都要选（可以选「说不上来/说不清」）。"); return; }
  // Keep the shown pair as the only submission target until the user explicitly advances.
  var card = document.querySelector(".card.mt");
  var controls = $app.querySelectorAll(".opt-row button, .card.mt button");
  c.submitting = true;
  controls.forEach(function (button) { button.disabled = true; });
  try {
    var r = await api("/api/pairs/" + p.id, { body: {
      rating_a: ra.getAttribute("data-v"), rating_b: rb.getAttribute("data-v"),
      preference: pref.getAttribute("data-v") } });
    if (!card.isConnected || window._cmp !== c) return;
    c.revealed = true;
    var revealHtml = "";
    if (r.revealed !== null && r.revealed !== undefined) {
      revealHtml = '<div class="reveal">揭晓：甲是' + (r.revealed ? "新版" : "原版") +
        "，乙是" + (r.revealed ? "原版" : "新版") + "。</div>";
    }
    card.insertAdjacentHTML("beforeend", revealHtml +
      '<div class="btn-row"><button class="btn primary big" onclick="nextPair()">下一份</button></div>');
    card.querySelector('button[onclick="nextPair()"]').focus();
  } catch (e) {
    controls.forEach(function (button) { button.disabled = false; });
    if (card.isConnected) toast(e.message);
  } finally {
    c.submitting = false;
  }
};
window.nextPair = function () {
  var c = window._cmp;
  if (!c.revealed || c.submitting) return;
  c.revealed = false;
  c.idx++;
  drawPair();
  window.scrollTo(0, 0);
};

/* ----- 结论页 ----- */

function usdLabel(v) { return USABLE.filter(function (u) { return u[0] === v; }).map(function (u) { return u[1]; })[0] || v; }

async function renderVerdict(runId) {
  var d = await api("/api/runs/" + runId);
  var run = d.run;
  var v = (await api("/api/runs/" + runId + "/verdict")).verdict;
  if (!v) { toast("结论还没算好，刷新一下。"); return; }
  var c = v.counts;
  var html = "<h1>" + (run.kind === "validate" ? "考试结果" : "这轮探索的结果") + "</h1>";
  html += '<div class="card verdict"><div class="headline">' + esc(v.headline) + "</div>" +
    '<div class="lines">' + v.detail_lines.map(function (l) { return "<div>" + esc(l) + "</div>"; }).join("") + "</div>";
  if (v.sample_warning) html += '<div class="warn-line">' + esc(v.sample_warning) + "</div>";
  html += '<div class="tail">' + esc(v.tail) + "</div></div>";

  // 逐份证据：弄坏/修好
  var pairsData = (await api("/api/runs/" + runId + "/pairs")).pairs;
  function caseList(ids, title, color) {
    if (!ids || !ids.length) return "";
    var inner = "";
    for (var i = 0; i < pairsData.length; i++) {
      var p = pairsData[i];
      if (ids.indexOf(p.case_id) === -1) continue;
      inner += '<details class="mt"><summary>第 ' + (i + 1) + " 份（输入预览：" +
        esc(p.input.slice(0, 24)) + "…）</summary>" +
        '<div class="output-box mt compact">' + esc(p.input) + "</div>" +
        '<div class="compare-grid mt">' +
        '<div class="pane"><div class="pane-title">甲（' + (p.a_is_candidate ? "新版" : "原版") + "：" +
        usdLabel(p.rating_a) + "）</div><div class=\"output-box\">" + esc(p.a) + "</div></div>" +
        '<div class="pane"><div class="pane-title">乙（' + (p.a_is_candidate ? "原版" : "新版") + "：" +
        usdLabel(p.rating_b) + "）</div><div class=\"output-box\">" + esc(p.b) + "</div></div>" +
        "</div></details>";
    }
    return '<h2 style="color:' + color + '">' + title + "（" + ids.length + " 份）</h2>" + inner;
  }
  html += caseList(v.regressed_case_ids, "新版弄坏的（原来是能直接用的）", "var(--bad)");
  html += caseList(v.improved_case_ids, "新版修好的", "var(--ok)");

  if (run.kind === "explore") {
    html += '<div class="card"><div class="btn-row">' +
      '<button class="btn primary big" onclick="saveTrial(' + runId + ')">存为试用版（未独立验证）</button>' +
      '<a class="btn" href="#/exams">了解「考个试」</a>' +
      '<a class="btn" href="#/prompt/' + run.prompt_id + '">回提示词页</a></div>' +
      '<div class="hint mt">可以先保存试用、收集实际使用反馈。当前轻量比较只供参考；正式验证需要固定标准、独立新材料和关键错误核验，不能只靠凑够例子数量。</div></div>';
  } else {
    html += '<div class="card"><div class="btn-row">';
    if (v.can_adopt) {
      html += '<button class="btn primary big" onclick="adopt(' + runId + "," + run.prompt_id + "," + run.candidate_version_id + ",false)\">转正为新版（正式版）</button>";
    } else {
      html += '<button class="btn" onclick="adoptForce(' + runId + "," + run.prompt_id + "," + run.candidate_version_id + ')">自行设为使用版（未验证）</button>';
    }
    html += '<a class="btn" href="#/prompt/' + run.prompt_id + '">保留原版，回到提示词页</a></div>' +
      '<div class="hint mt">自行使用不代表已通过独立验证。原版和采用记录保留，使用时仍显示未验证状态。</div></div>';
  }
  $app.innerHTML = html;
}
window.saveTrial = async function (runId) {
  try {
    var r = await api("/api/runs/" + runId + "/save_trial", { body: {} });
    toast(r.message);
    var d = await api("/api/runs/" + runId);
    location.hash = "#/prompt/" + d.run.prompt_id;
  } catch (e) { toast(e.message); }
};
window.adopt = async function (runId, promptId, versionId, force) {
  try {
    var r = await api("/api/prompts/" + promptId + "/adopt", {
      body: { version_id: versionId, run_id: runId, force: force } });
    if (r.need_force) {
      if (window.confirm(r.message)) {
        return adopt(runId, promptId, versionId, true);
      }
      return;
    }
    toast(r.message);
    location.hash = "#/prompt/" + promptId;
  } catch (e) { toast(e.message); }
};
window.adoptForce = function (runId, promptId, versionId) {
  if (window.confirm("这份轻量比较尚不能证明新版更好。是否自行设为当前使用版？\n系统会保留未验证标记和采用记录，原版仍可恢复。")) {
    adopt(runId, promptId, versionId, true);
  }
};

/* ---------- 提示词详情 ---------- */

async function viewPrompt(pid) {
  var d = await api("/api/prompts/" + pid);
  if (location.hash !== "#/prompt/" + pid) return;
  var p = d.prompt;
  var vById = {};
  for (var i = 0; i < d.versions.length; i++) vById[d.versions[i].id] = d.versions[i];
  var tags = "";
  if (p.official_version_id && vById[p.official_version_id]) {
    tags += '<span class="badge official">使用中 v' + vById[p.official_version_id].version_no + "（未独立验证）</span>";
  }
  if (p.trial_version_id && vById[p.trial_version_id]) {
    tags += '<span class="badge trial">试用 v' + vById[p.trial_version_id].version_no + "（未独立验证）</span>";
  }
  var html = "<h1>" + esc(p.name) + tags + "</h1>";

  // 优化记录
  html += "<h2>优化记录</h2>";
  if (!d.runs.length) {
    html += '<div class="card muted">还没有运行过。下面可以开始新一轮。</div>';
  } else {
    for (var r = 0; r < d.runs.length; r++) {
      var run = d.runs[r];
      var verdictNote = "";
      if (run.verdict) {
        try { verdictNote = JSON.parse(run.verdict).headline; } catch (e) { /* 忽略 */ }
      }
      html += '<div class="list-item"><div class="title">' +
        (run.kind === "validate" ? "考试" : "探索") +
        ' <span class="badge gray">' + (RUN_STATE_LABEL[run.state] || run.state) + "</span></div>" +
        '<div class="meta">' + esc(run.created_at) +
        (run.error ? " · " + esc(String(run.error).slice(0, 60)) : "") +
        (verdictNote ? " · " + esc(verdictNote) : "") + "</div>" +
        '<div class="btn-row"><a class="btn" href="#/run/' + run.id + '">打开</a></div></div>';
    }
  }

  // 再优化一轮
  html += "<h2>再优化一轮（探索）</h2>" +
    '<div class="card"><label class="field-label" for="opt-base">以哪个版本为基准？</label><select id="opt-base">';
  var defaultBase = p.official_version_id || (d.versions.length ? d.versions[d.versions.length - 1].id : "");
  for (var vi = d.versions.length - 1; vi >= 0; vi--) {
    var vv = d.versions[vi];
    var originTxt = ORIGIN_LABEL[vv.origin] || vv.origin;
    html += '<option value="' + vv.id + '"' + (vv.id === defaultBase ? " selected" : "") + ">v" +
      vv.version_no + " " + esc(vv.label || "") + "（" + esc(originTxt) + "）</option>";
  }
  html += "</select><div class=\"field-label mt\">选 2—8 个例子（默认勾了前几个）</div>";
  for (var ci = 0; ci < d.cases.length; ci++) {
    var cc = d.cases[ci];
    html += '<label class="small case-option"><input type="checkbox" class="opt-case" value="' + cc.id + '"' +
      (ci < 3 ? " checked" : "") + "> 例子：" + esc(cc.input_text.slice(0, 40)) +
      (cc.input_text.length > 40 ? "…" : "") + "（" + (cc.source === "usage" ? "日常用过的" : "贴入的") + "）</label>";
  }
  if (!d.cases.length) html += '<div class="muted small">还没有例子，先在下面「攒的例子」里贴几个。</div>';
  html += '<div class="btn-row"><button class="btn primary" onclick="startExplore(' + pid + ')">开始这一轮</button></div></div>';

  // 攒的例子
  html += "<h2>攒的例子（" + d.cases.length + " 条）</h2>" +
    '<div class="card"><label class="field"><span>快速补充：把新例子贴进来，<b>每条例子之间空一行</b></span>' +
    '<textarea id="quick-cases" placeholder="例子一\n\n例子二"></textarea></label>' +
    '<div class="btn-row"><button class="btn" onclick="quickAddCases(' + pid + ')">存入例子池</button>' +
    '<span class="muted small">「用一用」反馈时可选入池。日常用过的输入可用于探索，不作新考题。</span></div>';
  if (d.cases.length) {
    html += '<details class="raw mt"><summary>查看已攒的全部例子</summary>';
    for (var ci2 = 0; ci2 < d.cases.length; ci2++) {
      var c2 = d.cases[ci2];
      html += '<div class="list-item"><div class="meta"> #' + c2.id + " · " +
        (c2.source === "usage" ? "日常用过的" : "贴入的") + " · " + esc(c2.created_at) + "</div>" +
        '<div class="output-box compact">' + esc(c2.input_text) + "</div></div>";
    }
    html += "</details>";
  }
  html += "</div>";

  // 版本历史
  html += "<h2>版本历史</h2><div class=\"card\"><table class=\"plain\"><thead><tr><th>版本</th><th>标记</th><th>来源</th><th>时间</th><th>操作</th></tr></thead><tbody>";
  for (var vi2 = 0; vi2 < d.versions.length; vi2++) {
    var v = d.versions[vi2];
    var ops = '<a href="javascript:void(0)" onclick="viewVersion(' + v.id + "," + pid + ')">查看</a> ' +
      '<a href="javascript:void(0)" onclick="makeOfficial(' + pid + "," + v.id + ',this)">自行使用（未验证）</a>' +
      (v.id !== p.trial_version_id ? ' <a href="javascript:void(0)" onclick="makeTrial(' + pid + "," + v.id + ')">设为试用</a>' : "");
    if (p.official_version_id && v.id !== p.official_version_id) {
      ops += ' <a href="javascript:void(0)" onclick="makeOfficial(' + pid + "," + v.id + ',this)">回滚到此版</a>';
    }
    html += "<tr><td>v" + v.version_no + "</td><td>" + (v.label ? esc(v.label) : "—") + "</td><td>" +
      (ORIGIN_LABEL[v.origin] || esc(v.origin)) + "</td><td class=\"small muted\">" + esc(v.created_at) +
      "</td><td>" + ops + "</td></tr>";
  }
  html += "</tbody></table><div class=\"hint mt\">正在使用与经过验证是两件事。轻量入口的使用版和试用版均未独立验证；历史版本和采用记录保留。</div></div>";
  $app.innerHTML = html;
  labelTable();
}
window.viewVersion = async function (vid, pid) {
  var v = (await api("/api/prompts/" + pid + "/versions/" + vid)).version;
  var html = "<h1>v" + v.version_no + " " + esc(v.label || "") + "</h1>" +
    '<p class="sub">' + (v.note ? esc(v.note) + " · " : "") + esc(v.created_at) + ' · <a class="version-back" href="#/prompt/' + pid + '">返回</a></p>' +
    '<div class="card"><div class="prompt-box">' + esc(v.content) + "</div>" +
    '<div class="btn-row"><button class="btn" onclick="copyText(window._v)">复制全文</button>' +
    '<button class="btn" onclick="editVersion(' + v.id + "," + pid + ')">手动改一版（存为新版本，不动这版）</button></div>' +
    '<div id="ver-edit"></div></div>';
  window._v = v.content;
  $app.innerHTML = html;
  window.scrollTo(0, 0);
  // Version detail uses the parent URL: a same-hash link cannot fire hashchange.
  $app.querySelector(".version-back").addEventListener("click", function (event) {
    if (this.hash !== location.hash || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    window.scrollTo(0, 0);
    route();
  });
};
window.editVersion = function (vid, pid) {
  document.getElementById("ver-edit").innerHTML =
    '<label class="field mt"><span>v' + vid + " 的新版本（改完保存，v" + vid + " 原样保留）</span>" +
    '<textarea id="ver-content" style="min-height:200px">' + esc(window._v) + "</textarea></label>" +
    '<div class="btn-row"><button class="btn primary" onclick="saveNewVersion(' + pid + ')">保存为新版本</button></div>';
};
window.saveNewVersion = async function (pid) {
  var content = document.getElementById("ver-content").value.trim();
  if (!content) { toast("内容不能为空。"); return; }
  try {
    await api("/api/prompts/" + pid + "/versions", { body: { content: content, note: "手动修改" } });
    toast("已保存为新版本，原版本原样保留。");
    viewPrompt(pid);
  } catch (e) { toast(e.message); }
};
window.makeTrial = async function (pid, vid) {
  try {
    var r = await api("/api/prompts/" + pid + "/set_trial", { body: { version_id: vid } });
    toast(r.message);
    viewPrompt(pid);
  } catch (e) { toast(e.message); }
};
window.makeOfficial = async function (pid, vid, el) {
  if (!window.confirm("自行把这一版设为使用版？\n这不会让它取得已验证身份，原版本和采用记录会保留。")) return;
  try {
    var r = await api("/api/prompts/" + pid + "/adopt", { body: { version_id: vid, force: true } });
    toast(r.message);
    viewPrompt(pid);
  } catch (e) { toast(e.message); }
};
window.startExplore = function (pid) {
  return once("sexp", async function () {
  try {
    var base = document.getElementById("opt-base").value;
    var boxes = document.querySelectorAll(".opt-case:checked");
    var ids = [];
    for (var i = 0; i < boxes.length; i++) ids.push(parseInt(boxes[i].value, 10));
    if (ids.length < 2 || ids.length > 8) { toast("选 2—8 个例子。"); return; }
    var r = await api("/api/runs", { body: { prompt_id: pid, kind: "explore",
      base_version_id: parseInt(base, 10), case_ids: ids } });
    location.hash = "#/run/" + r.run_id;
  } catch (e) { toast(e.message); }
  });
};
window.quickAddCases = function (pid) {
  return once("add-cases-" + pid, async function () {
    // Exam cards coexist on one page. Refresh only the submitted card, never a sibling draft.
    var exam = document.getElementById("exam-cases-" + pid);
    var field = exam || document.getElementById("quick-cases");
    if (!field) { toast("请在对应的提示词下补充例子。"); return; }
    var raw = field.value.trim();
    if (!raw) { toast("先贴例子。每条例子之间空一行。"); field.focus(); return; }
    var parts = raw.split(/\n\s*\n/).map(function (s) { return s.trim(); }).filter(Boolean);
    var card = field.closest(".list-item, .card");
    var buttons = card.querySelectorAll("button:not(:disabled)");
    buttons.forEach(function (button) { button.disabled = true; });
    field.readOnly = true;
    var saved = false;
    try {
      var r = await api("/api/prompts/" + pid + "/cases", { body: {
        cases: parts.map(function (s) { return { input: s }; }) } });
      saved = true;
      if (!field.isConnected) return;
      field.value = "";
      if (exam) {
        var data = await api("/api/exams");
        if (!field.isConnected) return;
        var current = data.exams.find(function (item) { return item.prompt_id === pid; });
        if (!current) { toast("例子已保存，版本有变化，请刷新页面。"); return; }
        card.querySelector(".fresh-count").textContent = current.fresh_cases;
        toast(r.message + "其中重复或已用材料不计入新考题。");
      } else {
        await viewPrompt(pid);
        toast(r.message);
      }
    } catch (e) {
      toast(saved ? "例子已保存，暂时无法刷新数量。请刷新查看，不必再提交。" : e.message);
    } finally {
      field.readOnly = false;
      buttons.forEach(function (button) { button.disabled = false; });
    }
  });
};

/* ---------- 用一用 ---------- */

function useLabel(item) {
  return (item.version_no && !/^v\d+$/.test(item.version_label) ? "v" + item.version_no + " · " : "") +
    item.version_label;
}

async function viewUse(requested) {
  var hash = location.hash;
  var d = await api("/api/use/options");
  if (hash !== location.hash) return;
  if (!d.options.length) {
    $app.innerHTML = "<h1>用一用</h1><div class=\"empty\"><div class=\"big\">还没有提示词</div>" +
      '先去 <a href="#/new">新建优化</a> 建一条。</div>';
    return;
  }
  var selected = requested ? d.options.find(function (item) { return String(item.id) === requested; }) : d.options[0];
  if (!selected) {
    $app.innerHTML = '<div class="banner warn">找不到指定的提示词，请<a href="#/">重新选择</a>。</div>';
    return;
  }
  var html = "<h1>用一用</h1>" +
    '<p class="sub">先核对提示词和版本，再贴入材料。反馈时可选择存入例子池；日常用过的输入不作新考题。</p>' +
    '<div class="card" id="use-card"><label class="field"><span>用哪条提示词？</span><select id="use-prompt">';
  for (var i = 0; i < d.options.length; i++) {
    var o = d.options[i];
    html += '<option value="' + o.id + '"' + (o.id === selected.id ? " selected" : "") + ">" +
      esc(o.name) + "</option>";
  }
  html += '</select></label>' +
    '<label class="field"><span>用哪个版本？</span><select id="use-ver">' +
    '<option value="auto">自动（使用版优先）</option>' +
    '<option value="official">固定用使用版</option>' +
    '<option value="trial">固定用试用版</option>' +
    '</select></label><div class="hint" id="use-label" aria-live="polite"></div>' +
    '<label class="field mt"><span>今天的输入（原样贴进来）</span>' +
    '<textarea id="use-input" style="min-height:130px"></textarea></label>' +
    '<div class="btn-row"><button id="use-go" class="btn primary big" onclick="doUse()">出结果（1 次调用）</button></div>' +
    '<div id="use-result" aria-live="polite"></div></div>';
  $app.innerHTML = html;
  var card = document.getElementById("use-card");
  var prompt = card.querySelector("#use-prompt"), version = card.querySelector("#use-ver");
  var go = card.querySelector("#use-go"), label = card.querySelector("#use-label");
  function apply(item) {
    card.preview = item;
    version.querySelector('[value="official"]').disabled = !item.official_version_id;
    version.querySelector('[value="trial"]').disabled = !item.trial_version_id;
    version.value = item.use_pref;
    if (!version.selectedOptions.length || version.selectedOptions[0].disabled) version.value = "auto";
    label.textContent = item.version_id ? "当前使用：" + useLabel(item) : "此提示词没有可用版本。";
    go.disabled = !item.version_id;
  }
  apply(selected);
  // Keep the user's textarea in place; only replace the current binding and any old result.
  async function refresh(savePreference) {
    var pid = Number(prompt.value);
    var pref = version.value;
    card.preview = null;
    card.querySelector("#use-result").textContent = "";
    prompt.disabled = version.disabled = go.disabled = true;
    label.textContent = "正在核对版本…";
    try {
      if (savePreference) await api("/api/prompts/" + pid + "/use_pref", { body: { pref: pref } });
      var options = (await api("/api/use/options")).options;
      if (!card.isConnected) return;
      var item = options.find(function (o) { return o.id === pid; });
      if (!item) throw new Error("找不到这条提示词，请重新选择。");
      if (savePreference && item.use_pref !== pref) throw new Error("版本选择已变化，请重新选择。");
      apply(item);
      history.replaceState(null, "", "#/use/" + pid);
    } catch (e) {
      label.textContent = e.message + " 尚未确认版本，未发送。请重新选择。";
    } finally {
      prompt.disabled = version.disabled = false;
    }
  }
  prompt.onchange = function () { refresh(false); };
  version.onchange = function () { refresh(true); };
}

window.doUse = function () {
  return once("use", async function () {
    var card = document.getElementById("use-card");
    var item = card.preview;
    var prompt = card.querySelector("#use-prompt"), version = card.querySelector("#use-ver");
    var input = card.querySelector("#use-input"), go = card.querySelector("#use-go");
    var text = input.value.trim();
    if (!item || item.id !== Number(prompt.value) || go.disabled) { toast("请先核对版本。"); return; }
    if (!text) { toast("先把输入贴进来。"); return; }
    var box = card.querySelector("#use-result");
    prompt.disabled = version.disabled = go.disabled = true;
    box.innerHTML = '<p class="muted">正在生成…</p>';
    try {
      var r = await api("/api/use", { body: { prompt_id: item.id, input: text,
        expected_version_id: item.version_id, expected_version_hash: item.version_hash } });
      if (!box.isConnected) return;
      box.innerHTML = '<div class="field-label mt">结果（' + esc(item.name) + " · " + esc(useLabel(r)) + " · " + esc(r.cost_note) + "）：</div>" +
        '<div class="output-box">' + esc(r.output) + "</div>" +
        '<div class="btn-row"><button id="copy-use" class="btn">复制结果</button></div>' +
        '<div id="fb-block"><div class="field-label mt">这份结果你怎么用的？</div><div class="opt-row" data-role="fb">' +
        '<button class="opt" aria-pressed="false" onclick="pickFb(this)" data-v="as_is">直接用了</button>' +
        '<button class="opt" aria-pressed="false" onclick="pickFb(this)" data-v="edited">改了改</button>' +
        '<button class="opt" aria-pressed="false" onclick="pickFb(this)" data-v="bad">没用上</button></div>' +
        '<div id="fb-extra"></div>' +
        '<div class="btn-row"><button class="btn primary" id="submit-feedback">提交反馈</button>' +
        '<label class="small"><input type="checkbox" id="fb-pool" checked> 同时把这条输入存进例子池</label></div></div>';
      box.querySelector("#copy-use").onclick = function () { copyText(r.output); };
      box.querySelector("#submit-feedback").onclick = function () { submitFeedback(r.use_id, text); };
    } catch (e) {
      box.innerHTML = '<div class="banner warn">' + esc(e.message) + "</div>";
    } finally {
      prompt.disabled = version.disabled = go.disabled = false;
    }
  });
};
window.pickFb = function (btn) {
  pickOpt(btn);
  var extra = document.getElementById("fb-extra");
  if (!extra) return;
  if (btn.getAttribute("data-v") === "edited") {
    if (!extra.querySelector("textarea")) {
      extra.innerHTML = '<label class="field mt"><span class="muted small">把你改后的文本贴进来（下次对比就有据可查）</span>' +
        '<textarea id="fb-edited" style="min-height:70px"></textarea></label>';
    }
  } else {
    extra.innerHTML = "";
  }
};
window.submitFeedback = async function (useId, submittedText) {
  var block = document.getElementById("fb-block");
  var sel = block.querySelector('.opt-row[data-role="fb"] .opt.sel');
  if (!sel) { toast("先点一个反馈（直接用了/改了改/没用上）。"); return; }
  var v = sel.getAttribute("data-v");
  var edited = "";
  if (v === "edited") {
    var ta = document.getElementById("fb-edited");
    if (!ta || !ta.value.trim()) { toast("选了「改了改」，把你改后的文本贴进来，方便下次对比。"); return; }
    edited = ta.value.trim();
  }
  var pool = document.getElementById("fb-pool").checked;
  var controls = block.querySelectorAll("button, input, textarea");
  controls.forEach(function (button) { button.disabled = true; });
  try {
    var r = await api("/api/use/" + useId + "/feedback", { body: {
      result: v, edited_text: edited || undefined, add_to_pool: pool } });
    if (!block.isConnected) return;
    var label = { as_is: "直接用了", edited: "改了改（改后文本已存档）", bad: "没用上" }[v];
    block.innerHTML = '<div class="reveal mt">已记录：' + esc(label) + "。" + esc(r.message) + "</div>";
    var input = document.getElementById("use-input");
    if (input.value.trim() === submittedText) input.value = "";
  } catch (e) {
    controls.forEach(function (button) { button.disabled = false; });
    if (block.isConnected) toast(e.message);
  }
};

/* ---------- 考个试 ---------- */

async function viewExams() {
  var d = await api("/api/exams");
  if (location.hash !== "#/exams") return;
  var html = "<h1>考个试</h1>" +
    '<p class="sub">用<b>未用于探索、使用反馈或比较的新来源</b>，匿名比较当前版和试用版。轻量入口尚未完成完整独立验证协议，本轮只供参考；需要验证采用请使用主版本。</p>';
  if (!d.exams.length) {
    html += '<div class="empty"><div class="big">还没有待考试的试用版</div>' +
      '先去 <a href="#/new">新建优化</a> 做一轮探索，把改好的提示词存为试用版。</div>';
    $app.innerHTML = html;
    return;
  }
  for (var i = 0; i < d.exams.length; i++) {
    var e = d.exams[i];
    var sameVersion = e.official_version_id === e.trial_version_id;
    var lastNote = "";
    if (e.last_verdict) lastNote = " · 上次结论：" + e.last_verdict.headline;
    html += '<div class="list-item"><div class="title">' + esc(e.name) +
      '<span class="badge trial">试用 v' + e.trial_v + "（未独立验证）</span>" +
      (e.official_v != null ? '<span class="badge official">使用中 v' + e.official_v + "（未独立验证）</span>" : "") +
      "</div>" +
      '<div class="meta" aria-live="polite">可用于考试的新例子：<span class="fresh-count">' + e.fresh_cases +
      "</span> 份 · 考过 " + e.validated + " 次" + esc(lastNote) + "</div>" +
      (sameVersion ? '<p class="hint">使用版与试用版相同。请先在<a href="#/prompt/' + e.prompt_id + '">版本历史</a>设置不同的试用版。</p>' : "") +
      '<label class="field mt"><span class="small muted">例子不够？快速补充（每条例子之间空一行，考完的例子不能重复用）</span>' +
      '<textarea id="exam-cases-' + e.prompt_id + '" style="min-height:70px"></textarea></label>' +
      '<div class="btn-row"><button class="btn" onclick="quickAddCases(' + e.prompt_id + ')">存入例子池</button>' +
      '<button class="btn primary" ' + (sameVersion ? "disabled " : "") + 'onclick="startExam(' + e.prompt_id +
      "," + e.trial_version_id + "," + (e.official_version_id || "null") + ')">开始考试</button>' +
      (e.last_run_id ? '<a class="btn" href="#/run/' + e.last_run_id + '">看上次结果</a>' : "") +
      "</div></div>";
  }
  $app.innerHTML = html;
}
window.startExam = function (pid, trialVid, officialVid) {
  return once("sexam", async function () {
  try {
    var field = document.getElementById("exam-cases-" + pid);
    if (field && field.value.trim()) { toast("还有例子未存入，请先存入例子池或清空输入框。"); return; }
    var detail = await api("/api/prompts/" + pid);
    if (location.hash !== "#/exams") return;
    if (detail.prompt.trial_version_id !== trialVid || detail.prompt.official_version_id !== officialVid) {
      toast("提示词版本已变化，请刷新后核对。未占用新例子。");
      return;
    }
    var ids = [];
    var trialIdNum = trialVid;
    // 基准：正式版；没有就用最新的非试用版本
    var base = officialVid;
    if (!base) {
      for (var i = detail.versions.length - 1; i >= 0; i--) {
        if (detail.versions[i].id !== trialIdNum) { base = detail.versions[i].id; break; }
      }
    }
    if (!base || base === trialIdNum) { toast("请先设置两个不同的版本。未占用新例子。"); return; }
    // Use server-owned eligibility, including exploration and copied content.
    for (var c = 0; c < detail.cases.length; c++) {
      var cs = detail.cases[c];
      if (cs.eligible_for_exam === true) ids.push(cs.id);
    }
    if (ids.length < 5) { toast("可用的新来源不足 5 份，请先补充材料。5 份只是比较下限，不能证明改善。"); return; }
    var resp = await api("/api/runs", { body: { prompt_id: pid, kind: "validate",
      base_version_id: base, candidate_version_id: trialIdNum, case_ids: ids } });
    location.hash = "#/run/" + resp.run_id;
  } catch (e) { toast(e.message); }
  });
};

/* ---------- 花费与记录 ---------- */

async function viewLedger() {
  var d = await api("/api/ledger");
  var t = d.total;
  var html = "<h1>花费与记录</h1>" +
    '<div class="card"><div class="kv">' +
    '<div class="k">累计成功调用</div><div>' + t.requests + " 次</div>" +
    '<div class="k">累计消耗</div><div>输入 ' + t.tokens_in + " + 输出 " + t.tokens_out + " tokens</div>" +
    '<div class="k">估算总花费</div><div>' + (t.cost_est != null ? fmtCost(t.cost_est) : "未填单价，只记次数和 tokens") + "</div>" +
    '<div class="k">本月调用</div><div>' + d.month.requests + " 次" +
    (d.month.cost_est != null ? " · " + fmtCost(d.month.cost_est) : "") + "</div></div>" +
    '<div class="hint mt">只汇总用量已知的成功调用。另有 ' + d.unconfirmed +
    ' 次在途或待核对，费用不计入上述估算。请到供应商处核对，未知不表示免费。</div></div>';
  html += '<div class="card"><table class="plain"><thead><tr><th>时间</th><th>用途</th><th>输入</th><th>输出</th><th>估算</th><th>状态</th></tr></thead><tbody>';
  if (!d.entries.length) {
    html += '<tr><td colspan="6" class="muted">还没有调用记录。</td></tr>';
  }
  for (var i = 0; i < d.entries.length; i++) {
    var e = d.entries[i];
    var unknown = e.status === "sent_unknown" || e.status === "usage_unknown";
    var state = e.status === "sent_unknown" ? "在途或结果未知" : e.status === "usage_unknown" ? "用量未知" : "失败";
    html += "<tr><td class=\"small muted\">" + esc(e.ts) + "</td><td>" + esc(e.purpose) + "</td><td>" +
      (unknown ? "—" : e.prompt_tokens) + "</td><td>" + (unknown ? "—" : e.completion_tokens) + "</td><td>" +
      (e.est_cost != null ? fmtCost(e.est_cost) : "—") + "</td><td>" +
      (e.status === "ok" ? "成功" : '<span style="color:var(--bad)">' + state + '</span>') + "</td></tr>";
  }
  html += "</tbody></table></div>";
  $app.innerHTML = html;
  labelTable();
}

function labelTable() {
  var table = $app.querySelector("table.plain");
  var headers = table.querySelectorAll("th");
  table.querySelectorAll("tbody td:not([colspan])").forEach(function (cell) {
    cell.setAttribute("data-label", headers[cell.cellIndex].textContent);
  });
}

/* ---------- 设置 ---------- */

async function viewSettings() {
  var d = await api("/api/settings");
  var s = d.settings;
  var moneyMode = s.cap_type === "money";
  $app.innerHTML = "<h1>设置</h1>" +
    '<p class="sub">只需要配一次。设置保存在本机。测试连接和生成时，会向你配置的模型接口发送必要的请求内容。</p>' +
    '<div class="card"><h2 style="margin-top:0">AI 接口</h2>' +
    '<label class="field"><span>接口地址</span>' +
    '<input type="text" id="st-base" value="' + esc(s.api_base) + '" placeholder="https://api.openai.com/v1">' +
    '<span class="hint">通常以 /v1 结尾。更换接口地址时需重新填写密钥。</span></label>' +
    '<label class="field"><span>API 密钥 ' + (s.api_key ? '<span class="badge official">已保存</span>' : "") + "</span>" +
    '<input type="password" id="st-key" placeholder="' + (s.api_key ? "留空保留已保存的密钥" : "粘贴你的密钥") + '"></label>' +
    '<label class="field"><span>模型名</span>' +
    '<input type="text" id="st-model" value="' + esc(s.model) + '" placeholder="例如：gpt-4o-mini"></label>' +
    '<div class="btn-row"><button class="btn" onclick="testConn()">测试连接</button>' +
    '<span id="test-result" class="small" role="status"></span></div></div>' +
    '<div class="card"><h2 style="margin-top:0">花费上限（每轮优化）</h2>' +
    '<div class="field-label">到上限自动停，已完成的部分都保留。</div>' +
    '<div class="opt-row" style="margin-bottom:10px">' +
    '<button aria-pressed="' + !moneyMode + '" class="opt' + (moneyMode ? "" : " sel") + '" onclick="setCapType(this,\'requests\')">按次数（推荐）</button>' +
    '<button aria-pressed="' + moneyMode + '" class="opt' + (moneyMode ? " sel" : "") + '" onclick="setCapType(this,\'money\')">按金额（需先填单价）</button></div>' +
    '<div id="cap-requests" style="' + (moneyMode ? "display:none" : "") + '">' +
    '<label class="field"><span>每轮优化最多调用几次？</span>' +
    '<input type="number" id="st-cap-r" value="' + esc(s.cap_value) + '" min="3" max="500">' +
    '<div class="hint">默认 40 次。完整探索包含原版、改写和新版，2—8 个例子通常需 5—17 次。不含手动重试。</div></label></div>' +
    '<div id="cap-money" style="' + (moneyMode ? "" : "display:none") + '">' +
    '<label class="field"><span>每轮优化最多花多少钱（元）？</span>' +
    '<input type="number" id="st-cap-m" value="' + esc(s.cap_value) + '" min="0.5" step="0.5"></label></div>' +
    '<div class="hint">单价单位：元 / 百万 tokens。不知道单价时可留空，按次数设置上限。</div>' +
    '<div class="kv prices"><label class="k" for="st-pi">输入单价</label><div>' +
    '<input type="number" id="st-pi" value="' + esc(s.price_in) + '" step="0.1" placeholder="可留空">' +
    '</div><label class="k" for="st-po">输出单价</label><div>' +
    '<input type="number" id="st-po" value="' + esc(s.price_out) + '" step="0.1" placeholder="可留空">' +
    "</div></div></div>" +
    '<div class="btn-row"><button class="btn primary big" onclick="saveSettings()">保存设置</button></div>';
  window._capType = s.cap_type;
}
window.setCapType = function (btn, t) {
  window._capType = t;
  pickOpt(btn);
  document.getElementById("cap-requests").style.display = t === "requests" ? "" : "none";
  document.getElementById("cap-money").style.display = t === "money" ? "" : "none";
};
window.testConn = async function () {
  var el = document.getElementById("test-result");
  el.textContent = "测试中…";
  try {
    var r = await api("/api/settings/test", { body: {
      api_base: document.getElementById("st-base").value.trim(),
      api_key: document.getElementById("st-key").value.trim() || true,
      model: document.getElementById("st-model").value.trim() } });
    el.innerHTML = r.ok ? '<span style="color:var(--ok)">' + esc(r.message) + "</span>"
      : '<span style="color:var(--bad)">' + esc(r.message) + "</span>";
  } catch (e) {
    el.innerHTML = '<span style="color:var(--bad)">' + esc(e.message) + "</span>";
  }
};
window.saveSettings = async function () {
  var keyVal = document.getElementById("st-key").value.trim();
  var pi = document.getElementById("st-pi").value.trim();
  var po = document.getElementById("st-po").value.trim();
  if (window._capType === "money" && !pi && !po) {
    toast("按金额上限需要先填单价（输入或输出至少填一个）；不知道单价就改回「按次数」。");
    return;
  }
  var cap = document.getElementById(window._capType === "money" ? "st-cap-m" : "st-cap-r");
  if (!cap.value || Number(cap.value) <= 0 || (window._capType !== "money" && !Number.isInteger(Number(cap.value)))) {
    toast("上限须为正数，调用次数须为整数。"); cap.focus(); return;
  }
  var body = {
    api_base: document.getElementById("st-base").value.trim(),
    api_key: keyVal || true,
    model: document.getElementById("st-model").value.trim(),
    cap_type: window._capType || "requests",
    cap_value: cap.value,
    price_in: pi,
    price_out: po
  };
  try {
    await api("/api/settings", { body: body });
    toast("已保存。");
    route();
  } catch (e) { toast(e.message); }
};

/* ---------- 启动 ---------- */
route();
