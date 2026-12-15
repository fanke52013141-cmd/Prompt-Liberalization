"""Build-free static entries use byte-identical dialog code and styles."""
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1]
ENTRIES = (ROOT / "web/index.html", ROOT / "prompt-lab/static/index.html")


@pytest.mark.parametrize("tag,id_", [("style", "pl-dialog-styles"), ("script", "pl-dialog-core")])
def test_shared_dialog_is_byte_identical_and_precedes_application(tag, id_):
    pattern = rb'<%s id="%s">\r?\n(.*?)</%s>' % (tag.encode(), id_.encode(), tag.encode())
    blocks = []
    for entry in ENTRIES:
        html = entry.read_bytes()
        block, = re.finditer(pattern, html, re.S)
        blocks.append(block[1])
        assert block.end() < html.index(b'app.js"></script>')
        assert not re.search(rb"\b(?:href|src)=['\"]https?://", block[1])
    assert blocks[0] == blocks[1]


def test_no_browser_prompt_confirm_or_alert_calls_remain():
    native = re.compile(r"(?<![.\w])(?:(?:window|globalThis)\s*\.\s*)?(?:prompt|confirm|alert)\s*\(")
    sources = [*ENTRIES, ROOT / "web/app.js", ROOT / "web/inspector.js", ROOT / "prompt-lab/static/app.js"]
    for source in sources:
        assert not native.search(source.read_text(encoding="utf-8")), source
