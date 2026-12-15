"""Regression: stale Lite reads must never overwrite the newest editor.

Run with Playwright and an installed Chromium: python prompt-lab/tests/browser_navigation_races.py
--browser /path/to/chromium. Uses a temporary DB, real HTTP and the local mock infrastructure.
"""
import argparse
import asyncio
from pathlib import Path

from playwright.async_api import async_playwright, expect

from browser_layout import local_app


async def exercise(chromium, browser_path, base, out):
    browser = await chromium.launch(executable_path=browser_path, headless=True)
    try:
        setup = await browser.new_page()
        response = await setup.request.post(
            base + "/api/prompts", data={"name": "迟到路由回归", "content": "甲版本原文"})
        assert response.ok, await response.text()
        init = await response.json()
        pid, version_a = init["prompt_id"], init["version_id"]
        response = await setup.request.post(
            f"{base}/api/prompts/{pid}/versions", data={"content": "乙版本原文", "note": "测试历史切换"})
        assert response.ok, await response.text()
        versions = await (await setup.request.get(f"{base}/api/prompts/{pid}")).json()
        version_b = versions["versions"][-1]["id"]
        assert version_a != version_b
        await setup.close()

        paths = [
            ("历史版本跨页", "version", f"prompts/{pid}/versions/{version_a}", "new", False),
            ("历史请求乱序", "version", f"prompts/{pid}/versions/{version_a}", "version", False),
            ("同路由往返", "version", f"prompts/{pid}/versions/{version_a}", "back", False),
            ("迟到错误不打扰新页", "version", f"prompts/{pid}/versions/{version_a}", "new", True),
            ("设置读取跨页", "settings", "settings", "new", False),
            ("账本读取跨页", "ledger", "ledger", "settings", False),
            ("首页读取跨页", "home", "prompts", "new", False),
        ]
        failures = []
        for index, (label, initial, delayed, target, fail_request) in enumerate(paths, 1):
            page = await browser.new_page(viewport={"width": 390, "height": 844}, locale="zh-CN")
            page.set_default_timeout(4500)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            pending, release, replied = asyncio.Event(), asyncio.Event(), asyncio.Event()
            want = f"{base}/api/{delayed}"

            async def intercept(route):
                req = route.request
                if not req.url.startswith(base + "/") or req.method != "GET":
                    errors.append(f"unexpected request: {req.method} {req.url}")
                    await route.abort()
                    return
                if req.url == want and not pending.is_set():
                    pending.set()
                    await asyncio.wait_for(release.wait(), 10)
                    if fail_request:
                        await route.fulfill(status=503, json={"message": "延迟测试失败"})
                        return
                await route.continue_()

            def response(resp):
                if resp.url == want and pending.is_set() and release.is_set():
                    replied.set()

            await page.route("**/*", intercept)
            page.on("response", response)
            try:
                if initial == "version":
                    await page.goto(f"{base}/#/prompt/{pid}", wait_until="domcontentloaded")
                    await page.get_by_role("link", name="查看", exact=True).first.click()
                else:
                    await page.goto(f"{base}/#/{initial if initial != 'home' else ''}", wait_until="domcontentloaded")
                await asyncio.wait_for(pending.wait(), 4)
                if target == "back":
                    await page.locator("#nav [data-nav=new]").click()
                    await page.locator("#np-name").wait_for()
                    await page.go_back()
                    await page.locator(".version-table").wait_for()
                if target in {"version", "back"}:
                    await page.get_by_role("link", name="查看", exact=True).last.click()
                    await expect(page.locator(".prompt-box")).to_have_text("乙版本原文")
                    await page.get_by_role("button", name="手动改一版", exact=False).click()
                    form = page.locator("#ver-content")
                else:
                    await page.locator(f"#nav [data-nav={target}]").click()
                    form = page.locator("#np-name" if target == "new" else "#st-model")
                draft = "这份新输入还没保存"
                await form.fill(draft)
                release.set()
                await asyncio.wait_for(replied.wait(), 5)
                await page.wait_for_load_state("networkidle")
                # Wait for any response body parsing and the next paint, not a fixed delay.
                await page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                await expect(form).to_have_value(draft)
                if target in {"version", "back"}:
                    await expect(page.locator(".prompt-box")).to_have_text("乙版本原文")
                await expect(page.locator("#toast")).to_be_hidden()
                assert not errors, errors
                print("PASS", label, flush=True)
            except Exception as e:
                failures.append((label, str(e)))
                print("FAIL", label, str(e).splitlines()[0], flush=True)
            finally:
                release.set()
                if out:
                    await page.screenshot(path=out / f"{index:02}.png", animations="disabled")
                await page.close()
        assert not failures, failures
        print(f"PASS Lite navigation races: {len(paths)} scenarios", flush=True)
    finally:
        await browser.close()


async def run(path, base, out):
    async with async_playwright() as pw:
        await exercise(pw.chromium, path, base, out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with local_app() as (base, _mock):
        asyncio.run(run(args.browser, base, args.out))
