/* Real loopback UI regression. Run only against an owned temporary lite DB. */
const assert = require('node:assert/strict');
const {chromium} = require('playwright-core');

(async () => {
  const [base, executablePath, pid, rid, candidate, screenshot] = process.argv.slice(2);
  assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/);
  const browser = await chromium.launch({executablePath, headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 960}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(`${base}/#/run/${rid}`);
    try {
      await page.getByRole('heading', {name: '考试结果', exact: true}).waitFor({timeout: 10000});
    } catch (error) {
      await page.screenshot({path: screenshot.replace(/\.png$/, '-failure.png'), fullPage: true});
      console.error(await page.locator('body').innerText(), errors);
      throw error;
    }
    await page.getByText('当前轻量入口尚未绑定完整', {exact: false}).waitFor();
    assert.ok(!(await page.locator('#app').innerText()).includes('新版确实更好'));
    await page.getByRole('button', {name: '自行设为使用版（未验证）', exact: true}).click();
    const confirmation = page.getByRole('dialog', {name: '自行设为使用版？'});
    await confirmation.getByRole('button', {name: '设为使用版（未验证）', exact: true}).click();
    await page.waitForURL(`**/#/prompt/${pid}`);
    await page.getByRole('heading', {name: /使用中.*未独立验证/}).waitFor();
    assert.ok(!(await page.locator('#app').innerText()).includes('旧版确实更好'));
    const detail = await (await page.request.get(`${base}/api/prompts/${pid}`)).json();
    assert.equal(detail.prompt.official_version_id, Number(candidate));
    assert.equal(detail.prompt.verification_status, 'unverified');
    const options = await (await page.request.get(`${base}/api/use/options`)).json();
    assert.match(options.options.find(item => item.id === Number(pid)).version_label, /未独立验证/);
    await page.locator('#toast').waitFor({state: 'hidden'});
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({path: screenshot, fullPage: true});
    await page.setViewportSize({width: 390, height: 844});
    await page.getByRole('heading', {name: /使用中.*未独立验证/}).waitFor();
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({path: screenshot.replace(/\.png$/, '-mobile.png'), fullPage: true});
    assert.deepEqual(errors, []);
    console.log('PASS: evidence scope, manual adoption, durable pointer, daily-use label, legacy claims, desktop/mobile, no JS errors');
  } finally {
    await browser.close();
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
