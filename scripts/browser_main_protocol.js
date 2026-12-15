const assert = require('node:assert/strict');
const {chromium} = require('playwright-core');

(async () => {
  const [base, executablePath, pid, oldRubric, screenshot, adoptionPid, examRid] = process.argv.slice(2);
  assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/);
  const browser = await chromium.launch({executablePath, headless:true});
  const page = await browser.newPage({viewport:{width:390,height:844}});
  const errors = [];
  const httpErrors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('response', async response => {
    if(response.status() >= 400 && response.url().startsWith(base+'/workflow-api/'))
      httpErrors.push({status:response.status(),path:new URL(response.url()).pathname,body:await response.text()});
  });
  const api = async path => {
    const response = await page.request.get(`${base}/workflow-api/v1${path}`);
    assert.ok(response.ok(), await response.text());
    return response.json();
  };
  try {
    await page.goto(`${base}/#/proj/${pid}/evaluate`);
    await page.getByRole('heading', {name:'约定这轮怎样算改好了',exact:true}).waitFor();
    await page.locator('#tp-goal').fill('减少不满足任务要求的输出');
    await page.locator('#tp-scope').fill('本项目的真实文本点评材料');
    await page.locator('#tp-usable').fill('每项达到明确门槛，严重错误单独阻断');
    await page.locator('#content-protocol').getByText('最终验证的判定计划',{exact:true}).click();
    await page.locator('#tp-regression').fill('25');
    for (const select of await page.locator('[id^="tp-threshold-"]').all()) await select.selectOption('3');
    await page.locator('#content-protocol').screenshot({path:screenshot.replace(/\.png$/, '-form.png')});
    await page.locator('#tp-publish').click();
    let rubric;
    for (let n=0; n<60; n++) {
      const values = (await api(`/projects/${pid}/rubrics`)).rubrics;
      rubric = values.find(value => value.status === 'published' && value.schema.task_protocol);
      if (rubric) break;
      await page.waitForTimeout(100);
    }
    assert.ok(rubric, 'UI must publish the executable protocol');
    assert.equal(rubric.schema.task_protocol.max_regression_fraction,.25);
    assert.equal((await api(`/rubrics/${oldRubric}`)).schema.task_protocol, undefined);
    for(const [role,model] of [['generation','ui-gen'],['evaluation','ui-eval'],['optimizer','ui-opt']]) {
      const response=await page.request.put(`${base}/workflow-api/v1/settings/connections`,{data:{id:'ui-'+role,name:'隔离演示-'+role,provider:'mock',model}});
      assert.ok(response.ok());
    }
    await page.goto(`${base}/#/proj/${pid}/baseline`);
    await page.getByRole('button', {name:'运行原始测评',exact:true}).waitFor();
    await page.locator('#exec-generation-conn').selectOption('ui-generation');
    await page.locator('#exec-evaluation-conn').selectOption('ui-evaluation');
    await page.locator('#exec-optimizer-conn').selectOption('ui-optimizer');
    await page.locator('#exec-optimizer-conn').locator('..').getByText('改提示词的调用参数',{exact:true}).click();
    await page.locator('#exec-optimizer-temperature').fill('0.3');
    await page.locator('#exec-total_limit').fill('3000000');
    await page.locator('#exec-save').click();
    await page.locator('#exec-status').filter({hasText:'已保存'}).waitFor();
    await page.reload();
    assert.equal(await page.locator('#exec-generation-conn').inputValue(),'ui-generation');
    assert.equal(await page.locator('#exec-total_limit').inputValue(),'3000000');
    assert.equal(await page.locator('#bl-rubric').inputValue(), rubric.id, 'Newly published criteria must be selected by default');
    await page.getByRole('button', {name:'运行原始测评',exact:true}).click();
    let run;
    for (let n=0; n<100; n++) {
      run = (await api(`/projects/${pid}/runs`)).runs[0];
      if (run && ['completed','failed'].includes(run.state)) break;
      await page.waitForTimeout(100);
    }
    assert.equal(run.state, 'completed');
    assert.equal(run.snapshot.models.generation.connection_id,'ui-generation');
    assert.equal(run.snapshot.models.evaluation.model,'ui-eval');
    assert.equal(run.snapshot.models.optimizer.params.temperature,.3);
    assert.equal(run.snapshot.budget.total_limit,3000000);
    assert.equal(run.snapshot.task_protocol_binding.protocol.goal, '减少不满足任务要求的输出');
    await page.goto(`${base}/#/proj/${pid}/run/${run.id}`);
    await page.getByText('基线直接可用率', {exact:true}).waitFor();
    await page.getByText('按已冻结内容协议评价：', {exact:false}).waitFor();
    await page.reload();
    await page.getByText('基线直接可用率', {exact:true}).waitFor();
    await page.locator('#toast').waitFor({state:'hidden'});
    await page.evaluate(()=>window.scrollTo(0,0));
    await page.screenshot({path:screenshot,fullPage:true});
    assert.equal(await page.locator('#nav').getByRole('link', {name:'决定是否使用',exact:true}).count(), 1);
    await page.goto(`${base}/#/proj/${pid}/optimize`);
    assert.equal(await page.locator('#exec-optimizer-model').inputValue(),'ui-opt');
    await page.locator('#op-rounds').fill('1');
    await page.getByRole('button', {name:'启动自动优化',exact:true}).click();
    let search;
    for (let n=0;n<150;n++) {
      search=(await api(`/projects/${pid}/runs`)).runs.find(item=>item.id !== run.id);
      if(search && ['completed','failed'].includes(search.state)) break;
      await page.waitForTimeout(100);
    }
    assert.equal(search.state,'completed');
    assert.equal(search.snapshot.models.optimizer.connection_id,'ui-optimizer');
    await page.goto(`${base}/#/proj/${pid}/decide`);
    await page.locator('#decision-keep').waitFor();
    await page.locator('#decision-keep').click();
    await page.locator('#decision-saved').waitFor();
    await page.reload();
    await page.locator('#decision-saved').waitFor();
    const workflow=await api(`/projects/${pid}/progress`);
    assert.equal(workflow.steps.length,6);
    assert.equal(workflow.decision.decision,'keep_original');
    assert.equal((await api(`/projects/${pid}/releases`)).current,null);
    await page.setViewportSize({width:390,height:844});
    await page.locator('#decision-saved').waitFor();
    await page.evaluate(()=>window.scrollTo(0,0));
    await page.screenshot({path:screenshot.replace(/\.png$/, '-decision-mobile.png'),fullPage:true});
    const changedGoal='只给有输入依据的具体建议，避免虚构事实';
    await page.goto(`${base}/#/proj/${pid}/materials`);
    await page.locator('#mat-goal').fill(changedGoal);
    await page.getByRole('button',{name:'保存优化目标',exact:true}).click();
    await page.locator('#goal-status').filter({hasText:'请到第二步确认并发布新协议'}).waitFor();
    const pendingGoal=await api(`/projects/${pid}/progress`);
    assert.equal(pendingGoal.goal_confirmation_required,true);
    assert.equal(pendingGoal.current,'confirm_eval');
    assert.equal(pendingGoal.decision.id,workflow.decision.id,'Changing goals must preserve historical decisions');
    await page.goto(`${base}/#/proj/${pid}/evaluate`);
    await page.locator('#tp-goal-changed').waitFor();
    assert.equal(await page.locator('#tp-goal').inputValue(),changedGoal);
    await page.locator('#tp-publish').click();
    let revised;
    for(let n=0;n<60;n++) {
      revised=(await api(`/projects/${pid}/rubrics`)).rubrics.find(value=>value.status==='published' && value.schema.goal_binding?.revision===1);
      if(revised) break;
      await page.waitForTimeout(100);
    }
    assert.ok(revised,'A changed goal must receive a new confirmed protocol');
    assert.equal(revised.schema.task_protocol.goal,changedGoal);
    assert.equal((await api(`/rubrics/${rubric.id}`)).hash,rubric.hash,'The original protocol must stay immutable');
    const refreshedGoal=await api(`/projects/${pid}/progress`);
    assert.equal(refreshedGoal.goal_confirmation_required,false);
    assert.equal(refreshedGoal.current,'baseline');
    assert.equal(refreshedGoal.run_id,null,'The new goal must not inherit the old search cycle');
    await page.reload();
    assert.equal(await page.locator('#tp-goal').inputValue(),changedGoal);
    await page.setViewportSize({width:390,height:844});
    await page.goto(`${base}/#/projects`);
    await page.locator('#np-name').fill('从空项目开始的真实表单验收');
    await page.locator('#np-label').fill('文字点评');
    await page.locator('#np-goal').fill('减少空泛建议');
    await page.getByRole('button',{name:'创建项目',exact:true}).click();
    await page.waitForURL(/#\/proj\/[^/]+\/home$/);
    const freshId=page.url().match(/#\/proj\/([^/]+)/)[1];
    await page.goto(`${base}/#/proj/${freshId}/materials`);
    await page.locator('#exam-family summary').click();
    await page.locator('#family-other').selectOption(adoptionPid);
    await page.locator('#family-reason').fill('隔离UI测试：字段结构不同，确认属于同一业务');
    await page.locator('#family-confirm').check();
    const familyLinked=page.waitForResponse(response=>response.url().endsWith(`/projects/${freshId}/exam-family/link`) && response.request().method()==='POST');
    await page.getByRole('button',{name:'关联检验族并保留全部已用次数',exact:true}).click();
    assert.ok((await familyLinked).ok());
    await page.reload();
    assert.equal((await api(`/projects/${freshId}/exam-family`)).family_id,(await api(`/projects/${adoptionPid}/exam-family`)).family_id);
    await page.locator('#mat-prompt').fill('根据 {{input}} 给出有依据的具体建议。');
    await page.getByRole('button',{name:'创建初稿版本',exact:true}).click();
    await page.getByText('已有 1 个版本',{exact:true}).waitFor();
    await page.goto(`${base}/#/proj/${freshId}/evaluate`);
    await page.locator('#workflow-create-rubric').click();
    await page.locator('#tp-goal').waitFor();
    await page.locator('#case-source').fill('source-001');
    await page.locator('#case-run-0').fill('解释一个真实问题');
    assert.equal(await page.locator('[id^="case-run-"]').count(),1,'Custom projects must not force teaching-specific fields');
    await page.locator('#case-save').click();
    for(let i=0;i<50;i++) {
      if((await api(`/projects/${freshId}/items`)).total === 1) break;
      await page.waitForTimeout(100);
    }
    assert.equal((await api(`/projects/${freshId}/items`)).total,1);
    const frozen=page.waitForResponse(response=>response.url().endsWith(`/projects/${freshId}/manifests/freeze`) && response.request().method()==='POST');
    await page.getByRole('button',{name:'确认并冻结当前材料用途',exact:true}).click();
    assert.ok((await frozen).ok());
    await page.goto(`${base}/#/proj/${freshId}/evaluate`);
    // Freeze refreshes the same route asynchronously. Start from its persisted
    // state before filling a new form, so an older refresh cannot erase edits.
    await page.reload();
    await page.locator('#tp-scope').waitFor();
    await page.locator('#tp-scope').fill('真实文字点评');
    await page.locator('#tp-usable').fill('信息准确且建议可执行');
    await page.locator('#tp-severe').fill('编造未提供的事实');
    await page.locator('#tp-publish').click();
    for(let i=0;i<50;i++) {
      if((await api(`/projects/${freshId}/progress`)).current === 'baseline') break;
      await page.waitForTimeout(100);
    }
    assert.equal((await api(`/projects/${freshId}/progress`)).current,'baseline',JSON.stringify({httpErrors,toast:await page.locator('#toast').innerText()}));
    await page.goto(`${base}/#/proj/${adoptionPid}/review/${examRid}`);
    await page.locator('#human-reviewer').waitFor();
    const review=await api(`/runs/${examRid}/acceptance-review`);
    for(let index=0;index<review.pairs.length;index++) {
      const pair=review.pairs[index];
      assert.notEqual(pair.sides.A.text.length,pair.sides.B.text.length);
      // Synthetic reviewer policy for software validation, not actual business evidence.
      const winner=pair.sides.A.text.length > pair.sides.B.text.length ? 'A':'B';
      for(const side of ['A','B']) {
        const prefix=`#human-${index}-${side}`;
        await page.locator('#human-reviewer').fill('离线浏览器验收模拟评审人');
        await page.locator(prefix+'-usable').selectOption(side===winner?'yes':'no');
        await page.locator(prefix+'-severe').selectOption('no');
        await page.locator(prefix+'-reason').fill('软件测试模拟判断：使用预设的较完整输出作为可用结果，不代表真实业务收益');
        const submitted=page.waitForResponse(response=>response.url().endsWith(`/acceptance-review/${pair.public_id}/${side}`) && response.request().method()==='POST');
        await page.locator(`button[onclick="submitHumanExam(${index},'${side}')"]`).click();
        assert.ok((await submitted).ok());
        await page.locator(prefix+'-usable').waitFor({state:'detached'});
      }
    }
    await page.getByRole('button',{name:'全部评审已提交，汇总独立验收报告',exact:true}).click();
    await page.waitForURL(`**/#/proj/${adoptionPid}/verify`);
    const reports=(await api(`/projects/${adoptionPid}/reports`)).reports;
    assert.equal(reports[0].decision,'trial_improvement');
    assert.equal(reports[0].evidence_grade,'demo');
    assert.equal(reports[0].formal_eligible,false);
    await page.goto(`${base}/#/proj/${adoptionPid}/decide`);
    await page.locator('#decision-adopt').waitFor();
    assert.equal(await page.locator('#decision-adopt').isEnabled(),false);
    // A stale submission must not accidentally enable the formal release button.
    await page.route(`**/projects/${adoptionPid}/workflow/decision`, route=>route.fulfill({
      status:409, json:{code:'WORKFLOW_CONTEXT_CHANGED',message:'并发操作，请检查最新状态'}
    }), {times:1});
    await page.locator('#decision-trial').click();
    await page.locator('#toast').filter({hasText:'WORKFLOW_CONTEXT_CHANGED'}).waitFor();
    assert.equal(await page.locator('#decision-adopt').isEnabled(),false);
    assert.equal(await page.locator('#decision-trial').isEnabled(),true);
    await page.locator('#decision-trial').click();
    await page.locator('#decision-saved').waitFor();
    await page.reload();
    await page.locator('#decision-saved').waitFor();
    const releases=await api(`/projects/${adoptionPid}/releases`);
    assert.equal(releases.current,null);
    assert.equal(releases.history[0].status,'trial');
    assert.equal(releases.history[0].prompt_version_id,reports[0].candidate_ref);
    assert.equal((await api(`/projects/${adoptionPid}/progress`)).decision.decision,'save_trial');
    await page.screenshot({path:screenshot.replace(/\.png$/, '-adopt.png'),fullPage:true});
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= window.innerWidth), 'Mobile page must not require horizontal page scrolling');
    await page.getByRole('link',{name:'把本轮验收观察转入下一轮开发 →',exact:true}).click();
    await page.locator('#learning-problem-0').fill('UI_LEARNING:后续需要增加事实核对');
    await page.locator('#learning-expected-0').fill('先核查提供的材料，再给建议');
    await page.locator('#learning-confirm-0').check();
    await page.locator('#learning-transfer-0').click();
    await page.locator('#learning-saved-0').waitFor();
    await page.reload();
    await page.locator('#learning-saved-0').waitFor();
    const learned=(await api(`/projects/${adoptionPid}/reports/${reports[0].id}/learning`)).items[0].transfer;
    assert.ok(learned.development_item_id);
    await page.goto(`${base}/#/proj/${adoptionPid}/decide`);
    await page.getByRole('button',{name:'准备下一轮材料与标准 →',exact:true}).click();
    await page.locator('#case-source').waitFor();
    await page.locator('#case-source').fill('independent-round-two');
    await page.locator('#case-run-0').fill('第二轮全新独立业务问题');
    await page.locator('#case-run-1').fill('第二轮全新作答');
    await page.locator('#case-run-2').fill('初中');
    await page.locator('#case-purpose').selectOption('sealed_test');
    const caseSaved=page.waitForResponse(response=>response.url().endsWith(`/projects/${adoptionPid}/split`) && response.request().method()==='POST');
    await page.locator('#case-save').click();
    assert.ok((await caseSaved).ok());
    await page.goto(`${base}/#/proj/${adoptionPid}/evaluate`);
    const nextFrozen=page.waitForResponse(response=>response.url().endsWith(`/projects/${adoptionPid}/manifests/freeze`) && response.request().method()==='POST');
    await page.getByRole('button',{name:'确认并冻结当前材料用途',exact:true}).click();
    assert.ok((await nextFrozen).ok());
    await page.goto(`${base}/#/proj/${adoptionPid}/optimize`);
    await page.locator('#op-rounds').fill('1');
    await page.getByRole('button',{name:'启动自动优化',exact:true}).click();
    let second;
    for(let n=0;n<100;n++) {
      second=(await api(`/projects/${adoptionPid}/runs`)).runs[0];
      if(second.id !== examRid && ['completed','failed'].includes(second.state)) break;
      await page.waitForTimeout(100);
    }
    assert.equal(second.state,'completed');
    assert.notEqual(second.id,examRid);
    assert.ok(second.snapshot.data.dev_item_ids.includes(learned.development_item_id));
    assert.ok(second.snapshot.development_feedback.some(entry=>entry.problem==='UI_LEARNING:后续需要增加事实核对'));
    await page.goto(`${base}/#/proj/${adoptionPid}/run/${second.id}`);
    await page.getByRole('button',{name:'锁定为待验证',exact:true}).first().click();
    await page.getByText('已锁定',{exact:true}).waitFor();
    await page.goto(`${base}/#/proj/${adoptionPid}/verify`);
    await page.locator('#exam-batch .exam-source').first().waitFor();
    for(const choice of await page.locator('#exam-batch .exam-source').all()) await choice.check();
    await page.getByRole('button',{name:'发起独立验证（解封测试集）',exact:true}).click();
    let job;
    for(let n=0;n<100;n++) {
      job=(await api(`/runs/${second.id}/acceptance-job`)).job;
      if(job?.state==='waiting_human') break;
      await page.waitForTimeout(100);
    }
    assert.equal(job.state,'waiting_human');
    assert.equal(job.family_index,2);
    assert.equal(job.case_count,1);
    assert.equal((await api(`/projects/${adoptionPid}/releases`)).current,null);
    assert.deepEqual(errors, []);
    console.log('PASS: complete narrow-screen UI operations; protocol form, immutable version, physical mock baseline/search, six steps, durable decisions; empty custom project prompt/case/freeze/protocol; simulated blind review permits trial only; explicit learning transfer survives reload and enters next run feedback; next-round new source/freeze/search/lock/exam uses family index 2 and only new material while active pointer stays empty; no page-wide horizontal scrolling or JS errors');
  } catch (error) {
    console.error(await page.locator('body').innerText(), errors);
    await page.screenshot({path:screenshot.replace(/\.png$/, '-failure.png'),fullPage:true});
    throw error;
  } finally {
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
