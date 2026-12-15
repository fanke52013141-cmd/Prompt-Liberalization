"""Run the real Inspector UI against a private local SQLite copy and a mock model.

python scripts/browser_inspector.py --node node --browser /path/to/chromium
Requires playwright-core in Node resolution path. No vendor keys, user DB or
external endpoint. All business examples are synthetic test fixtures.
"""
import argparse
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--node", default="node")
    parser.add_argument("--node-path")
    parser.add_argument("--output", default=str(ROOT / ".verification-results" / "inspector"))
    args = parser.parse_args()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    if args.node_path:
        env["NODE_PATH"] = args.node_path
    with tempfile.TemporaryDirectory(prefix="inspector-browser-") as temp:
        path = str(Path(temp) / "inspector.db")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        with (output / "local-service.log").open("w", encoding="utf-8") as stream:
            server = subprocess.Popen([sys.executable, str(ROOT / "run_server.py"),
                                       "--db", path, "--port", str(port)],
                                      stdout=stream, stderr=subprocess.STDOUT)
            try:
                for _ in range(150):
                    if server.poll() is not None:
                        raise RuntimeError("Inspector test server exited before readiness")
                    try:
                        with urllib.request.urlopen(base + "/workflow-api/v1/projects", timeout=1):
                            break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise RuntimeError("Inspector test server readiness timeout")
                subprocess.run([args.node, str(ROOT / "scripts/browser_inspector.js"),
                                base, args.browser, str(output)], env=env, timeout=300, check=True)
            finally:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


if __name__ == "__main__":
    main()
