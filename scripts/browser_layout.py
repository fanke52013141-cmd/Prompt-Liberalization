"""Isolated UI regression for layout, keyboard navigation and focus management.

Requires Python Playwright and an installed Chromium executable. Run, for example:
python scripts/browser_layout.py --browser /path/to/chromium
Only the CLI's own temporary database and the built-in offline demo are used.
"""
import argparse
import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ROUTES = (
    "home materials evaluate baseline optimize verify decide data rubric annotation "
    "judge prompts playground experiment runs acceptance usage learning settings glossary"
).split()

# Document width alone misses controls clipped by overflow:auto on a card.
MEASURE = """() => {
  const main = document.querySelector("main"), faults = [], selectors = [];
  const visible = e => e.getClientRects().length && getComputedStyle(e).visibility !== "hidden";
  const mobile = innerWidth <= 700;
  const check = (ok, e, what) => {
    if (ok) return;
    const r = e.getBoundingClientRect();
    faults.push([what,e.tagName,e.id||e.className,...[r.x,r.width,r.height].map(Math.round),
                 e.scrollWidth - e.clientWidth]);
  };
  check(document.documentElement.scrollWidth <= innerWidth, main, "viewport");
  for (const el of main.querySelectorAll(".card,.grid2,.grid3,.flex,.stat,.steps,.action-bar,h1,table,button,select,textarea,input,a,.pill")) {
    if (!visible(el)) continue;
    const r = el.getBoundingClientRect();
    const bounds = (el.parentElement.closest(".card") || main).getBoundingClientRect();
    check(r.left>=bounds.left-1 && r.right<=bounds.right+1,el,"out of card");
    if (!el.matches("input,textarea")) check(el.scrollWidth <= el.clientWidth+1,el,"internal overflow");
    if (el.matches("button,select,input:not([type=checkbox],[type=radio])")) {
      check(r.width>=40 && r.height>=(mobile?44:32),el,"small target");
      if (el.matches("button")) check(r.height<86,el,"vertical button");
    }
    if (el.matches("a")) check(!(r.width<40 && r.height>48),el,"vertical link");
    if (el.matches(".pill")) check(!(r.width<40 && r.height>40),el,"vertical status");
    if (el.matches("select:not([multiple])")) {
      const s = getComputedStyle(el);
      check(parseFloat(s.paddingRight)>=30 && parseFloat(s.paddingLeft)>=10 &&
            s.textAlign==="left" && (s.backgroundPosition.includes("right") || s.backgroundPosition.includes("100%")),el,"select chevron");
      selectors.push(el.id);
    }
    if (el.matches("input[type=checkbox]")) {
      const label = el.closest("label");
      check(r.width>=16 && r.width<=22 && label && r.left-label.getBoundingClientRect().left<20,
            el,"checkbox geometry");
    }
  }
  const y = Math.round(main.getBoundingClientRect().top+scrollY);
  check(!mobile || y < 280,main,"navigation too tall");
  return {y, faults, selects:selectors.length, cards:main.querySelectorAll(".card").length};
}"""


