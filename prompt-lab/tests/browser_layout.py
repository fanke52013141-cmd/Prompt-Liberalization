"""Lite UI regression, isolated local app and bundled mock LLM, no provider credentials.

Run: python prompt-lab/tests/browser_layout.py --browser /path/to/chromium [--out screenshots]
Requires Python Playwright only for this test, not for running the Lite product.
"""
import argparse
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

from playwright.sync_api import sync_playwright

import mock_llm

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def local_app():
    with tempfile.TemporaryDirectory(prefix="lite-ui-") as data, \
            ThreadingHTTPServer(("127.0.0.1", 0), mock_llm.Handler) as mock:
        threading.Thread(target=mock.serve_forever, args=(.02,), daemon=True).start()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "server.py"), "--no-browser", "--port", str(port)],
            env=dict(os.environ, PROMPT_LAB_DATA=data, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1"),
            stdout=subprocess.DEVNULL,
        )
        try:
            local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for _ in range(120):
                if proc.poll() is not None:
                    raise RuntimeError("Isolated Lite app exited")
                try:
                    with local.open(base + "/api/state", timeout=1):
                        break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError("Isolated Lite app did not start")
            yield base, f"http://127.0.0.1:{mock.server_port}/v1"
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            mock.shutdown()


MEASURE = """()=>{
    const faults=[];
    if(document.documentElement.scrollWidth>innerWidth) faults.push('viewport');
    for(const el of document.querySelectorAll('button,.btn,.nav a,input,select,textarea,summary')) {
        if(!el.getClientRects().length) continue;
        const r=el.getBoundingClientRect(), s=getComputedStyle(el);
        const id=el.id||el.name||el.innerText.slice(0,20);
        if(r.left < -1 || r.right > innerWidth+1 ||
           (!el.matches('input,textarea') && el.scrollWidth > el.clientWidth+1)) faults.push(['overflow',id]);
        if(!el.matches('input[type=checkbox]') && r.height < (innerWidth<=760?44:32)) faults.push(['small',id]);
        if(el.matches('input,select,textarea') && !el.labels.length && !el.getAttribute('aria-label'))
            faults.push(['missing label',id]);
        if(el.matches('select') && !(s.textAlign==='left' && s.backgroundPosition.includes('right') &&
           parseFloat(s.paddingRight)>=32 && parseFloat(s.paddingLeft)>=10)) faults.push(['chevron',id]);
        if(el.matches('button.opt') && el.getAttribute('aria-pressed')!==String(el.classList.contains('sel')))
            faults.push(['selection',id]);
    }
    return faults;
}"""


