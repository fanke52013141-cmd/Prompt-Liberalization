"""Offline Chromium regression for existing main-workbench routes and advanced UI.

    python scripts/browser_secondary.py --browser /path/to/chromium [--out DIR]

The seeded review, reports and model calls use temporary SQLite and the built-in
mock. The browser rejects non-loopback requests and never commits real data.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

from browser_layout import MEASURE
from browser_navigation import API, workbench


# settings-global and settings-project have the same key but distinct entry URLs.
ADVANCED = {
    "data": ("#imp-content", "案例与数据"),
    "rubric": ("#rubric-json", "评价标准"),
    "annotation": ("#pair-left", "人工标注"),
    "judge": ("#jdg-rubric", "评价器校准"),
    "prompts": ("#pv-body", "提示词库"),
    "playground": ("#tr-pv", "试运行"),
    "experiment": ("#ex-pv", "实验配置"),
    "runs": ("main table", "运行记录"),
    "acceptance": ("#acc-run", "验收报告"),
    "usage": ("#release-panel", "使用与反馈"),
    "learning": ("main a[href$='/evaluate']", "验收复盘"),
    "settings": ("#cn-model", "模型设置"),
}
CORE = {
    "home": "main .focus",
    "materials": "#mat-goal",
    "evaluate": "main .wf-card",
    "baseline": "main .wf-card",
    "optimize": "main .wf-card",
    "verify": "#acc-run",
    "decide": "main .wf-card",
}
GLOBALS = {
    "projects": "#np-name",
    "settings": "#cn-model",
    "glossary": ".gloss-grid",
}

SECTIONS = {
    "data": ("freeze", 'main .card:has(button[onclick="freezeManifest()"])'),
    "annotation": ("severity", "main .card:has(#severity-gold-output)"),
    "judge": ("audit", "main .card:has(#sev-budget-mode)"),
    "prompts": ("author", "main .card:has(#pv-body)"),
    "experiment": ("budget", "label[for='ex-bmode']"),
    "usage": ("feedback", "main .card:has(#fb-reason)"),
    "settings": ("prices", "main .card:has(#price-json)"),
}


def run_view(browser, base, ids, width, out, baseline=False):
    demo_pid, review_pid, review_rid = ids
    case_name = f"空态检查 {width}"
    page = browser.new_page(locale="zh-CN", viewport={"width": width, "height": 900 if width >= 701 else 844},
                            reduced_motion="reduce")
    page.set_default_timeout(12000)
    api = base + API
    observed = {}
    errors = []

    def restrict(route):
        if route.request.url.startswith(base + "/") and route.request.method != "DELETE":
            route.continue_()
        else:
            errors.append(["unexpected request", route.request.method, route.request.url])
            route.abort()

    page.route("**/*", restrict)
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        def visit(path, selector):
            expect_key = path.split("/")[2 if path.startswith("proj/") else 0]
            page.goto(base + "/?view=learn#/" + path)
            page.locator(f'main[data-page="{expect_key}"]').wait_for()
            page.locator(selector).first.wait_for()
            page.locator("#nav-flow a").first.wait_for()
            page.evaluate("document.fonts.ready")

        def observe(key, *, stage="route", focus=None, audit=False, full=False):
            metrics = page.evaluate(MEASURE)
            metrics["stage"] = stage
            metrics["heading"] = page.locator("main h1").first.inner_text()
            metrics["height"] = page.evaluate("document.documentElement.scrollHeight")
            if audit:
                missing = page.locator("main :is(input, textarea, select)").evaluate_all(
                    """es=>es.filter(e=>e.getClientRects().length &&
                      !e.closest("details:not([open])") && !e.labels.length &&
                      !e.getAttribute("aria-label") && !e.getAttribute("aria-labelledby"))
                      .map(e=>e.id||e.name||e.type)""")
                metrics["unlabeled"] = missing
            observed[key] = metrics
            if out and width in (1280, 390):
                target = page.locator(focus).first if focus else None
                if target is not None:
                    target.evaluate("e=>e.scrollIntoView({block:'start',inline:'nearest'})")
                else:
                    page.evaluate("window.scrollTo(0,0)")
                page.screenshot(path=out / f"{key}-{width}.png", full_page=full, animations="disabled")

        # Enter by the user-facing demo button; the fixtures use only the default mock.
        page.goto(base + "/")
        page.locator("#demo-btn").press("Enter")
        page.wait_for_url("**/home")
        page.locator(CORE["home"]).wait_for()
        assert page.url.endswith(f"/proj/{demo_pid}/home")

        for key, selector in GLOBALS.items():
            visit(key, selector)
            observe("global-" + key, full=key=="glossary")
        for key, selector in CORE.items():
            visit(f"proj/{demo_pid}/{key}", selector)
            observe("core-" + key)
        for key, (selector, heading) in ADVANCED.items():
            visit(f"proj/{demo_pid}/{key}", selector)
            observe("project-" + key, audit=True)
            if not baseline:
                assert observed["project-" + key]["heading"] == heading, (key, observed["project-" + key])
            if key in ("data", "judge", "experiment", "usage", "learning"):
                folds = page.locator("main details:not([open]) > summary")
                if folds.count():
                    fold = folds.first.element_handle()
                    fold.press("Enter")
                    assert fold.evaluate("e=>e.parentElement.open")
                    observe("expanded-" + key, stage="expanded", focus="main details[open]", audit=True)
                    fold.press("Enter")
            if key in SECTIONS:
                label, focus = SECTIONS[key]
                observe(f"section-{key}-{label}", stage="section", focus=focus, audit=True)
            if key == "settings":
                # Legacy link still displays the same model form, with project context.
                assert page.url.endswith(f"/proj/{demo_pid}/settings")
                assert page.locator("main a[href$='/home']").count() or baseline

        report_data = page.request.get(f"{api}/projects/{demo_pid}/reports")
        assert report_data.ok
        report_id = report_data.json()["reports"][0]["id"]
        visit(f"proj/{demo_pid}/acceptance", "#acc-run")
        page.locator(f'main a[href$="/report/{report_id}"]').press("Enter")
        page.locator("main .report-section").first.wait_for()
        observe("detail-report")
        visit(f"proj/{review_pid}/run/{review_rid}", ".stat-hero")
        observe("detail-run")
        page.locator(f'main a[href$="/review/{review_rid}"]').first.press("Enter")
        page.locator("#human-reviewer").wait_for()
        observe("detail-review")
        assert sum(m["stage"] == "route" for m in observed.values()) == 25

        visit(f"proj/{demo_pid}/data", "#imp-fmt")
        page.locator("#imp-fmt").press("End")
        assert page.locator("#imp-fmt").input_value() == "csv"
        page.locator("#imp-fmt").press("Home")
        page.locator("#imp-content").fill("{invalid json")
        page.locator('button[onclick="importPreview()"]').press("Enter")
        page.locator("#imp-preview").wait_for()
        assert "错误 1" in page.locator("#imp-preview").inner_text()
        observe("data-import-invalid", stage="error", focus="main .card:has(#imp-content)", audit=True)

        visit(f"proj/{demo_pid}/rubric", "#rubric-json")
        page.locator('[onclick^="editRubric"]').first.press("Enter")
        assert json.loads(page.locator("#rubric-json").input_value())["dimensions"]
        observe("rubric-loaded", stage="populated", focus="main .card:has(#rubric-json)", audit=True)

        visit(f"proj/{demo_pid}/annotation", "#pair-left")
        page.locator("#pair-right").select_option(index=1)
        page.locator('button[onclick="createPair()"]').press("Enter")
        page.locator("#blind-pref").wait_for()
        page.locator("#blind-pref").select_option("tie")
        page.locator("#blind-reason").fill("离线浏览器检查：两份示例相当。")
        observe("annotation-paired", stage="populated", focus="main .card:has(#blind-id)", audit=True)
        page.locator('button[onclick^="submitBlind"]').press("Enter")
        page.locator("#toast", has_text="标注已提交").wait_for()

        visit(f"proj/{demo_pid}/playground", "#tr-pv")
        page.locator('button[onclick="diffPrompt()"]').press("Enter")
        page.locator("#df-out").wait_for()
        assert "正文不同" in page.locator("#df-out").inner_text()
        observe("playground-diff", stage="populated", focus="main .card:has(#df-out)", audit=True)
        page.locator('button[onclick="trial()"]').press("Enter")
        page.locator("#tr-out .sec-inset" if not baseline else "#tr-out .out-text").wait_for()
        assert page.locator("#tr-out").inner_text().strip()
        observe("playground-result", stage="populated", focus="main .card:has(#tr-pv)", audit=True)

        visit(f"proj/{demo_pid}/experiment", "#ex-strategy")
        page.locator("#ex-btotal").fill("1800000")
        page.locator("#ex-bmode").select_option("money")
        assert "先配置单价" in page.locator("#ex-total-label").inner_text()
        page.locator("#ex-bmode").select_option("token")
        assert page.locator("#ex-btotal").input_value() == "1800000"
        page.locator("#ex-strategy").select_option("gepa")
        assert page.locator("#ex-cand").is_hidden() and page.locator("#ex-human").is_disabled()
        assert page.locator("#ex-gepa-rounds").is_visible()
        assert page.locator("#ex-gepa-calls").is_enabled()
        observe("experiment-gepa", stage="expanded", focus="fieldset:has(#ex-strategy)" if not baseline else "#ex-strategy", audit=True)
        page.locator("#ex-strategy").select_option("reflection")
        assert page.locator("#ex-cand").is_visible() and page.locator("#ex-human").is_enabled()

        # A distinct project with no data catches misleading enabled affordances and empty tables.
        response = page.request.post(f"{api}/projects", data={
            "name": case_name, "task_type": "student_feedback", "description": "仅浏览器测试"})
        assert response.ok, response.text()
        empty_pid = response.json()["id"]
        for key in ("data", "rubric", "annotation", "judge", "prompts", "playground", "experiment",
                    "acceptance", "usage", "runs", "learning"):
            selector = {
                "runs": "main .empty",
                "learning": "main .card",
            }.get(key, ADVANCED[key][0])
            visit(f"proj/{empty_pid}/{key}", selector)
            observe("empty-" + key, stage="empty", audit=True)
            if key == "acceptance":
                assert page.locator("#acc-run").is_disabled()
            if key == "playground" and not baseline:
                assert page.locator('button[onclick="trial()"]').is_disabled()
        assert not errors, errors
    finally:
        page.close()
    return observed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--widths", type=int, nargs="+", default=[320, 390, 768, 1024, 1280])
    parser.add_argument("--baseline", action="store_true", help="capture the pre-redesign route display")
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    problems = []
    with workbench() as (base, ids), sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=args.browser, headless=True)
        for width in args.widths:
            results = run_view(browser, base, ids, width, args.out, args.baseline)
            if args.out:
                (args.out / f"secondary-{width}.json").write_text(
                    json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
            for label, row in results.items():
                if row["faults"] or row.get("unlabeled"):
                    problems.append((width, label, row["faults"], row.get("unlabeled")))
            print(f"{width}px: 25 routes, {len(results)-25} additional states.", flush=True)
        browser.close()
    if not args.baseline:
        assert not problems, problems
    print(("Baseline observations" if args.baseline else "PASS all layout and interaction checks"),
          f"{len(problems)} state(s) with measurement faults", flush=True)


if __name__ == "__main__":
    main()
