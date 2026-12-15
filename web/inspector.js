/* Professional task Inspector. Contract status, issues and evidence eligibility
   come from the server. This page never infers them from examples or scores. */
"use strict";

const TaskInspector = (() => {
  const taskNames = {content_quality:"内容质量", classification:"分类", structured:"结构化提取"};
  const limits = {total_limit:"总额度", search_limit:"搜索额度", acceptance_limit:"验收预留"};
  const editorTypes = {string:"文本", integer:"整数", number:"数值", boolean:"真假值"};
  const bound = new WeakMap();
  const url = pid => "/projects/" + encodeURIComponent(pid) + "/inspector";
  const val = (el,id) => el.querySelector("#ins-" + id).value.trim();
  const fieldList = value => value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
  const paragraphs = lines => lines?.length ? "<ul>" + lines.map(text=>"<li>"+esc(text)+"</li>").join("") + "</ul>" : "";
  const options = (values, selected) => Object.entries(values).map(([key,label]) =>
    '<option value="' + esc(key) + '"' + (key === selected ? ' selected' : '') + '>' + esc(label) + '</option>').join("");
  const hidden = condition => condition ? " hidden" : "";
  const check = condition => condition ? " checked" : "";


  function renderMetrics(p, contract) {
    const metric = contract.metric || {};
    const properties = Object.entries(metric.schema?.properties || {});
    const reference = Object.fromEntries(p.contract.evaluation_fields.map(f=>[f.name, f.label && f.label!==f.name ? `${f.label}（${f.name}）` : f.name]));
    const selected = metric.reference_field;
    const missing = selected && !Object.hasOwn(reference,selected);
    return `<div id="ins-measure">
      <div data-for-kind="content_quality">
        <p class="small">内容质量按已发布的逐项门槛和严重错误判断，不用平均分抵消底线。
          <button type="button" class="grey" data-ins="content">检查下方内容标准</button></p>
      </div>
      <div data-for-kind="classification structured">
        <label for="ins-reference">参考答案字段（仅供评价）</label>
        <select id="ins-reference">${missing ? '<option value="">原字段不可用，请重新选择</option>' : ''}${options(reference, selected)}</select>
        ${Object.keys(reference).length ? '' : '<p class="ins-warning">项目没有评价专用字段。请先用包含参考答案字段的项目导入材料，不要把答案放进运行时输入。</p>'}
        <p class="small muted">只选字段，不填写样本答案。确认后生成专用评价标准，未知结果不计为通过，独立验证由人工盲评把关。</p>
      </div>
      <div data-for-kind="classification">
        <div class="grid2">
          <div><label for="ins-labels">允许的类别（每行一个，至少两个）</label>
            <textarea id="ins-labels" rows="3" placeholder="通过&#10;退回">${esc(metric.labels?.join("\n"))}</textarea></div>
          <div><label for="ins-critical">关键类别（可选，每行一个）</label>
            <textarea id="ins-critical" rows="3" placeholder="误报或漏报会构成严重风险的类别">${esc(metric.critical_labels?.join("\n"))}</textarea></div>
        </div>
        <p class="small muted">逐条核对标签，汇总时各类别等权（宏平均 F1）。关键类别的误报和漏报单独检查。</p>
      </div>
      <div data-for-kind="structured">
        <p class="small">只接受一层 JSON 对象。字段名与参考答案一致，不能多出未定义的字段。</p>
        <div id="ins-fields">${(properties.length ? properties : [["",{type:"string"}]]).map(([name,field])=>fieldRow(name,field,metric)).join("")}</div>
        <button type="button" class="grey" data-ins="add-field">添加字段</button>
      </div>
    </div>`;
  }

  function fieldRow(name, field, metric) {
    const kind = Array.isArray(field.type) ? field.type.find(t=>t!=="null") : field.type;
    const numeric = ["integer","number"].includes(kind);
    return `<fieldset class="ins-field"><legend>输出字段</legend>
      <div class="ins-row">
        <label>字段名<input name="field" value="${esc(name)}" placeholder="例如 amount"></label>
        <label>类型<select name="kind">${options(editorTypes,kind)}</select></label>
        <label${hidden(!numeric)}>允许的绝对误差<input name="tolerance" type="number" min="0" step="any" value="${esc(Object.hasOwn(metric.tolerances || {},name) ? metric.tolerances[name] : '')}" placeholder="0"></label>
        <button type="button" class="grey" data-ins="remove-field">移除字段</button>
      </div>
      <div class="ins-actions">
        <label><input type="checkbox" name="required"${check(!name || metric.schema?.required?.includes(name))}>必填</label>
        <label><input type="checkbox" name="nullable"${check(Array.isArray(field.type))}>允许 null</label>
        <label><input type="checkbox" name="critical"${check(metric.critical_fields?.includes(name))}>关键字段，错误单独检查</label>
      </div>
      <details${field.enum ? " open" : ""}><summary>限制可选值（可选）</summary>
        <label>枚举值（JSON 数组）<input name="enum" value="${esc(field.enum ? JSON.stringify(field.enum) : "")}" placeholder='例如 ["A","B"]'></label>
      </details>
    </fieldset>`;
  }

  function readMetric(el,type) {
    if (type==="content_quality") return null;
    const reference_field = val(el,"reference");
    if (!reference_field) throw new Error("请选择仅用于评价的参考答案字段。");
    if (type==="classification") {
      const labels = fieldList(val(el,"labels"));
      const critical_labels = fieldList(val(el,"critical"));
      if (labels.length<2 || new Set(labels).size!==labels.length) throw new Error("请填写至少两个不重复的类别，每行一个。");
      if (critical_labels.some(t=>!labels.includes(t))) throw new Error("关键类别必须在允许的类别中。");
      return {type,reference_field,labels,critical_labels,average:"macro"};
    }
    const properties = Object.create(null), required = [], tolerances = Object.create(null), critical_fields = [];
    for (const row of el.querySelectorAll(".ins-field")) {
      const field = key=>row.querySelector(`[name="${key}"]`);
      const name = field("field").value.trim(), kind = field("kind").value;
      if (!name || Object.hasOwn(properties,name)) throw new Error("请填写不重复的输出字段名。");
      const prop = {type:field("nullable").checked ? [kind,"null"] : kind};
      const raw = field("enum").value.trim();
      if (raw) {
        try { prop.enum = JSON.parse(raw); } catch (_) { throw new Error(`请为 ${name} 填写有效的 JSON 枚举数组。`); }
        if (!Array.isArray(prop.enum) || !prop.enum.length) throw new Error(`${name} 的可选值须为非空 JSON 数组。`);
      }
      properties[name] = prop;
      if (field("required").checked) required.push(name);
      if (field("critical").checked) critical_fields.push(name);
      if (["integer","number"].includes(kind) && field("tolerance").value!=="") tolerances[name] = field("tolerance").valueAsNumber;
    }
    return {type,reference_field,schema:{type:"object",properties,required,additionalProperties:false},tolerances,critical_fields};
  }

  function ruleConfig(checkSpec) {
    const spec = checkSpec?.family==="rate_gate" ? checkSpec : {};
    const range = (id,label,values,min,max) => `<div class="grid2">${values.map((n,i)=>
      `<label>${esc(label)}${i ? "上限" : "下限"}<input type="number" id="ins-${id}-${i}" step="1" min="${min}" max="${max}" value="${esc(n)}"></label>`).join("")}</div>`;
    return `<label for="ins-family">怎样明确业务边界</label>
      <select id="ins-family">${options({manual:"回答两个关键问题",rate_gate:"按合格率判定批次（仅适合此业务）"},spec.family || "manual")}</select>
      <div id="ins-rate"${hidden(spec.family!=="rate_gate")}>
        <p class="small">类别必须包含通过、补测、退回。只在业务遵循这套规则时使用：严重错误先退回，样本不足补测，合格率下界达到阈值则通过，上界仍不足则退回，否则补测。</p>
        <p class="small muted">请核对可接受的范围，已有确定值就把上下限设为相同。系统只用虚构的边界案例提问，不读取比较或封存材料。</p>
        ${range("minimum","最低样本数",spec.min_samples || [1,20],1,100)}
        ${range("percent","合格率阈值（%）",spec.percent || [70,100],0,100)}
      </div>`;
  }

  function questions(draft) {
    if (!draft) return "";
    const spec = draft.contract.rule_check, assessment = draft.assessment;
    const qs = assessment.questions || [];
    const manual = spec.family==="manual";
    const resolved = assessment.status==="resolved";
    const ask = manual ? qs.map((q,index)=>`<label for="ins-answer-${index}">${esc(q.prompt)}</label>
      <textarea id="ins-answer-${index}" rows="2" maxlength="1000">${esc(spec.answers?.[q.id])}</textarea>
      <p class="muted small">${esc(q.why)}</p>`).join("") :
      qs.map(q=>`<fieldset class="ins-choice"><legend>合成案例 · ${esc(q.prompt)}</legend>
        <div class="ins-actions">${q.options.map(option=>`<label><input type="radio" name="boundary" value="${esc(option)}">${esc(option)}</label>`).join("")}</div>
        <p class="muted small">${esc(q.why)}</p>
        <button type="button" class="grey" data-ins="review-rule">都不适用，核对范围或改用手动澄清</button></fieldset>`).join("");
    const previous = !manual && spec.answers?.length ? `<details${assessment.status==="conflict" ? " open" : ""}>
      <summary>核对或修改之前的 ${esc(spec.answers.length)} 个判断</summary>
      ${spec.answers.map((answer,i)=>`<label>第 ${i+1} 轮：${esc(answer.qualified)} 合格、${esc(answer.failed)} 不合格、${esc(answer.unknown)} 未知、${answer.severe ? "有" : "无"}严重错误
        <select data-rate-index="${i}">${options({"通过":"通过","补测":"补测","退回":"退回"},answer.decision)}</select></label>`).join("")}
      <button type="button" class="grey" data-ins="undo">撤回上次判断并重新检查</button></details>` : "";
    return `<section id="ins-questions" tabindex="-1" aria-labelledby="ins-question-title">
      <h3 id="ins-question-title">${resolved ? "核对业务规则" : "需要你判断的边界"}</h3>
      <p>${esc(assessment.summary)}</p>${previous}
      ${resolved ? `<div class="ins-rule">${esc(assessment.rule_text)}</div>` : ""}
      ${manual && resolved ? `<details><summary>修改之前的回答</summary>${ask}</details>` : ask}
    </section>`;
  }

  function readRule(el,type,draft,undo) {
    const family = val(el,"family");
    const spec = draft?.contract.rule_check;
    const matches = draft?.contract.task_type===type && spec.family===family;
    if (family==="manual") {
      const answers = matches ? Object.fromEntries(draft.assessment.questions.map((q,i)=>[q.id,val(el,`answer-${i}`)])) : {};
      return {family,task_type:type,answers};
    }
    const range = id=>[0,1].map(i=>{
      const input = el.querySelector(`#ins-${id}-${i}`);
      if (!input.value || !input.checkValidity()) throw new Error("样本数请填 1–100 的整数，合格率阈值请填 0–100 的整数。");
      return input.valueAsNumber;
    });
    const min_samples = range("minimum"), percent = range("percent");
    if (min_samples[0]>min_samples[1] || percent[0]>percent[1]) throw new Error("区间下限不能大于上限。");
    const answers = matches ? (spec.answers || []).map((answer,i)=>({...answer,decision:el.querySelector(`[data-rate-index="${i}"]`).value})) : [];
    const decision = el.querySelector('input[name="boundary"]:checked')?.value;
    if (undo) answers.pop();
    else if (matches && decision) answers.push({...draft.assessment.questions[0].case,decision});
    return {family,min_samples,percent,answers};
  }

  function budgetEditor(budget) {
    return `<details id="ins-budget"><summary>投入上限 · ${esc(budget.total_limit)} ${budget.mode==="token" ? "Token" : "金额单位"}</summary>
      <p class="small muted">这是本次任务的上限。运行时可以降低，不能超出；搜索和验收预留之和不能超过总额度。按金额需先核对模型单价和币种。</p>
      <label for="ins-unit">预算方式</label><select id="ins-unit">${options({token:"Token 用量",money:"金额估算"},budget.mode)}</select>
      <div class="grid3">${Object.entries(limits).map(([key,label])=>`<label>${label}<input id="ins-${key}" type="number" min="0" step="any" value="${esc(budget[key])}"></label>`).join("")}</div>
    </details>`;
  }

  function sourceStatus(sources) {
    if (!sources?.manifest_id) return `<p class="ins-warning">还没有冻结材料用途。可先保存草案，再回上方准备例子并冻结。</p>`;
    const counts = sources.counts || {};
    const warnings = [];
    if (sources.unconfirmed || sources.origin_unknown) warnings.push("有来源待核对");
    if (sources.synthetic_declared) warnings.push("含合成材料");
    if (!counts.sealed_test) warnings.push("还没有独立验证材料");
    return `<div class="small ins-sources">材料已冻结 · 练习 ${esc(counts.dev)} / 比较 ${esc(counts.select)} / 封存 ${esc(counts.sealed_test)}
      <details><summary>来源声明与证据限制</summary>
        <p>业务记录 ${esc(sources.real_declared)}，合成 ${esc(sources.synthetic_declared)}，来源未知 ${esc(sources.origin_unknown)}，待核对 ${esc(sources.unconfirmed)}。来源由导入者声明，不代表系统已经核实。</p>
        <p>练习材料用于优化，比较材料只用于选版本。封存材料只用于独立验证，不会用作规则澄清的例子。</p>
      </details>${warnings.length ? `<p class="ins-warning">${esc(warnings.join("；"))}。请补充可核对的新来源，不能把练习或模拟结果当成业务改善证据。</p>` : ""}
    </div>`;
  }

  function contractSummary(record) {
    const c = record.contract, metric = c.metric, b = c.budget;
    let method = c.task_type==="content_quality" ? "内容标准 · 逐项门槛与严重错误" : "请补充评价方式";
    if (c.task_type==="classification" && metric) method = `分类 · ${metric.labels.join(" / ")}，关键类别：${metric.critical_labels?.join(" / ") || "无"}。宏平均 F1，参考字段：${metric.reference_field}`;
    if (c.task_type==="structured" && metric) method = `结构化提取 · ${Object.keys(metric.schema.properties).join("、")}，关键字段：${metric.critical_fields?.join("、") || "无"}。参考字段：${metric.reference_field}`;
    return `<dl class="ins-summary">
      <dt>业务目标</dt><dd>${esc(c.goal || "尚未填写")}</dd>
      <dt>运行输入</dt><dd>${esc(c.input_fields.join("、"))}</dd>
      <dt>应输出</dt><dd>${esc(c.output_protocol || "尚未填写")}</dd>
      <dt>硬规则</dt><dd>${esc(c.hard_constraints.join("；") || "尚未填写")}</dd>
      <dt>判定方式</dt><dd>${esc(method)}</dd>
      <dt>投入上限</dt><dd>${esc(b.total_limit)} ${b.mode==="token" ? "Token" : "金额单位"}（搜索 ${esc(b.search_limit)}，验收预留 ${esc(b.acceptance_limit)}）</dd>
    </dl>`;
  }

  function recordDetails(record) {
    const source = record.sources;
    return `<details><summary>查看版本与评价配置</summary>
      <p>任务版本 v${esc(record.version)} · ${esc(fmtTime(record.confirmed_at || record.created_at))}</p>
      <p>材料清单：${esc(source?.manifest_id || record.contract.manifest_id || "尚未绑定")}</p>
      <p>评价标准：${esc(record.contract.rubric_id || "确认时绑定")}</p>
      ${record.contract.metric ? `<pre>${esc(JSON.stringify(record.contract.metric,null,2))}</pre>` : ""}
      <p>版本指纹：${esc(record.hash)}</p>
    </details>`;
  }

  function canFreeze(record) {
    return record?.status==="draft" && record.assessment?.status==="resolved" &&
      Array.isArray(record.issues) && !record.issues.length && !!record.hash;
  }

  function definition(p,data) {
    const {template,draft,active} = data;
    const saved = draft || active;
    const contract = saved?.contract || template;
    const kind = contract.task_type;
    const goal = template.goal || "";
    return `<details id="ins-definition"${draft && !draft.issues?.some(t=>t!==draft.assessment.summary) ? "" : " open"}>
      <summary>${draft ? "检查或修改任务要求" : "本轮要解决什么问题"}</summary>
      <div class="ins-brief">
        <p><b>目标</b>　${esc(goal || "还没有填写业务目标")}　<a href="#/proj/${esc(p.id)}/materials">回第一步修改</a></p>
        <p><b>运行输入</b>　${esc(template.input_fields.join("、"))}</p>
      </div>
      <label for="ins-kind">任务类型</label>
      <select id="ins-kind">${options(taskNames,kind)}</select>
      <div class="grid2">
        <div><label for="ins-output">输出格式和内容</label>
          <textarea rows="3" id="ins-output" placeholder="例如：只输出一个分类标签，不附加解释。">${esc(contract.output_protocol)}</textarea></div>
        <div><label for="ins-hard">必须满足的规则（每行一条）</label>
          <textarea rows="3" id="ins-hard" placeholder="例如：证据不足时转人工，不猜测。">${esc(contract.hard_constraints.join("\n"))}</textarea></div>
      </div>
      ${renderMetrics(p,contract)}
      ${ruleConfig(contract.rule_check)}
      ${budgetEditor(contract.budget)}
    </details>`;
  }

  function readContract(el,data,undo) {
    const type = val(el,"kind");
    const mode = val(el,"unit");
    const budget = {mode};
    for (const [key,label] of Object.entries(limits)) {
      const value = val(el,key);
      if (!value || !Number.isFinite(+value) || +value<0 || (mode==="token" && !Number.isSafeInteger(+value))) throw new Error(`${label}请填写非负${mode==="token" ? "整数" : "金额"}。`);
      budget[key] = value;
    }
    // Never copy arbitrary service metadata, source rows or stored answers into
    // the runtime input. A revised contract binds today's displayed template.
    return {task_type:type,goal:data.template.goal,input_fields:data.template.input_fields,
      output_protocol:val(el,"output"),hard_constraints:fieldList(val(el,"hard")),
      metric:readMetric(el,type),rule_check:readRule(el,type,data.draft || data.active,undo),
      budget,dispute_policy:"human_veto",rubric_id:type==="content_quality" ? data.template.rubric_id : null,
      manifest_id:data.template.manifest_id};
  }

  function renderEditor(p,data,editing) {
    if (data.error) return `<h2>任务检查暂不可用</h2><p role="alert">${esc(data.error)}</p>
      <p>无法核对是否已有未确认草案。请重试，不要重复创建。</p><button type="button" data-ins="reload">重新读取任务</button>`;
    const {active,draft,template} = data;
    const record = draft || active;
    const unsupported = record?.contract.rule_check?.family && !["manual","rate_gate"].includes(record.contract.rule_check.family);
    const heading = draft ? (canFreeze(draft) ? "草案待确认" : "草案待补充") :
      active ? (active.current ? `已冻结 v${active.version}` : "需重新确认") : "可选";
    const head = `<div class="ins-head" tabindex="-1"><h2>任务与业务规则</h2>${pill(heading,!record ? "" : !draft && active?.current ? "ok" : "warn")}</div>`;
    if (!editing && !draft) return head + (active ? `
      ${!active.current ? `<div class="ins-warning">原规则与当前任务不一致，请核对后建立新版本。${paragraphs(active.issues)}</div>` : ""}
      ${contractSummary(active)}
      <details><summary>查看冻结的业务边界</summary><div class="ins-rule">${esc(active.assessment.rule_text)}</div></details>
      ${sourceStatus(active.sources)}${recordDetails(active)}
      ${unsupported ? '<p>此规则采用高级配置，请通过原配置入口修改。</p>' : `<button type="button" class="grey" data-ins="edit">${active.current ? "起草新版本" : "重新核对任务"}</button>`}` :
      `<p>做分类、提取字段，或对内容有严格要求时，先约定输出、硬规则和判定方式。普通内容项目可继续用下方标准。</p>
        <button type="button" class="ghost" data-ins="edit">检查任务和业务规则</button>`);
    const changed = record && (record.contract.goal!==template.goal || record.contract.manifest_id!==template.manifest_id ||
      record.contract.input_fields.join("\n")!==template.input_fields.join("\n") ||
      (record.contract.task_type==="content_quality" && record.contract.rubric_id!==template.rubric_id));
    const ready = canFreeze(draft) && !changed;
    return head + `
      <p>${draft ? "保存草案不会启动模型。确认之前，不能启动新运行或正式采用。" : "先检查任务要求，保存后只问尚需你判断的业务边界。保存草案将暂停新运行，直到确认或放弃。"}</p>
      ${sourceStatus(data.sources)}
      ${changed ? `<div class="ins-warning">业务目标、字段、材料或评价标准有变化。下方会带入当前项目设置，请核对后重新保存。</div>` : ""}
      ${unsupported ? '<p>此草案采用高级规则，请通过原配置入口继续澄清。</p>' : definition(p,data)}
      ${draft ? `<section id="ins-saved" tabindex="-1"><details${ready ? " open" : ""}><summary>核对已保存的判断依据</summary>
        ${contractSummary(draft)}${recordDetails(draft)}</details>
        ${draft.issues?.some(t=>t!==draft.assessment.summary) ? `<div class="ins-warning">请先处理这些问题：${paragraphs(draft.issues.filter(t=>t!==draft.assessment.summary))}</div>` : ""}
      </section>` : ""}
      ${unsupported ? `<p>${esc(record.assessment.summary)}</p><div class="ins-rule">${esc(record.assessment.rule_text)}</div>` : questions(record)}
      <p class="small muted">人工可否决不合格输出，但不能覆盖确定性错误。确认不等于通过验收，正式采用仍需合格的独立验证。</p>
      <p id="ins-dirty" class="ins-warning" role="status" hidden>要求或回答已修改，请先保存并重新检查。</p>
      <div class="ins-actions">
        ${unsupported ? "" : `<button type="button" id="ins-save" class="${ready ? "grey" : ""}" data-ins="save">${draft ? "保存并重新检查" : "保存草案并检查"}</button>`}
        ${draft ? `<button type="button" id="ins-confirm" data-ins="freeze"${ready ? "" : " disabled"}>确认并冻结</button>` : ""}
        <button type="button" class="grey" data-ins="${draft ? "discard" : "cancel"}">${draft ? "放弃草案" : "取消"}</button>
      </div>`;
  }

  function syncEditor(el,p,data,dirty=false) {
    const kind = el.querySelector("#ins-kind")?.value || (data.draft || data.active)?.contract.task_type;
    const needsContent = !kind || kind==="content_quality";
    const legacy = document.getElementById("content-standards");
    if (legacy) legacy.hidden = !needsContent;
    for (const node of el.querySelectorAll("[data-for-kind]")) node.hidden = !node.dataset.forKind.split(" ").includes(kind);
    const familyField = el.querySelector("#ins-family");
    if (familyField) {
      const disabled = kind!=="classification";
      familyField.querySelector('[value="rate_gate"]').disabled = disabled;
      if (disabled) familyField.value = "manual";
      familyField.hidden = disabled;
      el.querySelector('[for="ins-family"]').hidden = disabled;
    }
    const family = familyField?.value;
    if (family) {
      el.querySelector("#ins-rate").hidden = family!=="rate_gate";
      const draft = data.draft || data.active;
      if (draft && el.querySelector("#ins-questions")) el.querySelector("#ins-questions").hidden = kind!==draft.contract.task_type || family!==draft.contract.rule_check.family;
    }
    syncNext(p,data,dirty);
  }

  function syncNext(p,data,dirty) {
    const next = document.getElementById("ins-next");
    if (next) {
      const message = dirty ? "有尚未保存的修改，请先保存并确认，或取消本次修改。" : blockReason(data);
      next.disabled = !!message;
      document.getElementById("ins-next-note").textContent = message;
      next.onclick = () => { if (!next.disabled && !message && state.pid===p.id) location.hash = `#/proj/${p.id}/baseline`; };
    }
  }

  function editor(el,p,initial) {
    let data = initial, editing = false, dirty = false, busy = false;
    const current = pageGuard();
    const here = ()=>current() && el.isConnected && p.id===state.pid && location.hash===`#/proj/${p.id}/evaluate`;
    const focus = target=>{
      if (target && el.inert) { requestAnimationFrame(()=>{ if (here()) focus(target); }); return; }
      if (target) {
        target.focus({preventScroll:true});
        target.scrollIntoView({block:"nearest"});
      }
    };
    function paint(target) {
      dirty = false;
      el.innerHTML = renderEditor(p,data,editing) + '<div id="ins-message" tabindex="-1" role="alert" hidden></div>';
      syncEditor(el,p,data,dirty);
      if (target) focus(el.querySelector(target) || el);
    }
    function markDirty() {
      dirty = true;
      const freeze = el.querySelector("#ins-confirm");
      if (freeze) freeze.disabled = true;
      const hint = el.querySelector("#ins-dirty");
      if (hint) hint.hidden = false;
      syncNext(p,data,dirty);
      const message = el.querySelector("#ins-message");
      if (message && !message.dataset.stale) message.hidden = true;
    }
    el.addEventListener("input",markDirty);
    el.addEventListener("change",event=>{
      markDirty();
      const row = event.target.closest(".ins-field");
      if (event.target.id==="ins-kind") {
        const field = el.querySelector("#ins-output");
        const suggestions = ["输出可直接交付的完整正文，不附带过程说明。","只输出一个允许的分类标签，不附加解释。","只输出符合字段定义的 JSON 对象，不附加解释。"];
        if (suggestions.includes(field.value)) field.value = suggestions[event.target.selectedIndex];
      }
      if (event.target.id==="ins-family" && event.target.value==="rate_gate" && !val(el,"labels")) el.querySelector("#ins-labels").value = "通过\n补测\n退回";
      if (event.target.name==="kind" && row) row.querySelector('[name="tolerance"]').parentElement.hidden = !["integer","number"].includes(event.target.value);
      syncEditor(el,p,data,dirty);
    });
    async function submit(action, opener) {
      const draft = data.draft;
      if (action==="reload") {
        if (dirty && !await uiConfirm({tone:"warn", title:"重新读取任务？",message:"此处尚未保存的修改会丢失。",
          okText:"重新读取", opener, current:here})) return;
        if (!here()) return;
        data = await read(p.id,"evaluate");
        editing = false;
      } else if (action==="save" || action==="undo") {
        const contract = readContract(el,data,action==="undo");
        const saved = await api("POST",url(p.id)+"/draft",{contract,expected_hash:draft?.hash || null});
        data = {...data,draft:saved};
        editing = true;
      } else if (action==="discard") {
        if (!await uiConfirm({tone:"warn",title:"放弃未确认的草案？", opener, current:here,message:"只删除当前草案，不改已冻结的版本和历史运行。",okText:"放弃草案"}) || !here()) return;
        data = await api("POST",url(p.id)+"/discard",{expected_hash:draft.hash});
        editing = false;
      } else if (action==="freeze") {
        if (dirty || !canFreeze(draft) || el.querySelector("#ins-confirm")?.disabled!==false) return;
        const details = draft.contract.task_type==="content_quality" ? "绑定已发布的内容评价标准。" :
          "将新建并发布专用评价标准，原评价器将失效。";
        if (!await uiConfirm({title:"确认并冻结这份任务？",okText:"确认冻结", opener, current:here, message:
          `${details}\n本轮材料、输出要求、业务规则和预算上限将随新运行固定。最终采用须通过独立验证和人工把关。不会启动运行或调用模型。`}) || !here() || dirty) return;
        await api("POST",url(p.id)+"/confirm",{expected_hash:draft.hash,confirm:true});
        data = await read(p.id,"evaluate");
        editing = false;
      }
      if (!here()) return;
      paint(data.draft ? (data.draft.issues?.some(t=>t!==data.draft.assessment.summary) ? "#ins-saved" : "#ins-questions") : ".ins-head");
    }
    el.addEventListener("click",async event=>{
      const button = event.target.closest("button[data-ins]");
      if (!button || !here() || button.disabled || busy) return;
      const action = button.dataset.ins;
      if (action==="edit" || action==="cancel") {
        editing = action==="edit";
        paint(editing ? "#ins-kind" : '[data-ins="edit"]');
        return;
      }
      if (action==="content") {
        focus(document.getElementById("tp-goal") || document.getElementById("workflow-create-rubric"));
        return;
      }
      if (action==="review-rule") {
        el.querySelector("#ins-definition").open = true;
        focus(el.querySelector("#ins-family"));
        return;
      }
      if (action==="add-field" || action==="remove-field") {
        const list = el.querySelector("#ins-fields");
        if (action==="add-field") list.insertAdjacentHTML("beforeend",fieldRow("",{type:"string"},{}));
        else {
          if (list.children.length===1) return toast("请保留至少一个输出字段",true);
          button.closest(".ins-field").remove();
        }
        markDirty();
        focus(list.lastElementChild.querySelector('[name="field"]'));
        return;
      }
      busy = true;
      el.setAttribute("aria-busy","true");
      el.inert = true;
      try {
        await submit(action, button);
      } catch (error) {
        if (!here()) return;
        const message = el.querySelector("#ins-message");
        message.hidden = false;
        const stale = ["inspector_conflict","inspector_stale"].includes(error.body?.code?.toLowerCase());
        if (error.body == null && action==="save" && el.querySelector("#ins-definition")) el.querySelector("#ins-definition").open = true;
        message.innerHTML = `${stale ? "项目已变化，请重新读取后核对。未覆盖其他版本。" : "无法完成操作，请核对下列信息。"}
          <div>${esc(errText(error))}</div><button type="button" class="grey" data-ins="reload">重新读取任务</button>`;
        if (stale) { message.dataset.stale = "true"; markDirty(); }
        focus(message);
      } finally {
        busy = false;
        el.inert = false;
        el.removeAttribute("aria-busy");
      }
    });
    paint();
  }

  function blockReason(data) {
    if (!data || data.error) return "无法核对任务状态，请刷新后重试。";
    if (data.draft) return "任务草案尚未确认。请回第二步补齐业务规则并确认，或放弃草案。";
    if (data.active && !data.active.current) return "任务要求或材料已变化，请回第二步重新核对并确认。";
    return "";
  }

  async function read(pid,page) {
    if (!["evaluate","baseline","optimize","experiment","verify","acceptance","decide","usage"].includes(page)) return null;
    try {
      const result = await api("GET",url(pid));
      if (!result?.template || !Object.hasOwn(result,"draft") || !Object.hasOwn(result,"active")) throw new Error("缺少完整的任务状态。");
      return result;
    } catch (error) { return {error:errText(error)}; }
  }

  function gate(p,data) {
    const note = blockReason(data);
    const record = data.active;
    const message = note || (record ? `沿用任务 v${record.version} · ${taskNames[record.contract.task_type]}。材料、评价方式与投入上限已冻结，独立验证须由人工盲评。` : "");
    return `<section id="ins-run" class="card inspector"${hidden(!message)}>
      <div class="${note ? "ins-warning" : "small"}">${esc(message)} <a href="#/proj/${esc(p.id)}/evaluate">检查任务与业务规则</a></div>
      ${!note && record ? `<details><summary>查看冻结要求</summary>${contractSummary(record)}
        <div class="ins-rule">${esc(record.assessment.rule_text)}</div>${sourceStatus(record.sources)}</details>` : ""}
    </section>`;
  }

  function mount(p,page,data) {
    if (!data) return;
    if (page==="evaluate") {
      editor(document.getElementById("task-inspector"),p,data);
      return;
    }
    const region = document.getElementById("ins-run");
    if (!region) return;
    bound.set(region,{pid:p.id,data});
    if (blockReason(data)) {
      document.querySelectorAll("[data-new-run]").forEach(button=>button.disabled=true);
      return;
    }
    if (!data.active || !["baseline","optimize","experiment"].includes(page)) return;
    const contract = data.active.contract;
    const node = id=>document.getElementById(id);
    for (const [id,value] of [["bl-rubric",contract.rubric_id],["ex-rubric",contract.rubric_id],["ex-man",contract.manifest_id],
        ["op-final-eval","human"],["ex-final-eval","human"]]) {
      const select = node(id);
      if (select) { select.value = value; select.disabled = true; }
    }
    const advanced = page==="experiment";
    const mode = node(advanced ? "ex-bmode" : "exec-budget-mode");
    const budget = contract.budget;
    const reset = mode.value!==budget.mode;
    mode.value = budget.mode;
    mode.disabled = true;
    if (advanced) updateBudgetUnit();
    const ids = {total_limit:"ex-btotal",search_limit:"ex-bsearch",acceptance_limit:"ex-baccept"};
    for (const key of Object.keys(limits)) {
      const input = node(advanced ? ids[key] : "exec-"+key);
      input.max = budget[key];
      // Never reinterpret a token number as money, nor increase a smaller limit.
      if (reset) input.value = "";
      else if (+input.value>+input.max) input.value = input.max;
      input.placeholder = "不超过 " + input.max;
    }
    if (reset) region.insertAdjacentHTML("beforeend",'<p class="ins-warning">预算单位已变化。请在下方显式填写本次实际投入，不会自动换算。</p>');
  }

  function canStart(pid) {
    const context = bound.get(document.getElementById("ins-run"));
    if (!context || pid!==state.pid || context.pid!==pid) throw new Error("项目已变化，请重新加载当前运行设置。");
    const note = blockReason(context.data);
    if (note) throw new Error(note);
    const active = context.data.active;
    if (active) {
      const ids = {total_limit:"ex-btotal",search_limit:"ex-bsearch",acceptance_limit:"ex-baccept"};
      for (const [key,label] of Object.entries(limits)) {
        const input = document.getElementById("exec-"+key) || document.getElementById(ids[key]);
        if (!input?.value || !input.checkValidity() || +input.value>+active.contract.budget[key]) throw new Error(`请核对${label}，不能超过冻结上限 ${active.contract.budget[key]}。`);
      }
    }
    return active;
  }

  function bindRun(pid,draft) {
    const active = canStart(pid);
    if (!active) return draft;
    if (draft.rubric_id!==active.contract.rubric_id || draft.acceptance.evaluation_source!=="human") throw new Error("评价标准或最终判定方式与冻结任务不符。请重新加载。");
    return {...draft,inspector_id:active.id,manifest_id:active.contract.manifest_id};
  }

  function reportAllowed(data,report) {
    if (report?.formal_eligible!==true || blockReason(data)) return false;
    const binding = report.stats?.inspector_binding;
    return data.active ? binding?.id===data.active.id && binding?.hash===data.active.hash : !binding;
  }

  function reviewBrief(brief) {
    if (!brief) return "";
    return `<section class="inspector tip" id="ins-review"><b>请按本场冻结的业务规则判断</b>
      <p>${esc(brief.output_protocol)}</p>${paragraphs(brief.hard_constraints)}
      <div class="ins-rule">${esc(brief.rule_text)}</div>
      ${brief.output_spec?.type ? `<details><summary>核对可选类别或字段要求</summary><pre>${esc(JSON.stringify(brief.output_spec,null,2))}</pre></details>` : ""}
      <p class="small">遇到严重错误请填写可核对的依据。人工判断可以否决通过项，不能把确定性错误改成通过；无法判断时保留未知。</p>
    </section>`;
  }

  function recheckInfo() {
    return `<details class="inspector" id="jdg-recheck-parent"><summary>可选：检查复判和顺序偏差</summary>
      <label class="ins-actions"><input type="checkbox" id="jdg-recheck">额外复判，每条审计样本再调用两次</label>
      <p class="small muted">同顺序复判一次，再交换参考与输出的顺序复判一次。每维需有人工 0 分和 3 分的对照样本，重复调用不会增加样本数。使用真实接口可能额外收费，执行前再次确认。</p>
      <div class="grid3">${[["repeat","同顺序一致率"],["order","交换顺序一致率"],["control","正负对照召回率"]].map(([key,label])=>
        `<label>${label}下限（大于 0，至多 1）<input id="jdg-${key}" type="number" min="0" max="1" step="any" value="0.8"></label>`).join("")}</div>
    </details>`;
  }

  function recheckResult(judge) {
    const result = judge.metrics?.audit?.blind_recheck;
    if (!result) return "";
    const percent = n=>Number.isFinite(n) ? (n*100).toFixed(1)+"%" : "未知";
    const reasonNames = {
      REPEAT_AGREEMENT_LOW:"同顺序复判不稳定",
      ORDER_AGREEMENT_LOW:"调换顺序后判断不稳定",
      POSITIVE_RECALL_LOW:"未能可靠识别正例",
      NEGATIVE_RECALL_LOW:"未能可靠识别负例",
      BLIND_CONTROL_MISSING:"需要人工 0 分和 3 分的对照样本",
      BLIND_RECHECK_INVALID:"复判结果不完整",
      BLIND_RECHECK_MISSING:"缺少与本次审计一致的复判记录",
    };
    const reasons = (result.reasons || []).map(reason=>{
      const [code,...dim] = String(reason).split(":");
      return (dim.length ? dim.join(":")+"：" : "") +
        (Object.hasOwn(reasonNames,code) ? reasonNames[code] : "请检查复判记录（"+code+"）");
    });
    return `<details class="inspector"><summary>复判${result.eligible ? "达标" : "未达标"} · ${esc(result.n)} 条审计样本</summary>
      ${paragraphs(reasons)}
      ${result.eligible ? "" : "<p>请按上面的维度核对评分标准和人工对照。在独立样本上重新校准前，改用人工盲评。</p>"}
      ${Object.entries(result.per_dim || {}).map(([name,v])=>`<p>${esc(name)}：同序 ${percent(v.repeat_agreement)}，换序 ${percent(v.order_agreement)}，正例召回 ${percent(v.positive_recall)}，负例召回 ${percent(v.negative_recall)}</p>`).join("")}
      <p>复判达标不等于获得正式评价资格，严重错误仍须独立审计。</p>
    </details>`;
  }

  function metricSummary(label,metric) {
    if (!metric || !["classification","structured"].includes(metric.type)) return "";
    const percent = n=>Number.isFinite(n) ? (n*100).toFixed(1)+"%" : "不可估计";
    const classification = metric.type==="classification";
    const lines = classification ?
      Object.entries(metric.per_class || {}).map(([name,v])=>`${name}：${v.support} 条，精确率 ${percent(v.precision)}，召回率 ${percent(v.recall)}，F1 ${percent(v.f1)}。`) :
      Object.entries(metric.per_field || {}).map(([name,v])=>`${name}：${v.support} 个可核对值，正确率 ${percent(v.accuracy)}，缺失 ${v.missing}，编造 ${v.invented}，类型或取值不符 ${v.invalid}。`);
    const headline = classification ? `宏平均 F1 ${percent(metric.macro_f1)}` :
      `结构合规率 ${percent(metric.schema_valid_rate)}，字段正确率 ${percent(metric.field_accuracy)}`;
    return `<details class="inspector ins-metric"><summary>${esc(label)} · ${esc(headline)} · 关键错误 ${esc(metric.critical_errors)}</summary>
      <p>共 ${esc(metric.total)} 条，已知 ${esc(metric.known)} 条，未知 ${esc(metric.unknown)} 条。已知结果正确率 ${percent(metric.accuracy)}，格式错误 ${esc(metric.format_failures)}，生成失败 ${esc(metric.generation_failures)}。</p>
      ${paragraphs(lines)}
      ${classification ? `<details><summary>分类混淆矩阵（按实际类别查看预测分布）</summary>
        ${paragraphs(Object.entries(metric.confusion_matrix || {}).map(([label,counts])=>`实际 ${label}：${Object.entries(counts).map(([name,n])=>`预测 ${name} ${n} 次`).join("、")}，格式无效 ${metric.invalid_by_class?.[label] || 0} 次。`))}</details>` :
        `<p>额外字段共 ${esc(metric.extra_field_count)} 个。</p>`}
      <p class="small">未知项不算通过，缺少足够支持时不估算指标。客观准确率不等于人工最终可用率；是否采用仍须独立验证和人工判断。</p>
    </details>`;
  }

  function runAllowed(data,run) {
    if (blockReason(data)) return false;
    const binding = run.snapshot?.inspector_binding;
    return data.active ? binding?.id===data.active.id && binding?.hash===data.active.hash : !binding;
  }

  return { mount, read, gate, bindRun, canStart, reviewBrief, recheckInfo, recheckResult, reportAllowed, metricSummary, runAllowed };
})();
