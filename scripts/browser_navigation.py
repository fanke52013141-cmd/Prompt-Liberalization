"""Browser regression for late reads and writes crossing navigation boundaries.

python scripts/browser_navigation.py --browser /path/to/chromium

The workbench runs against an ephemeral SQLite database and the built-in offline
provider. A single, genuine request is held until the user has typed in the next
screen. There is no response substitution or app-state injection.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
API = "/workflow-api/v1"
DRAFT = "新页面尚未保存的输入"


@dataclass(frozen=True)
class Scenario:
    name: str
    origin: str
    endpoint: str
    target: str
    method: str = "GET"
    trigger: str = ""
    return_to_origin: bool = False


def seed(path):
    from fastapi.testclient import TestClient
    from prompt_lib.api import create_app
    from prompt_lib.db import DB, set_db
    from tests.test_human_acceptance import setup_exam

    db = DB(str(path))
    set_db(db)
    try:
        with TestClient(create_app(str(ROOT / "web"))) as client:
            data, run, _ = setup_exam(client, n=11, max_candidates=1, demo=True)
            response = client.post(API + "/demo/seed")
            response.raise_for_status()
            return response.json()["project_id"], data["pid"], run["id"]
    finally:
        db._conn.close()


@contextmanager
def workbench():
    with tempfile.TemporaryDirectory(prefix="prompt-nav-") as directory:
        path = Path(directory) / "sample.db"
        ids = seed(path)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "run_server.py"), "--db", str(path), "--port", str(port)],
            stdout=subprocess.DEVNULL,
        )
        try:
            for _ in range(120):
                if proc.poll() is not None:
                    raise RuntimeError("isolated test server exited early")
                try:
                    with urllib.request.urlopen(base + API + "/projects", timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(.1)
            else:
                raise TimeoutError("isolated test server was not ready")
            yield base, ids
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def scenarios(pid, review_pid, rid):
    prices = "settings/prices"
    progress = f"projects/{pid}/progress"
    return [
        Scenario("projects-to-settings", "projects", "templates", "settings"),
        Scenario("settings-to-projects", "settings", prices, "projects"),
        Scenario("materials-to-settings", "materials", progress, "settings"),
        Scenario("settings-to-glossary", "settings", prices, "glossary"),
        Scenario("projects-to-glossary", "projects", "templates", "glossary"),
        Scenario("projects-back", "projects", "templates", "glossary", return_to_origin=True),
        Scenario("settings-back", "settings", prices, "glossary", return_to_origin=True),
        Scenario("materials-back", "materials", progress, "glossary", return_to_origin=True),
        Scenario("review-back", "review", f"runs/{rid}/acceptance-review",
                 "glossary", return_to_origin=True),
        Scenario("archive", "projects", f"projects/{review_pid}/archive", "settings",
                 "POST", f'button[onclick^="archive"][onclick*="{review_pid}"]'),
        Scenario("save-connection", "settings", "settings/connections", "projects",
                 "PUT", 'button[onclick*="addConn"]'),
        Scenario("open-demo", "projects", "demo/seed", "settings", "POST", "#demo-btn"),
        Scenario("new-project", "projects", "projects", "settings", "POST", 'button[onclick*="createProject"]'),
        Scenario("save-goal", "materials", f"projects/{pid}/goal", "settings",
                 "PUT", 'button[onclick*="saveGoal"]'),
        Scenario("stop-exam", "run", f"runs/{rid}/acceptance-job/cancel", "settings",
                 "POST", 'button[onclick*="cancelExam"]'),
    ]


async def exercise(page, base, ids, case):
    pid, review_pid, rid = ids
    paths = {
        "projects": "projects", "settings": "settings", "glossary": "glossary",
        "home": f"proj/{pid}/home", "materials": f"proj/{pid}/materials",
        "run": f"proj/{review_pid}/run/{rid}", "review": f"proj/{review_pid}/review/{rid}",
    }
    fields = {
        "projects": "#np-name", "settings": "#cn-name", "materials": "#mat-goal",
        "review": "#human-reviewer",
    }
    pending, release, done = asyncio.Event(), asyncio.Event(), asyncio.Event()
    expected_url = base + API + "/" + case.endpoint
    failures, requests = [], []
    inflight = set()

    def finished(request):
        inflight.discard(request)
        if request in requests:
            done.set()

    def on_response(response):
        if response.status >= 400:
            failures.append(f"HTTP {response.status} {response.url.removeprefix(base)}")

    async def hold(route):
        request = route.request
        match = request.url == expected_url and request.method == case.method
        if not request.url.startswith(base + "/") or (request.method != "GET" and not match):
            failures.append("unexpected external or mutation request")
            await route.abort()
            return
        if match and page.url.endswith("#/" + paths[case.origin]) and not pending.is_set():
            requests.append(request)
            pending.set()
            await asyncio.wait_for(release.wait(), timeout=18)
        elif match and case.method != "GET":
            failures.append("duplicate write")
            await route.abort()
            return
        await route.continue_()

    page.on("request", lambda request: inflight.add(request))
    page.on("requestfinished", finished)
    page.on("requestfailed", lambda request: inflight.discard(request))
    page.on("response", on_response)
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.route("**/*", hold)

    def nav(key):
        return page.locator(f'#nav a[href="#/{paths[key]}"]')

    try:
        if case.method == "GET":
            entry = "run" if case.origin == "review" else "home"
            await page.goto(base + "/#/" + paths[entry])
            if case.origin == "review":
                await page.locator(f'main a[href="#/{paths["review"]}"]').first.click()
            else:
                await page.locator("#demo-result").wait_for()
                await nav(case.origin).click()
        else:
            await page.goto(base + "/#/" + paths[case.origin])
            trigger = page.locator("main " + case.trigger)
            await trigger.wait_for()
            if case.name == "save-connection":
                await page.fill("#cn-name", "临时离线连接")
                await page.select_option("#cn-provider", "mock")
                await page.fill("#cn-model", "local-test")
            elif case.name == "new-project":
                await page.fill("#np-name", "隔离测试项目")
                await page.fill("#np-label", "文字校对")
            elif case.name == "save-goal":
                await page.fill("#mat-goal", "减少无关输出")
            await trigger.click()

        await asyncio.wait_for(pending.wait(), timeout=6)
        await nav(case.target).click()
        await page.wait_for_url("**/#/" + paths[case.target])
        if case.target == "glossary":
            await expect(page.locator("main h1")).to_have_text("名词解释")
        if case.return_to_origin:
            await page.go_back()
        final = case.origin if case.return_to_origin else case.target
        expected = "#/" + paths[final]
        await page.wait_for_url("**/" + expected)
        if final in fields:
            await page.fill(fields[final], DRAFT)
        heading = await page.locator("main h1").inner_text()
        release.set()
        await asyncio.wait_for(done.wait(), timeout=6)
        # Wait through response parsing, any dependent requests and two paints.
        # A browser's earlier networkidle event alone can precede this request.
        deadline = time.monotonic() + 8
        stable = 0
        while stable < 3:
            if time.monotonic() > deadline:
                raise TimeoutError("local page did not settle")
            await page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))")
            stable = 0 if inflight else stable + 1
        assert not failures, failures
        assert page.url.endswith(expected), f"navigation changed to {page.url.split('#')[-1]}"
        assert await page.locator("main h1").inner_text() == heading, "late page replaced the heading"
        if final in fields:
            control = page.locator(fields[final])
            assert await control.count() == 1, "late page removed the form"
            assert await control.input_value() == DRAFT, "late page erased the draft"
        if final != "review":  # Review highlights the parent view, not this deep link.
            assert await page.locator("#nav a.active").get_attribute("href") == expected
    finally:
        release.set()


async def run(base, ids, args):
    results = {}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, executable_path=args.browser)
        try:
            for case in scenarios(*ids):
                page = await browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 850},
                                              reduced_motion="reduce")
                page.set_default_timeout(6500)
                try:
                    await exercise(page, base, ids, case)
                    results[case.name] = "PASS"
                except Exception as exc:
                    results[case.name] = f"{type(exc).__name__}: {exc}"
                    if args.out:
                        await page.screenshot(path=args.out / f"{case.name}.png", animations="disabled")
                finally:
                    await page.close()
                print(case.name, results[case.name], flush=True)
        finally:
            await browser.close()
    if args.out:
        (args.out / "navigation.json").write_text(json.dumps(results, ensure_ascii=False, indent=2),
                                                  encoding="utf-8")
    failed = [key for key, value in results.items() if value != "PASS"]
    if failed:
        raise AssertionError(f"{len(failed)} late-response regressions: {failed}")
    print(f"PASS {len(results)} navigation, back-button and delayed-write scenarios")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with workbench() as (base, ids):
        asyncio.run(run(base, ids, args))


if __name__ == "__main__":
    main()
