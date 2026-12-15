"""Chromium checks for the shared dialogs, with real local servers and synthetic data.

Requires Python Playwright and an installed Chromium. --before optionally points
to the PR baseline checkout for evidence captures. No user DB or external model.
"""
import argparse
from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MAIN = "/workflow-api/v1"


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


@contextmanager
def main_server(source, db_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen([sys.executable, str(source / "run_server.py"), "--db", str(db_path), "--port", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            assert proc.poll() is None, "owned main service exited"
            try:
                with urllib.request.urlopen(base + MAIN + "/projects", timeout=1):
                    break
            except OSError:
                time.sleep(.1)
        else:
            raise RuntimeError("owned main service not ready")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def seed_main(db_path, widths):
    from fastapi.testclient import TestClient
    from prompt_lib.api import create_app
    from prompt_lib.db import DB, set_db
    from tests.conftest import loopback_models, make_project
    from tests.test_inspector_contract import save, setup
    from tests.test_release_intents import proposal, two_reports

    db = DB(str(db_path))
    set_db(db)
    ready = {}
    try:
        with TestClient(create_app(str(ROOT / "web"))) as client:
            models = loopback_models.__wrapped__(client)
            try:
                connection = next(models)
                for width in widths:
                    base, contract, _ = setup(client)
                    inspector = save(client, base, contract)
                    data = make_project(client, f"仅供弹窗测试的项目 {width}")["id"]
                    delete = make_project(client, f"待删除 〈测试〉 {width}")["id"]
                    endpoint, (old, new) = two_reports(client, connection)
                    adopted = client.post(endpoint, json=proposal(old), headers={"Idempotency-Key": f"seed-{width}"})
                    assert adopted.is_success, adopted.text
                    ready[width] = (base, inspector, data, delete, endpoint, old, new, adopted.json())
            finally:
                models.close()
    finally:
        db._conn.close()
    return ready


@contextmanager
def lite_server(source, widths):
    dispatch = module(source / "prompt-lab/tests/test_dispatch.py", "dialog_dispatch")
    evidence = module(source / "prompt-lab/tests/test_evidence.py", "dialog_evidence")
    service = dispatch.DispatchTests()
    try:
        service.setUp()
        evidence.app = dispatch.app
        conn = dispatch.app.db()
        try:
            fixture = evidence.EvidenceTests()
            fixture.conn = conn
            ready = {}
            for width in widths:
                pid, candidate, rid, _ = fixture.verdict()
                conn.execute("UPDATE runs SET verdict='{}' WHERE id=?", (rid,))
                caps = []
                for kind, cap in (("requests", 2), ("money", .5)):
                    p, version, _, cases = fixture.project(1)
                    cap_run = conn.execute(
                        "INSERT INTO runs(prompt_id,kind,base_version_id,case_ids,state,cap_type,cap_value,error) "
                        "VALUES(?,'explore',?,?,'paused_cap',?,?,?)",
                        (p, version, json.dumps(cases), kind, cap, "隔离测试：已经到达本轮上限。")).lastrowid
                    caps.append((cap_run, cap))
                ready[width] = (pid, candidate, rid, caps)
            conn.commit()
        finally:
            conn.close()
        service.mode = "ok"
        yield service, ready
    finally:
        service.doCleanups()


class UI:
    def __init__(self, page, base, out, width, old, axe, report):
        self.page, self.base, self.out = page, base, out
        self.width, self.old, self.axe, self.report = width, old, axe, report
        self.writes, self.errors, self.native = [], [], []
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("request", self.request)
        page.on("dialog", self.browser_dialog)
        page.route("**/*", self.local_only)
        page.set_default_timeout(10000)

    def request(self, request):
        if request.method not in ("GET", "HEAD"):
            self.writes.append((request.method, request.url[len(self.base):], request.post_data_json))

    def local_only(self, route):
        if route.request.url.startswith(self.base + "/"):
            route.continue_()
        else:
            self.errors.append("non-local browser request: " + route.request.url)
            route.abort()

    def browser_dialog(self, dialog):
        self.native.append({"kind": dialog.type, "message": dialog.message})
        dialog.dismiss()

    def check(self, name, passed=True):
        assert passed, name
        self.report["checks"].append({"width": self.width, "name": name, "before": self.old})
        print(self.width, "before" if self.old else "after", name, flush=True)

    def get(self, path):
        response = self.page.request.get(self.base + path)
        assert response.ok, response.text()
        return response.json()

    def go(self, hash_, expect_selector):
        target = self.base + "/" + hash_
        if self.page.url == target:
            self.page.reload()
        else:
            self.page.goto(target)
        self.page.locator(expect_selector).first.wait_for()

    def count(self, method, suffix):
        return sum(m == method and path.endswith(suffix) for m, path, _ in self.writes)

    def click_write(self, control, method, suffix):
        with self.page.expect_response(lambda response: response.request.method == method
                                       and response.url.endswith(suffix)) as result:
            control.click()
        response = result.value
        assert response.ok, response.text()
        return response.json() if response.status != 204 else None

    def open(self, trigger, name, title=None, native=None):
        f = self.out / f"{self.width}-{name}.png"
        if self.old and native:
            trigger.scroll_into_view_if_needed()
            self.page.screenshot(path=f, animations="disabled")
            before = len(self.native)
            with self.page.expect_event("dialog"):
                trigger.click()
            assert len(self.native) == before + 1 and self.native[-1]["kind"] == native
            self.report["native_before"].append({"width": self.width, "view": name,
                                                  "backing_screen": f.name, **self.native[-1]})
            return None
        trigger.click()
        box = self.page.get_by_role("dialog", name=title)
        expect(box).to_be_visible()
        if not self.old:
            expect(box.locator('[data-act="cancel"]')).to_be_focused()
            bounds = box.bounding_box()
            size = self.page.viewport_size
            self.check(name + ": named, safe focus and in viewport",
                       bounds["x"] >= 0 and bounds["y"] >= 0
                       and bounds["x"] + bounds["width"] <= size["width"] + 1
                       and bounds["y"] + bounds["height"] <= size["height"] + 1
                       and abs(bounds["x"] * 2 + bounds["width"] - size["width"]) <= 2
                       and box.evaluate("(d) => d.scrollWidth <= d.clientWidth"))
            if self.axe:
                self.page.add_script_tag(path=self.axe)
                violations = self.page.evaluate("async () => (await axe.run('dialog[open]')).violations.map(v=>v.id)")
                self.check(name + ": a11y", not violations)
        self.page.mouse.move(2, 2)
        self.page.screenshot(path=f, animations="disabled")
        return box

    def cancel(self, box, opener=None, using="Escape"):
        if using == "backdrop":
            self.page.mouse.click(4, 4)
        elif using == "button":
            box.locator('[data-act="cancel"]').click()
        else:
            self.page.keyboard.press(using)
        expect(box).to_have_count(0)
        if opener is not None and not self.old:
            expect(opener).to_be_focused()

    def finish(self):
        self.check("no browser exceptions / remote calls", not self.errors)
        if not self.old:
            self.check("no native browser dialogs", not self.native)


def main_views(ui, fixtures):
    page = ui.page
    inspector_base, draft, pid, delete_pid, release_url, old, new, original = fixtures
    data = f"{MAIN}/projects/{pid}"
    inspector_hash = f"#/proj/{inspector_base.split('/')[-1]}/evaluate"
    ui.go("#/projects", ".project-row")
    delete = page.locator(f'button[onclick="deleteProject(\'{delete_pid}\')"]')
    box = ui.open(delete, "main-delete", "删除项目")
    if not ui.old:
        page.keyboard.press("Shift+Tab")
        expect(box.locator('[data-act="ok"]')).to_be_focused()
        page.keyboard.press("Tab")
        expect(box.locator('[data-act="cancel"]')).to_be_focused()
        ui.check("keyboard focus cycles, concurrent decision rejected", page.evaluate(
            "async () => !await PromptDialog.confirm({title:'不应打开第二个弹窗'})"))
        # Enter while on default Cancel is safe.
        ui.cancel(box, delete, "Enter")
        ui.check("cancel deletion sends no DELETE", ui.count("DELETE", delete_pid) == 0)
        box = ui.open(delete, "main-delete", "删除项目")
        page.evaluate("location.hash = '#/glossary'")
        expect(box).to_have_count(0)
        ui.check("navigation dismisses deletion without writing", ui.count("DELETE", delete_pid) == 0)
        ui.go("#/projects", ".project-row")
        box = ui.open(delete, "main-delete", "删除项目")
    else:
        ui.cancel(box, using="button")
        box = ui.open(delete, "main-delete", "删除项目")
    ui.click_write(box.locator('[data-act="ok"]'), "DELETE", delete_pid)
    ui.check("confirmed deletion permanently removes only its project",
             all(p["id"] != delete_pid for p in ui.get(MAIN+"/projects")["projects"]))

    from tests.conftest import make_items
    ui.go(f"#/proj/{pid}/data", "#imp-fmt")
    valid = make_items(3)
    for item in valid:
        item["origin"] = "synthetic"
    page.locator("#imp-content").fill("\n".join(json.dumps(item, ensure_ascii=False) for item in valid) + "\nnot-json")
    ui.click_write(page.get_by_role("button", name="预览校验"), "POST", "/imports/preview")
    expect(page.locator("#imp-result")).to_contain_text("有效 3 条")
    commit = page.get_by_role("button", name="提交导入")
    box = ui.open(commit, "main-import", "部分行存在问题")
    ui.cancel(box, commit)
    ui.check("cancel import writes zero cases", ui.get(data + "/items")["total"] == 0)
    box = ui.open(commit, "main-import", "部分行存在问题")
    ui.click_write(box.locator('[data-act="ok"]'), "POST", "/commit")
    ui.check("partial import commits exactly the displayed valid rows", ui.get(data + "/items")["total"] == 3)
    expect(page.locator("#imp-preview")).to_be_hidden()
    freeze = page.get_by_role("button", name="冻结切分清单")
    box = ui.open(freeze, "main-group-freeze", "锁定案例分组")
    ui.cancel(box, freeze)
    ui.check("cancel group freeze leaves manifest untouched", not ui.get(data + "/manifests")["manifests"])
    box = ui.open(freeze, "main-group-freeze", "锁定案例分组")
    ui.click_write(box.locator('[data-act="ok"]'), "POST", "/manifests/freeze")
    ui.check("confirmed split freezes journalled manifest", len(ui.get(data + "/manifests")["manifests"]) == 1)

    ui.go(inspector_hash, "#ins-confirm")
    # Real concurrent write: this browser tab still holds the earlier draft hash.
    changed = dict(draft["contract"], hard_constraints=["并行窗口已保存的新规则"])
    update = page.request.post(ui.base + inspector_base + "/inspector/draft",
                               data={"contract": changed, "expected_hash": draft["hash"]})
    assert update.ok, update.text()
    summary = page.locator("#ins-definition > summary")
    if not summary.evaluate("(s) => s.parentElement.open"):
        summary.click()
    page.locator("#ins-hard").fill("本窗口未保存的规则")
    page.locator("#ins-save").click()
    expect(page.locator("#ins-message")).to_contain_text("项目已变化")
    reload = page.locator('#ins-message [data-ins="reload"]')
    box = ui.open(reload, "main-inspector-reload", "重新读取任务？")
    ui.cancel(box, reload)
    expect(page.locator("#ins-hard")).to_have_value("本窗口未保存的规则")
    box = ui.open(reload, "main-inspector-reload", "重新读取任务？")
    box.locator('[data-act="ok"]').click()
    expect(page.locator("#ins-hard")).to_have_value(changed["hard_constraints"][0])
    ui.check("reload cancel keeps local edit; confirm reads latest draft")

    discard = page.locator('[data-ins="discard"]')
    box = ui.open(discard, "main-inspector-discard", "放弃未确认的草案？")
    ui.cancel(box, discard)
    ui.check("discard cancel preserves draft", ui.get(inspector_base + "/inspector")["draft"]["hash"] == update.json()["hash"])
    box = ui.open(discard, "main-inspector-discard", "放弃未确认的草案？")
    ui.click_write(box.locator('[data-act="ok"]'), "POST", "/inspector/discard")
    ui.check("discard confirm removes only draft", ui.get(inspector_base + "/inspector")["draft"] is None)
    restore = page.request.post(ui.base + inspector_base + "/inspector/draft", data={"contract": changed, "expected_hash": None})
    assert restore.ok, restore.text()
    ui.go(inspector_hash, "#ins-confirm")
    confirm = page.locator("#ins-confirm")
    box = ui.open(confirm, "main-inspector-freeze", "确认并冻结这份任务？")
    ui.cancel(box, confirm)
    ui.check("task freeze cancel leaves active pointer empty", ui.get(inspector_base + "/inspector")["active"] is None)
    box = ui.open(confirm, "main-inspector-freeze", "确认并冻结这份任务？")
    ui.click_write(box.locator('[data-act="ok"]'), "POST", "/inspector/confirm")
    ui.check("confirmed task freeze publishes current Inspector", ui.get(inspector_base + "/inspector")["active"]["current"])

    usage_hash = "#/proj/" + release_url.split("/")[-2] + "/usage"
    ui.go(usage_hash, "#release-panel")
    page.locator("#rel-pv").select_option(new["candidate_ref"])
    page.locator("#rel-rep").select_option(new["id"])
    button = page.locator("#rel-active")
    box = ui.open(button, "main-adopt", "确认正式采用")
    ui.cancel(box, button)
    ui.check("cancel does not change release pointer", ui.get(release_url)["current"]["id"] == original["id"])
    box = ui.open(button, "main-adopt", "确认正式采用")
    active = ui.click_write(box.locator('[data-act="ok"]'), "POST", release_url)
    expect(page.locator("#release-panel")).to_have_attribute("data-current", active["id"])
    ui.check("formal adoption keeps existing gates and uses selected report",
             active["report_ref"] == new["id"] and active["revision"] == original["revision"] + 1)
    rollback = page.locator(f'[data-rollback="{original["id"]}"]')
    box = ui.open(rollback, "main-rollback", "确认回滚")
    ui.cancel(box, rollback)
    ui.check("cancel rollback does not change pointer", ui.get(release_url)["current"]["id"] == active["id"])
    box = ui.open(rollback, "main-rollback", "确认回滚")
    rolled = ui.click_write(box.locator('[data-act="ok"]'), "POST", "/rollback")
    ui.check("rollback restores old verified version via a new record", rolled["id"] != original["id"]
             and rolled["report_ref"] == old["id"] and rolled["revision"] == active["revision"] + 1)
    ui.finish()


def lite_views(ui, service, fixtures):
    page = ui.page
    pid, candidate, rid, caps = fixtures
    use_hash = f"#/use/{service.pid}"
    ui.go(use_hash, "#use-go")
    request_text = "隔离重发测试 " + str(ui.width)
    page.locator("#use-input").fill(request_text)
    service.mode = "lost"
    page.locator("#use-go").click()
    expect(page.locator("#use-result .banner")).to_be_visible()
    sent = len(service.sent)
    service.mode = "ok"
    send = page.locator("#use-go")
    box = ui.open(send, "lite-retry", "确认重新发送请求", native="confirm")
    if not ui.old:
        expect(box).to_contain_text("重复计费")
        ui.cancel(box, send, "backdrop")
        ui.check("retry cancel issues no physical request", len(service.sent) == sent)
        box = ui.open(send, "lite-retry", "确认重新发送请求")
        page.evaluate("location.hash = '#/ledger'")
        expect(box).to_have_count(0)
        ui.check("retry challenge invalidated by navigation", len(service.sent) == sent)
        ui.go(use_hash, "#use-go")
        page.locator("#use-input").fill(request_text)
        # Hold the real 409 answer while the old view cycles A → B → A.
        held = []
        def wait_for_route(route):
            held.append((route, route.fetch()))
        page.route("**/api/use", wait_for_route, times=1)
        send.click()
        for _ in range(100):
            if held:
                break
            page.wait_for_timeout(20)
        route, response = held.pop()
        assert response.status == 409
        ui.go("#/ledger", "#app h1")
        ui.go(use_hash, "#use-go")
        with page.expect_response(lambda res: res.url.endswith("/api/use") and res.status == 409):
            route.fulfill(response=response)
        expect(page.get_by_role("dialog")).to_have_count(0)
        ui.check("late ambiguous reply cannot re-open after A → B → A", len(service.sent) == sent)
        page.locator("#use-input").fill(request_text)
        box = ui.open(send, "lite-retry", "确认重新发送请求")
        with page.expect_response(lambda response: response.url.endswith("/api/use")
                                  and response.request.method == "POST") as result:
            box.locator('[data-act="ok"]').click()
        assert result.value.json()["ok"] is True
        submitted = result.value.request.post_data_json
        ui.check("retry authorizes exact old payload and exactly one new provider call",
                 submitted["confirmed_possible_duplicate"] is True and submitted["retry_of"]
                 and submitted["input"] == request_text and len(service.sent) == sent + 1)

    for (run_id, cap), amount in zip(caps, (False, True)):
        suffix = f"/api/runs/{run_id}/cap"
        ui.go(f"#/run/{run_id}", f'[onclick^="raiseCapAndResume({run_id},"]')
        trigger = page.get_by_role("button", name="提高上限并继续", exact=True)
        box = ui.open(trigger, "lite-cap-money" if amount else "lite-cap-count", "提高上限并继续", native="prompt")
        if ui.old:
            continue
        ui.cancel(box, trigger, "button")
        ui.check("cancel cap makes no writes", ui.count("POST", suffix) == 0)
        box = ui.open(trigger, "lite-cap-money" if amount else "lite-cap-count", "提高上限并继续")
        value = box.get_by_role("textbox", name="新上限（元）" if amount else "新上限（次）")
        ok = box.locator('[data-act="ok"]')
        invalid = ["", "not a number", str(cap), "100001"]
        if not amount:
            invalid.append("2.5")
        for attempt in invalid:
            value.fill(attempt)
            ok.click()
            expect(value).to_have_attribute("aria-invalid", "true")
            expect(box.get_by_role("alert")).not_to_have_text("")
        ui.check("empty, invalid, equal and excessive cap all stay inline", ui.count("POST", suffix) == 0)
        page.screenshot(path=ui.out / f"{ui.width}-lite-cap-{'money' if amount else 'count'}-error.png",
                        animations="disabled")
        value.fill("0.51" if amount else "100000")
        value.press("Enter")
        box.locator("form").evaluate("(form) => form.requestSubmit()")
        expect(box).to_be_visible()
        expect(value).not_to_have_attribute("aria-invalid", "true")
        ui.check("Enter in a valid numeric field is not purchase consent", ui.count("POST", suffix) == 0)
        cap_write = ui.click_write(ok, "POST", suffix)
        assert cap_write["ok"] is True
        expect(box).to_have_count(0)
        expect(page.get_by_role("region", name="例子 1 的 AI 输出")).to_have_text("offline result", timeout=15000)
        expect_value = .51 if amount else 100000
        ui.check("explicit authorization raises cap once and resumes original stage",
                 ui.get(f"/api/runs/{run_id}")["run"]["cap_value"] == expect_value and ui.count("POST", suffix) == 1)

    adopt = f"/api/prompts/{pid}/adopt"
    ui.go(f"#/run/{rid}", '[onclick^="adoptForce"]')
    trigger = page.get_by_role("button", name="自行设为使用版（未验证）", exact=True)
    box = ui.open(trigger, "lite-adopt-result", "自行设为使用版？", native="confirm")
    if not ui.old:
        ui.cancel(box, trigger)
        ui.check("cancel Lite result adoption emits no POST", ui.count("POST", adopt) == 0)
        ui.click_write(ui.open(trigger, "lite-adopt-result", "自行设为使用版？").locator('[data-act="ok"]'), "POST", adopt)
        page.wait_for_url(f"**/#/prompt/{pid}")
        info = ui.get(f"/api/prompts/{pid}")
        ui.check("result adoption preserves unverified label", info["prompt"]["official_version_id"] == candidate
                 and info["prompt"]["verification_status"] == "unverified")
    ui.go(f"#/prompt/{pid}", 'tr [onclick^="makeOfficial"]')
    use = page.get_by_role("link", name="自行使用（未验证）", exact=True).last
    box = ui.open(use, "lite-adopt-version", "自行设为使用版？", native="confirm")
    if not ui.old:
        ui.cancel(box, use)
        initial = ui.count("POST", adopt)
        box = ui.open(use, "lite-adopt-version", "自行设为使用版？")
        ui.click_write(box.locator('[data-act="ok"]'), "POST", adopt)
        ui.check("version history uses same unverified operation only after consent", ui.count("POST", adopt) == initial + 1)
    else:
        # Seed the old active pointer for the baseline rollback-screen capture only.
        response = page.request.post(ui.base + adopt, data={"version_id": candidate, "force": True})
        assert response.ok, response.text()
    page.reload()
    rollback = page.get_by_role("link", name="回滚到此版", exact=True).first
    box = ui.open(rollback, "lite-rollback", "自行设为使用版？", native="confirm")
    if not ui.old:
        current = ui.get(f"/api/prompts/{pid}")["prompt"]["official_version_id"]
        ui.cancel(box, rollback)
        ui.check("cancel Lite rollback leaves use version untouched",
                 ui.get(f"/api/prompts/{pid}")["prompt"]["official_version_id"] == current)
        box = ui.open(rollback, "lite-rollback", "自行设为使用版？")
        ui.click_write(box.locator('[data-act="ok"]'), "POST", adopt)
        ui.check("Lite rollback selects different version without verified badge",
                 ui.get(f"/api/prompts/{pid}")["prompt"]["official_version_id"] != current
                 and ui.get(f"/api/prompts/{pid}")["prompt"]["verification_status"] == "unverified")
    ui.finish()


def short_view(ui):
    page = ui.page
    ui.go("#/projects", ".project-row")
    # Exercise the shared primitive with a message longer than any current workflow text.
    page.set_viewport_size({"width": 320, "height": 330})
    page.evaluate("""() => { window.longConsent = PromptDialog.confirm({
      title: '超长确认说明测试', message: ('审计范围、预算、材料与留存都需要阅读。\\n').repeat(150)
    }); }""")
    box = page.get_by_role("dialog", name="超长确认说明测试")
    body = box.locator(".m-scroll")
    expect(body).to_have_attribute("tabindex", "0")
    ui.check("short viewport has one scrolling region and visible actions", box.evaluate(
        """d => {const s=d.querySelector('.m-scroll'), b=d.querySelector('[data-act=cancel]').getBoundingClientRect();
        return d.scrollHeight===d.clientHeight && s.scrollHeight>s.clientHeight && b.bottom <= innerHeight; }"""))
    body.focus()
    page.keyboard.press("End")
    page.wait_for_function("document.querySelector('.m-scroll').scrollTop > 0")
    page.screenshot(path=ui.out/"320-short-scroll.png", animations="disabled")
    ui.cancel(box)
    ui.check("long message can cancel", page.evaluate("async () => !await window.longConsent"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--before", type=Path, help="Optional checkout for baseline captures")
    parser.add_argument("--axe", help="Optional local axe-core script")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--width", type=int, action="append")
    args = parser.parse_args()
    widths = tuple(args.width or (1366, 390))
    report = {"checks": [], "native_before": []}
    args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.browser)
        report["browser"] = browser.version
        candidates = [(ROOT, False)] + ([(args.before.resolve(), True)] if args.before else [])
        try:
            for source, old in candidates:
                output = args.output / ("before" if old else "after")
                output.mkdir(exist_ok=True)
                for width in widths:
                    with tempfile.TemporaryDirectory(prefix="dialogs-test-") as directory:
                        db_path = Path(directory) / "main.db"
                        data = seed_main(db_path, (width,))
                        with main_server(source, db_path) as base, lite_server(source, (width,)) as (service, lite):
                            for origin, run in ((base, lambda ui: main_views(ui, data[width])),
                                                (service.url, lambda ui: lite_views(ui, service, lite[width]))):
                                page = browser.new_page(viewport={"width": width, "height": 844 if width < 800 else 768},
                                                        locale="zh-CN", reduced_motion="reduce")
                                ui = UI(page, origin, output, width, old, args.axe, report)
                                try:
                                    run(ui)
                                    if not old and origin == base and width < 800:
                                        short_view(ui)
                                except Exception:
                                    page.screenshot(path=output / f"{width}-failed.png", animations="disabled")
                                    raise
                                finally:
                                    page.close()
        finally:
            browser.close()
            (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PASS: {len(report['checks'])} checks; {len(report['native_before'])} baseline native dialog observations")


if __name__ == "__main__":
    main()