def exercise(page, base, mock, width, out):
    errors = []
    screens = []
    page.set_default_timeout(12000)
    page.on("pageerror", lambda err: errors.append(str(err)))

    def restrict(route):
        if route.request.url.startswith(base + "/"):
            route.continue_()
        else:
            errors.append("Unexpected non-local browser request")
            route.abort()

    def check(name, selector):
        page.locator(selector).first.wait_for()
        faults = page.evaluate(MEASURE)
        assert not faults, (width, name, faults)
        screens.append(name)
        if out:
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=out / f"lite-{name}-{width}.png", full_page=True, animations="disabled")

    def nav(key):
        page.locator(f'#nav [data-nav="{key}"]').press("Enter")

    page.route("**/*", restrict)
    page.goto(base + "/")
    check("01-home", ".empty")
    nav("use")
    check("02-empty-use", '.empty:has-text("还没有提示词")')
    nav("exams")
    check("03-empty-exams", '.empty:has-text("还没有待考试")')
    nav("new")
    check("04-new", "#np-name")
    inputs, references = page.locator('[name="ex-in"]'), page.locator('[name="ex-ref"]')
    inputs.first.fill("甲")
    references.first.fill("甲参考")
    inputs.nth(2).fill("丙")
    references.nth(2).fill("丙参考")
    page.get_by_role("button", name="＋ 再加一个例子").press("Enter")
    assert inputs.last.evaluate("e=>e===document.activeElement")
    assert page.locator(".example-number").all_text_contents() == ["1", "2", "3", "4"]
    page.get_by_role("button", name="删除例子 2").press("Enter")
    assert page.locator(".example-number").all_text_contents() == ["1", "2", "3"]
    assert inputs.evaluate_all("es=>es.map(e=>e.value)") == ["甲", "丙", ""]
    assert references.evaluate_all("es=>es.map(e=>e.value)") == ["甲参考", "丙参考", ""]
    assert inputs.nth(1).evaluate("e=>e===document.activeElement")

    nav("settings")
    check("05-settings", "#st-key")
    page.get_by_role("button", name="按金额", exact=False).press("Space")
    check("06-money", "#st-cap-m")
    page.get_by_role("button", name="按次数", exact=False).press("Enter")
    page.wait_for_selector("#st-cap-r")
    page.fill("#st-base", mock)
    page.fill("#st-key", "sk-test")  # Only the bundled loopback mock accepts this literal.
    page.fill("#st-model", "offline-fixture")
    page.get_by_role("button", name="测试连接").click()
    page.wait_for_selector("#test-result span")
    page.get_by_role("button", name="保存设置").click()
    page.wait_for_selector(".badge.official")

    nav("new")
    page.fill("#np-name", "客服回复 · 退换货说明")
    page.fill("#np-content", "按照售后政策，回复顾客提出的问题。\n用户消息：{输入}")
    inputs.first.fill("包裹明天才能送达，我能换地址吗？")
    inputs.nth(1).fill("鞋码偏小，有可以替换的尺码吗？")
    references.first.fill("已发出后需联系承运商。")
    page.get_by_role("button", name="创建并开始", exact=False).click()
    check("07-rating", '[data-role="usable"]')
    page.locator("details summary").first.press("Enter")
    assert page.locator("details").first.evaluate("e=>!e.open")
    page.locator("details summary").first.press("Enter")
    for i in range(2):
        row = page.locator('[data-role="usable"]').nth(i)
        row.locator('button[data-v="minor"]').press("Space")
        page.locator('[data-role="note"]').nth(i).fill("先核对政策，不确定时说明原因。")
    page.get_by_role("button", name="评完了", exact=False).click()
    check("08-improve", "#imp-problem")
    page.get_by_role("button", name="生成改进版", exact=False).click()
    check("09-candidate", "#cand-content")
    page.get_by_role("button", name="就用这版", exact=False).click()
    for i in range(2):
        page.locator("h1", has_text=f"第 {i+1} / 2").wait_for()
        page.locator('[data-side="a"] [data-v="usable"]').press("Enter")
        page.locator('[data-side="b"] [data-v="minor"]').press("Space")
        page.locator('[data-role="pref"] [data-v="a"]').press("Enter")
        assert not page.locator(".reveal").count()
        if not i:
            check("10-blind", ".compare-grid")
        page.get_by_role("button", name="提交这份", exact=False).click()
        next_pair = page.get_by_role("button", name="下一份")
        next_pair.wait_for()
        assert next_pair.evaluate("e=>e===document.activeElement")
        if not i:
            check("11-reveal", ".reveal")
        next_pair.press("Enter")
    check("12-verdict", ".verdict")
    page.get_by_role("button", name="存为试用版", exact=False).click()
    check("13-history", "#opt-base")
    parent_url = page.url
    page.get_by_role("link", name="查看", exact=True).first.press("Enter")
    check("14-version", ".prompt-box")
    page.get_by_role("button", name="手动改一版", exact=False).click()
    page.wait_for_selector("#ver-content")
    page.get_by_role("link", name="返回", exact=True).press("Enter")
    page.wait_for_selector("#opt-base")
    assert page.url == parent_url and not page.locator("#ver-content").count()

    nav("use")
    check("15-use", "#use-prompt")
    page.locator("#use-ver").press("End")
    page.wait_for_function('()=>!document.querySelector("#use-go").disabled')
    page.fill("#use-input", "今天快递到了，但包装破损，如何退货？")
    page.locator("#use-go").click()
    page.locator('[data-v="edited"]').click()
    page.fill("#fb-edited", "请拍摄破损处并与客服核对。")
    check("16-use-result", "#fb-edited")
    page.locator("#submit-feedback").press("Enter")
    page.wait_for_selector("#fb-block .reveal")
    nav("ledger")
    check("17-ledger", "main table")
    nav("exams")
    check("18-exams", 'textarea[id^="exam-cases-"]')
    page.locator('textarea[id^="exam-cases-"]').fill("\n\n".join(f"新问题{n}" for n in range(5)))
    page.get_by_role("button", name="存入例子池").press("Enter")
    page.wait_for_function('()=>document.querySelector(".fresh-count")?.textContent==="5"')
    page.get_by_role("button", name="开始考试").click()
    check("19-exam-ready", '[onclick^="startBase"]')
    nav("home")
    check("20-home-list", "main .list-item")
    assert not errors, errors
    print(f"PASS Lite {width}px: {len(screens)} states, isolated local mock", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--widths", type=int, nargs="+", default=[320, 390, 768, 1366])
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=args.browser)
        try:
            for width in args.widths:
                with local_app() as (base, mock):
                    page = browser.new_page(locale="zh-CN", reduced_motion="reduce",
                                            viewport={"width": width, "height": 844 if width < 600 else 900})
                    try:
                        exercise(page, base, mock, width, args.out)
                    finally:
                        page.close()
        finally:
            browser.close()


if __name__ == "__main__":
    main()