@contextmanager
def service():
    with tempfile.TemporaryDirectory(prefix="pl-layout-") as tmp:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen([sys.executable, str(ROOT / "run_server.py"),
                                 "--db", str(Path(tmp) / "layout.db"), "--port", str(port)],
                                cwd=ROOT, stdout=subprocess.DEVNULL)
        try:
            for _ in range(120):
                if proc.poll() is not None:
                    raise RuntimeError("isolated app exited")
                try:
                    with urllib.request.urlopen(base + "/workflow-api/v1/projects", timeout=1):
                        break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError("isolated app did not start")
            yield base
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def exercise(page, base, width, out):
    page.set_viewport_size({"width": width, "height": 844 if width <= 700 else 768})
    page.goto(base + "/")
    page.locator("#demo-btn").click()
    page.wait_for_url("**/home")
    page.locator("main .focus").wait_for()
    pid = page.url.split("/")[-2]
    reports = {}
    mobile = width <= 700

    def shot(name):
        if width in (390, 1366):
            page.screenshot(path=out / f"{name}-{width}.png", animations="disabled")

    def visit(key, selector="main .card"):
        path = key if key in ("settings", "glossary", "projects") else f"proj/{pid}/{key}"
        page.goto(base + "/?layout=" + key + "#/" + path)
        page.locator(selector).first.wait_for()
        page.locator("#nav-flow a").first.wait_for()

    # The secondary navigation must work with a keyboard and reopen on resize.
    menu = page.locator("#nav-more")
    if mobile:
        assert not menu.evaluate("e=>e.open")
        page.locator("#nav-more summary").press("Enter")
        assert menu.evaluate("e=>e.open")
        shot("expanded-nav")
        page.keyboard.press("Tab")
        page.keyboard.press("Escape")
        assert not menu.evaluate("e=>e.open")
        assert page.locator("#nav-more summary").evaluate("e=>e===document.activeElement")
        page.keyboard.press("Enter")
    page.locator('#nav-extra a[href$="/usage"]').press("Enter")
    page.locator("#rel-rep").wait_for()
    assert menu.evaluate("e=>e.open") != mobile
    if mobile:
        page.set_viewport_size({"width": 1024, "height": 768})
        page.wait_for_selector("#nav-more[open]")
        page.set_viewport_size({"width": width, "height": 844})
        page.wait_for_selector("#nav-more:not([open])", state="attached")

    for key in ROUTES:
        visit(key)
        reports[key] = page.evaluate(MEASURE)
        if key == "verify":
            field = page.locator("#acc-run")
            assert field.evaluate("e=>e.labels.length>0")
            field.scroll_into_view_if_needed()
            shot("verify")
            page.locator("main table").first.scroll_into_view_if_needed()
            shot("report")
        if key == "runs":
            page.locator('main a[href*="/run/"]').first.click()
            page.locator("main .stat-hero").wait_for()
            reports["run-detail"] = page.evaluate(MEASURE)
            shot("run")
        if key == "usage":
            page.locator("#rel-rep").scroll_into_view_if_needed()
            shot("usage")
        if key in ("materials", "evaluate", "baseline", "data", "judge", "experiment"):
            # Cover controls in optional panels, without activating any model.
            page.locator("main details").evaluate_all("ds=>ds.forEach(d=>d.open=true)")
            reports[key + "-expanded"] = page.evaluate(MEASURE)

    visit("materials", "#mat-goal")
    page.get_by_role("button", name="保存优化目标", exact=True).click()
    page.locator("#toast").wait_for()
    assert page.evaluate("""()=>{
        const notice=document.querySelector("#toast"), next=document.querySelector(".action-bar a:last-child");
        const a=notice.getBoundingClientRect(), b=next.getBoundingClientRect();
        return getComputedStyle(notice).pointerEvents==="none" && (a.bottom<=b.top || a.top>=b.bottom)
          && next.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2));
    }""")
    shot("notice")
    page.locator('.action-bar a[href$="/evaluate"]').click(timeout=2000)
    page.wait_for_url("**/evaluate")
    visit("projects", "#np-name")
    reports["projects"] = page.evaluate(MEASURE)
    opener = page.locator("button.danger-text").first
    cancel = page.locator('[data-act="cancel"]')
    ok = page.locator('[data-act="ok"]')
    opener.press("Enter")
    page.get_by_role("dialog", name="删除项目").wait_for()
    assert cancel.evaluate("e=>e===document.activeElement")
    shot("delete")
    for key, target in [("Tab", ok), ("Tab", cancel), ("Shift+Tab", ok), ("Shift+Tab", cancel)]:
        page.keyboard.press(key)
        assert target.evaluate("e=>e===document.activeElement")
    page.keyboard.press("Escape")
    page.locator(".modal").wait_for(state="detached")
    assert opener.evaluate("e=>e===document.activeElement")
    opener.press("Enter")
    cancel.wait_for()
    assert cancel.evaluate("e=>e===document.activeElement")
    page.keyboard.press("Enter")
    page.locator(".modal").wait_for(state="detached")
    assert opener.evaluate("e=>e===document.activeElement")
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--widths", type=int, nargs="+", default=[320, 390, 701, 981, 1024, 1366])
    parser.add_argument("--out", type=Path, default=ROOT / ".verification-results/layout")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    failures = []
    with service() as base, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=args.browser)
        page = browser.new_page(locale="zh-CN", reduced_motion="reduce")
        page.set_default_timeout(10000)
        page.on("pageerror", lambda e: failures.append(["JS", str(e)]))

        def restrict(route):
            if not route.request.url.startswith(base + "/") or route.request.method == "DELETE":
                failures.append(["unexpected request", route.request.method, route.request.url])
                route.abort()
            else:
                route.continue_()

        page.route("**/*", restrict)
        for width in args.widths:
            reports = exercise(page, base, width, args.out)
            (args.out / f"layout-{width}.json").write_text(json.dumps(
                reports, ensure_ascii=False, indent=2), encoding="utf-8")
            for key, report in reports.items():
                if report["faults"]:
                    failures.append([width, key, report["faults"]])
            print(width, len(reports), "views; cumulative failures:", len(failures), flush=True)
        browser.close()
    if failures:
        raise AssertionError(failures)
    print("PASS layout, expanded panels, select/checkbox geometry, navigation, sticky actions and dialog focus")


if __name__ == "__main__":
    main()
