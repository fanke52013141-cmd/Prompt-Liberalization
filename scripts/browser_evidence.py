"""Run the lite evidence UI check with an owned DB, port and server process.

Requires a Node runtime with playwright-core and an installed Chromium browser.
No configured model service or existing business database is accessed.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", required=True)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--node-path", help="Directory containing playwright-core")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("lite_browser_fixture", root / "prompt-lab/tests/test_evidence.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fixture = module.EvidenceTests()
    fixture.setUp()
    server = None
    try:
        pid, candidate, rid, _ = fixture.verdict()
        fixture.conn.execute("UPDATE prompts SET trial_version_id=? WHERE id=?", (candidate, pid))
        # A historical saved claim must not override the current evidence policy.
        fixture.conn.execute("UPDATE runs SET verdict=? WHERE id=?",
                             (json.dumps({"headline": "旧版确实更好", "can_adopt": True}), rid))
        fixture.conn.commit()
        target = sqlite3.connect(str(Path(fixture.directory.name) / "lab.db"))
        try:
            fixture.conn.backup(target)
        finally:
            target.close()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = dict(os.environ, PROMPT_LAB_DATA=fixture.directory.name)
        if args.node_path:
            env["NODE_PATH"] = args.node_path
        server = subprocess.Popen(
            [sys.executable, str(root / "prompt-lab/server.py"), "--port", str(port), "--no-browser"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        base = "http://127.0.0.1:" + str(port)
        for _ in range(100):
            if server.poll() is not None:
                raise RuntimeError("Owned UI test server exited before readiness")
            try:
                with urllib.request.urlopen(base + "/api/state", timeout=1):
                    break
            except OSError:
                time.sleep(.1)
        else:
            raise RuntimeError("Owned UI test server did not become ready")
        results = root / ".verification-results"
        results.mkdir(exist_ok=True)
        result = subprocess.run(
            [args.node, str(root / "scripts/browser_evidence.js"), base, args.browser,
             str(pid), str(rid), str(candidate), str(results / "lite-evidence-desktop.png")],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
        output = result.stdout + result.stderr
        (results / "browser-evidence.log").write_text(output, encoding="utf-8")
        print(output, end="")
        return result.returncode
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=10)
        fixture.tearDown()


if __name__ == "__main__":
    raise SystemExit(main())
