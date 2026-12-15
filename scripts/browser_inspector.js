/* Offline end-to-end test. Use browser_inspector.py; never reuse an application DB. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright-core");

const [base,executablePath,out] = process.argv.slice(2);
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
const endpoint = base+"/workflow-api/v1";
const report = {browser:null,checks:[],screenshots:[],requests:[],unexpected:[]};

async function exercise(browser,width) {
  const context = await browser.newContext({viewport:{width,height:width===390?844:768},locale:"zh-CN"});
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  const $ = selector=>page.locator(selector);
  const click = name=>page.getByRole("button",{name,exact:true}).click();
  const check = (name,truth=true)=>{
    assert.ok(truth,name);
    report.checks.push({width,name});
    console.log(width,name);
  };
  const get = async route=>{
    const r = await context.request.get(endpoint+route);
    assert.ok(r.ok(),await r.text());
    return r.json();
  };
  const send = async (route,data,ok=true)=>{
    const r = await context.request.post(endpoint+route,{data});
    assert.equal(r.ok(),ok,await r.text());
    return r.json();
  };
  const postUI = async (suffix,act,status=true)=>{
    const [response] = await Promise.all([page.waitForResponse(r=>r.url().endsWith(suffix) && r.request().method()==="POST"),act()]);
    assert.equal(response.ok(),status,await response.text());
    await $("#task-inspector[aria-busy]").waitFor({state:"detached"});
    return response.json();
  };
  const screenshot = async (label,selector="#task-inspector")=>{
    const target = $(selector);
    await target.waitFor();
    await $("#toast").waitFor({state:"hidden"});
    const size = await target.evaluate(el=>({
      document:document.documentElement.scrollWidth-document.documentElement.clientWidth,
      region:el.scrollWidth-el.clientWidth,
    }));
    assert.ok(size.document<=1 && size.region<=1,label+": horizontal overflow "+JSON.stringify(size));
    const file = width+"-"+label+".png";
    await target.screenshot({path:path.join(out,file),animations:"disabled"});
    report.screenshots.push({width,label,file,size});
  };
  const monitor = p=>{
    p.on("pageerror",err=>report.unexpected.push(err.message));
    p.on("request",req=>{
      if (req.url().startsWith(endpoint) && req.method()==="POST") {
        report.requests.push({width,path:new URL(req.url()).pathname.replace(/(proj|prj|run|rub|ins|jdg|imp)_[a-zA-Z0-9-]+/g,"$1_ID")});
      }
    });
  };
  monitor(page);
  await context.route("**/*",route=>{
    const url = route.request().url();
    if (url.startsWith(base+"/")) return route.continue();
    report.unexpected.push("Non-local browser request: "+new URL(url).hostname);
    return route.abort();
  });
  let pid;
  const view = async (which,selector)=>{
    await page.goto(base+"/#/proj/"+pid+"/"+which);
    await $(selector).waitFor();
  };
  const inspect = ()=>get("/projects/"+pid+"/inspector");
  const save = ()=>postUI("/inspector/draft",()=>$("#ins-save").click());
  const freeze = async ()=>{
    await $("#ins-confirm").click();
    const record=await postUI("/inspector/confirm",()=>click("确认冻结"));
    await $("#task-inspector .ins-head").filter({hasText:"已冻结"}).waitFor();
    return record;
  };
  const discard = async ()=>{
    await click("放弃草案");
    return postUI("/inspector/discard",()=>$('.modal [data-act="ok"]').click());
  };
  const draftForm = async type=>{
    await $("#task-inspector [data-ins=edit]").click();
    await $("#ins-kind").selectOption(type);
  };
  const waitRun = async id=>{
    for(let index=0;index<100;index++) {
      const run = await get("/runs/"+id);
      if (["failed","completed","cancelled","paused_interrupted","paused_budget"].includes(run.state)) {
        assert.equal(run.state,"completed",JSON.stringify({state:run.state,reason:run.stop_reason,error:run.error}));
        return run;
      }
      await page.waitForTimeout(120);
    }
    throw new Error("Offline run did not complete");
  };
  const fixtures = async type=>{
    const route = "/projects/"+pid;
    const items = Array.from({length:14},(_,i)=>({
      case_id:"fixture"+i,source_group_id:type+"-"+width+"-grp"+i,origin:"synthetic",
      runtime_input:{input:(type==="structured"?"提取订单字段":"核对建议措辞")+"，第 "+i+" 项，示例编号 "+(width*100+i)},
      evaluation_only:{reference:type==="structured" ? JSON.stringify({amount:100+i,sku:"A"}) : i%2?"通过":"退回"}
    }));
    const batch = await send(route+"/imports/preview",{fmt:"jsonl",content:items.map(i=>JSON.stringify(i)).join("\n")});
    assert.equal(batch.valid,items.length,JSON.stringify(batch.errors));
    await send(route+"/imports/"+batch.id+"/commit",{exclude_case_ids:[]});
    for (const [split,from,to] of [["dev",0,8],["select",8,10],["sealed_test",10,14]]) {
      await send(route+"/split",{split,case_ids:items.slice(from,to).map(i=>i.case_id)});
    }
    await send(route+"/manifests/freeze",{seed:42});
  };
  const seed = async type=>{
    const project = await send("/projects",{name:"隔离演示 · "+type+" "+width,task_type:"custom",goal:"减少不准确的输出",
      contract:{label:"示例任务",runtime_fields:[{name:"input"}],evaluation_fields:[{name:"reference"}]}});
    pid = project.id;
    await send("/projects/"+pid+"/prompts",{name:"测试原版",body:"根据 {{input}} 给出正确结果。",variables:["input"],params:{},frozen_segments:[]});
    await fixtures(type);
    await view("evaluate","#task-inspector [data-ins=edit]");
  };
  try {
    async function reviewAndTest(run,active) {
      const path = "/runs/"+run.id;
      await send(path+"/lock",{candidate_id:"baseline"});
      const exam = (await get("/projects/"+pid+"/exam-materials")).items;
      const waiting = await send(path+"/accept",{batch_item_ids:exam.map(item=>item.id)});
      assert.equal(waiting.state,"waiting_human");
      await view("review/"+run.id,"#ins-review");
      check("human review displays only the frozen brief",(await $("#ins-review").innerText()).includes(active.contract.output_protocol));
      await screenshot("09-human-rules","#ins-review");
      const review = await get(path+"/acceptance-review");
      // Deliberately approve incorrect mock outputs: objective checks must still veto them.
      for (const [index,pair] of review.pairs.entries()) {
        for (const side of ["A","B"]) {
          const prefix = `#human-${index}-${side}`;
          await $("#human-reviewer").fill("离线软件验收模拟员");
          await $(prefix+"-usable").selectOption("yes");
          await $(prefix+"-severe").selectOption("no");
          await $(prefix+"-reason").fill("软件验收模拟：刻意全通过，以检验客观规则能否否决。");
          await postUI(`/acceptance-review/${pair.public_id}/${side}`,()=>$(`button[onclick="submitHumanExam(${index},'${side}')"]`).click());
          await $(prefix+"-usable").waitFor({state:"detached"});
        }
      }
      const report = await postUI(path+"/accept",()=>click("全部评审已提交，汇总独立验收报告"));
      await page.waitForURL("**/#/proj/"+pid+"/verify");
      check("objective failures remain vetoed despite yes ratings",report.stats.inspector_binding.hash===active.hash &&
        report.stats.metric_summary.candidate.accuracy===0 && report.stats.candidate_usable_rate===0 && !report.formal_eligible);
      await view("usage","#rel-rep");
      await $("#rel-rep").selectOption(report.id);
      await $("#rel-pv").selectOption(report.candidate_ref);
      check("matching report and candidate still cannot be formally adopted",await $("#rel-active").isDisabled());
      const refused = await send("/projects/"+pid+"/releases",{prompt_version_id:report.candidate_ref,report_ref:report.id,mode:"active"},false);
      check("server independently denies adoption",!!refused.code && !(await get("/projects/"+pid+"/releases")).current);
    }
    async function otherTasks() {
      await seed("structured");
      await draftForm("structured");
      await $("#ins-output").fill("返回 JSON 对象，只包含 sku 和 amount。");
      await $("#ins-hard").fill("金额以元为单位。\n不推测缺失的商品编码。");
      const rows = $(".ins-field");
      await rows.first().locator('input[name="field"]').fill("sku");
      await rows.first().locator('input[name="critical"]').check();
      await click("添加字段");
      await rows.nth(1).locator('input[name="field"]').fill("amount");
      await rows.nth(1).locator('select[name="kind"]').selectOption("number");
      await rows.nth(1).locator('input[name="tolerance"]').fill("0.01");
      await rows.nth(1).locator('input[name="nullable"]').check();
      await click("添加字段");
      await rows.last().locator("button").click();
      await screenshot("07-structured");
      const draft=await save();
      assert.deepEqual(draft.contract.metric.schema.properties.amount.type,["number","null"]);
      check("typed fields, tolerance and critical flags",draft.contract.metric.critical_fields.join(",")==="sku" && draft.contract.metric.tolerances.amount===.01);
      await $("#ins-answer-0").fill("未提供金额则填 null，sku 缺失时拒绝处理。");
      await $("#ins-answer-1").fill("优先使用发票金额，单位元，精确到分。");
      await save();
      const active = await freeze();
      await view("baseline","#bl-rubric");
      const created = await postUI("/runs",()=>click("运行原始测评"));
      const run = await waitRun(created.id);
      check("structured metric reached engine",run.snapshot.inspector_binding.hash===active.hash && run.baseline_metric_summary?.type==="structured");
      await view("run/"+run.id,".stat-hero");
      await $(".ins-metric summary").first().click();
      await screenshot("08a-objective-diagnostic",".ins-metric");
      check("metric insight separates usability and objective evidence",(await $(".ins-metric").first().innerText()).includes("客观准确率不等于人工最终可用率"));
      await reviewAndTest(run,active);
      await seed("content_quality");
      await draftForm("content_quality");
      const first=await save();
      check("content task requires real published protocol",first.issues.length>=2 && await $("#ins-confirm").isDisabled());
      await $("#workflow-create-rubric").click();
      await $("#tp-goal").waitFor();
      await $("#tp-scope").fill("用户的文字建议");
      await $("#tp-usable").fill("建议具体且有输入依据");
      await $("#tp-severe").fill("编造事实");
      await $("#tp-publish").click();
      await $("#content-protocol").filter({hasText:"当前版本已使用统一内容评价协议"}).waitFor();
      await $("#ins-answer-0").fill("指出具体问题并给出一个可执行的改法。");
      await $("#ins-answer-1").fill("出现未经提供的事实要退回。");
      const ready = await save();
      check("linked content standard, no deterministic override",!!ready.contract.rubric_id && ready.contract.metric===null && ready.issues.length===0);
      const contract = await freeze();
      await screenshot("08-content");
      await view("baseline","#bl-rubric");
      const legacy = await waitRun((await postUI("/runs",()=>click("运行原始测评"))).id);
      check("content protocol and Inspector jointly frozen",legacy.snapshot.inspector_id===contract.id && legacy.snapshot.task_protocol_binding.protocol.goal===contract.contract.goal);

    }
    await otherTasks();

    async function calibrationPath() {
      const root = "/projects/"+pid;
      const prompts = (await get(root+"/prompts")).prompts;
      const items = (await get(root+"/items?split=dev")).items;
      const rubric = await get("/rubrics/"+(await inspect()).active.contract.rubric_id);
      const ids = [];
      for (const item of items.slice(0,6)) {
        const response = await send("/prompts/"+prompts[0].id+"/trial",{item_id:item.id,evaluation:false});
        ids.push(response.generation.id);
      }
      for (const [index,id] of ids.entries()) {
        const pair = await send(root+"/pairs",{left_output_id:id,right_output_id:ids[(index+1)%ids.length]});
        const scores = Object.fromEntries(rubric.schema.dimensions.map(dimension=>[dimension.name,[2,0,3,2,2,1][index]]));
        await send("/pairs/"+pair.public_id+"/annotations",{preference:"A",scores});
      }
      await view("judge","#jdg-min-groups");
      await $("#jdg-rubric").selectOption(rubric.id);
      await $("#jdg-min-groups").fill("5");
      await $("#jdg-exact").fill("0.8");
      await $("#jdg-abstain").fill("0.2");
      await $("#jdg-recheck").locator("xpath=ancestor::details/summary").click();
      check("extra model calls are opt-in",!await $("#jdg-recheck").isChecked());
      await $("#jdg-recheck").check();
      await screenshot("10-recheck-policy","#jdg-recheck-parent");
      const judge = await postUI(root+"/judges",()=>click("创建"));
      await $("#jdg-selected option").filter({hasText:"评价器 v"}).first().waitFor({state:"attached"});
      await $("#jdg-selected").selectOption(judge.id);
      await $("#jdg-build").fill(ids[0]);
      await $("#jdg-audit").fill(ids.slice(1).join("\n"));
      const suffix = "/judges/"+judge.id+"/calibrate";
      let posts = 0;
      page.on("request",req=>{if(req.url().endsWith(suffix) && req.method()==="POST") posts++;});
      await click("运行校准");
      await $(".modal").filter({hasText:"额外 10 次"}).waitFor();
      await screenshot("11-recheck-approval",".modal");
      await click("取消");
      check("cancel never posts recheck",posts===0);
      await click("运行校准");
      const result = await postUI(suffix,()=>click("确认并运行校准"));
      const audit = result.metrics.audit.blind_recheck;
      check("ten approved extra checks remain five independent samples",posts===1 && audit.n===5 && audit.extra_judgments===10 && result.metrics.admission.severe_admission!==true);
      check("failing controls do not grant admission",!audit.eligible && !result.metrics.admission.eligible);
      await $("#jdg-feedback details.inspector summary").click();
      const feedback = await $("#jdg-out-card details.inspector").innerText();
      check("recheck blockers give concrete next action",feedback.includes("未能可靠识别") && feedback.includes("改用人工盲评") && !feedback.includes("RECALL_LOW"));
      await screenshot("12-recheck-result","#jdg-out-card details.inspector");
      check("full metrics are optional",!await $("#jdg-out").isVisible());
      await $("#jdg-feedback details:not(.inspector) summary").click();
      check("full metrics stay accessible",(await $("#jdg-out").innerText()).includes("blind_recheck"));
      await view("evaluate","#task-inspector [data-ins=edit]");
      await page.route("**/projects/"+pid+"/inspector",route=>route.fulfill({status:503,json:{code:"TEST_OFFLINE",message:"测试中的临时中断"}}),{times:1});
      await view("baseline","#bl-rubric");
      check("Inspector request failure blocks launch",await $("[data-new-run]").isDisabled() && (await $("#ins-run").innerText()).includes("无法核对"));
      await page.reload();
      await $("#bl-rubric").waitFor();
      check("reload recovers the original frozen plan",!await $("[data-new-run]").isDisabled() && await $("#bl-rubric").inputValue()===rubric.id);
    }
    await calibrationPath();

    async function mainPath() {
      await page.goto(base+"/#/projects");
      await $("#np-name").fill("批次质检演示 "+width);
      await $("#np-label").fill("分类验收");
      await $("#np-goal").fill("减少漏判不合格的批次");
      await $("#np-eval-rows .np-label").fill("审核结论");
      await click("创建项目");
      await page.waitForURL(/#\/proj\/[^/]+\/home$/);
      pid = page.url().match(/#\/proj\/([^/]+)/)[1];
      await view("materials","#mat-prompt");
      await $("#mat-prompt").fill("请按业务规则为 {{input}} 选择一个审核结论。");
      await click("创建初稿版本");
      await page.getByText("已有 1 个版本",{exact:true}).waitFor();
      await view("evaluate","#task-inspector");
      check("six steps, optional on existing flow",await $(".steps .step").count()===6 && (await inspect()).active===null);
      await $("#case-source").fill("batch-demo-ui");
      await $("#case-run-0").fill("抽检的 12 个样本全部达标，无严重错误。");
      await $("#workflow-cases summary").click();
      await $("#case-reference-0").fill("通过");
      await $("#case-origin").selectOption("synthetic");
      await postUI("/split",()=>$("#case-save").click());
      await $("#workflow-cases").filter({hasText:"已有 1 条材料"}).waitFor();
      await postUI("/manifests/freeze",()=>click("确认并冻结当前材料用途"));
      await page.reload();
      await draftForm("classification");
      await $("#ins-labels").fill("通过\n通过");
      await $("#ins-save").click();
      await $("#ins-message").filter({hasText:"至少两个不重复"}).waitFor();
      check("invalid labels blocked before draft",!(await inspect()).draft);
      await $("#ins-labels").fill("通过\n补测\n退回");
      await $("#ins-critical").fill("退回");
      await $("#ins-output").fill("只输出一个允许的分类标签，不附加解释。");
      await $("#ins-hard").fill("严重错误优先退回。\n证据不足时不猜测。");
      await screenshot("01-classification");
      const draft = await save();
      check("two necessary clarifications",draft.assessment.status==="ambiguous" && draft.assessment.questions.length===2);
      check("answer-only field excluded from runtime",draft.contract.metric.reference_field==="reference" && draft.contract.input_fields.join(",")==="input");
      check("pending blocks confirmation, next and rubric writes",await $("#ins-confirm").isDisabled() && await $("#ins-next").isDisabled() && !(await get("/projects/"+pid+"/rubrics")).rubrics.length);
      await screenshot("02-clarification");
      const second = await context.newPage();
      monitor(second);
      second.setDefaultTimeout(8000);
      await second.goto(base+"/#/proj/"+pid+"/baseline");
      await second.locator("#ins-run").waitFor();
      check("direct baseline blocked with recovery",await second.locator("[data-new-run]").isDisabled() && await second.locator("#ins-run a").isVisible());
      await second.goto(base+"/#/proj/"+pid+"/experiment");
      await second.locator("#ex-man").waitFor();
      check("both advanced actions blocked",await second.locator("[data-new-run]:disabled").count()===2);
      await second.goto(base+"/#/proj/"+pid+"/evaluate");
      await second.locator("#ins-answer-0").waitFor();
      await $("#ins-answer-0").fill("发现严重错误先退回，否则再检查能否通过。");
      await $("#ins-answer-1").fill("待定");
      const unresolved=await save();
      check("placeholder is not a business decision",unresolved.assessment.status==="ambiguous" && await $("#ins-confirm").isDisabled());
      await second.locator("#ins-answer-1").fill("另一个窗口的回答");
      await second.locator("#ins-save").click();
      await second.locator("#ins-message").filter({hasText:"项目已变化"}).waitFor();
      check("stale draft never overwrites newer answer",(await inspect()).draft.hash===unresolved.hash);
      await second.close();
      await $("#ins-answer-1").fill("证据不足时输出补测，不臆测未知项。");
      const resolved=await save();
      check("ready after explicit answers",resolved.assessment.status==="resolved" && await $("#ins-confirm").isEnabled());
      await screenshot("03-ready");
      await $("#ins-definition summary").first().click();
      await $("#ins-hard").fill("如有严重错误必须退回。\n证据不足时不猜测。");
      check("unsaved edits prevent freezing",await $("#ins-confirm").isDisabled());
      await save();
      await $("#ins-confirm").click();
      await $(".modal").filter({hasText:"原评价器将失效"}).waitFor();
      await click("取消");
      check("cancel does not publish",!(await inspect()).active);
      const active=await freeze();
      check("frozen record has singly bound rubric",active.current && (await get("/rubrics/"+active.contract.rubric_id)).schema.inspector_metric==="classification");
      await page.reload();
      await $("#task-inspector .ins-head").filter({hasText:"已冻结 v1"}).waitFor();
      await screenshot("04-frozen");
      check("no content-standards confusion",!await $("#content-standards").isVisible() && await $("#ins-next").isEnabled());
      check("workflow recognizes deterministic confirmation",(await get("/projects/"+pid+"/progress")).current==="baseline");
      await $("#ins-next").click();
      await $("#bl-rubric").waitFor();
      check("baseline rubric and budget bound",await $("#bl-rubric").isDisabled() && await $("#bl-rubric").inputValue()===active.contract.rubric_id && await $("#exec-budget-mode").isDisabled());
      const oldLimit=await $("#exec-total_limit").inputValue();
      await $("#exec-total_limit").fill(String(+active.contract.budget.total_limit+1));
      await click("运行原始测评");
      await $("#toast").filter({hasText:"不能超过冻结上限"}).waitFor();
      check("over-budget run not sent",!(await get("/projects/"+pid+"/runs")).runs.length);
      await $("#exec-total_limit").fill(oldLimit);
      const created=await postUI("/runs",()=>click("运行原始测评"));
      const run=await waitRun(created.id);
      check("real mock baseline bound to approved plan",run.snapshot.inspector_id===active.id && run.snapshot.inspector_binding.hash===active.hash &&
        run.snapshot.models.evaluation.metric.type==="classification" && run.snapshot.acceptance.evaluation_source==="human");
      check("baseline advances six-step flow",(await get("/projects/"+pid+"/progress")).current==="optimize");
      await view("optimize","#op-final-eval");
      check("model cannot waive human veto",await $("#op-final-eval").isDisabled() && await $("#op-final-eval").inputValue()==="human");
      await $("#op-selection").selectOption("explore");
      await $("#op-rounds").fill("1");
      const started=await postUI("/runs",()=>click("启动自动优化"));
      const optimized=await waitRun(started.id);
      check("mock optimization retained binding",optimized.snapshot.inspector_binding.hash===active.hash);
      await view("experiment","#ex-man");
      check("advanced fields cannot replace contract",await $("#ex-man").isDisabled() && await $("#ex-rubric").isDisabled() && await $("#ex-final-eval").isDisabled());
      const preflight=await postUI("/runs/validate",()=>click("校验并预估"));
      check("advanced validation retained binding",preflight.snapshot.inspector_id===active.id);
      const forged=structuredClone(preflight.snapshot);
      forged.acceptance.evaluation_source="model";
      const denied=await send("/projects/"+pid+"/runs/validate",forged,false);
      check("server rejects model override",denied.code==="inspector_mismatch");
      await view("usage","#rel-active");
      check("no formal adoption from synthetic baseline",await $("#rel-active").isDisabled() && !(await get("/projects/"+pid+"/releases")).current);
      await view("evaluate","#task-inspector [data-ins=edit]");
      await draftForm("classification");
      await $("#ins-family").selectOption("rate_gate");
      const proposed=await save();
      check("rate policy asks one synthetic boundary",proposed.assessment.candidate_count===620 && proposed.assessment.questions.length===1);
      await screenshot("05-boundary");
      await $('input[name="boundary"]').first().check();
      const narrowed=await save();
      check("answer narrows rule set",narrowed.assessment.remaining_count<620);
      await $("#ins-questions details summary").first().click();
      const undone=await postUI("/inspector/draft",()=>click("撤回上次判断并重新检查"));
      check("undo recalculates original policy",undone.assessment.remaining_count===620);
      const restored=await discard();
      check("discard preserves frozen v1",restored.active.hash===active.hash && !restored.draft);
      await view("materials","#mat-goal");
      await $("#mat-goal").fill("优先判断来源缺失的批次");
      await click("保存优化目标");
      await $("#goal-status").filter({hasText:"已保存"}).waitFor();
      await view("baseline","#bl-rubric");
      check("changed goal blocks old rules",await $("[data-new-run]").isDisabled() && !(await inspect()).active.current);
      await screenshot("06-stale","#ins-run");
      await view("verify","#acc-run");
      check("stale plan blocks independent exam",await $("[data-new-run]").isDisabled());
    }
    await mainPath();
    assert.deepEqual(report.unexpected,[]);
  } catch (e) {
    console.error("Last URL:",page.url(),"toast:",await $("#toast").textContent().catch(()=>""));
    console.error("Inline message:",await $("#ins-message").count()?await $("#ins-message").innerText():"");
    console.error("Page errors:",report.unexpected);
    await page.screenshot({path:path.join(out,width+"-failure.png")});
    throw e;
  } finally { await context.close(); }
}
(async ()=>{
  const browser = await chromium.launch({executablePath,headless:true});
  try {
    report.browser=browser.version();
    for (const width of [1366,390]) await exercise(browser,width);
    console.log("PASS",report.checks.length,"checks;",report.screenshots.length,"screenshots");
  } finally {
    fs.writeFileSync(path.join(out,"inspector-results.json"),JSON.stringify(report,null,2));
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
