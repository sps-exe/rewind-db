"""Builds the public page in dist/: the frontend plus the bank's Python code to run in it."""

import hashlib
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent
DIST = ROOT / "dist"

shutil.rmtree(DIST, ignore_errors=True)
shutil.copytree(ROOT / "frontend", DIST)

with zipfile.ZipFile(DIST / "bank.zip", "w", zipfile.ZIP_DEFLATED) as bank:
    for file in sorted((ROOT / "backend" / "app").rglob("*.py")):
        bank.write(file, file.relative_to(ROOT / "backend"))



def swap(text, old, new):
    assert text.count(old) == 1, f"{old} should be there once"
    return text.replace(old, new)


# Browsers keep files for a while, so after an update an old page could load new code.
# Style and code go inside the page, and the other files get a new address when they change.
version = hashlib.sha256((DIST / "worker.js").read_bytes() + (DIST / "bank.zip").read_bytes()).hexdigest()[:10]
style = (DIST / "style.css").read_text(encoding="utf-8")
code = swap((DIST / "app.js").read_text(encoding="utf-8"), "'worker.js'", f"'worker.js?v={version}'")
assert "</script" not in code and "</style" not in style

page = DIST / "index.html"
html = page.read_text(encoding="utf-8")
html = swap(html, 'data-engine="server"', 'data-engine="browser"')
html = swap(html, '<link rel="stylesheet" href="style.css">', f"<style>\n{style}</style>")
html = swap(html, '<script src="app.js"></script>', f"<script>\n{code}</script>")
page.write_text(html, encoding="utf-8")

worker = DIST / "worker.js"
worker.write_text(swap(worker.read_text(encoding="utf-8"), "'bank.zip'", f"'bank.zip?v={version}'"), encoding="utf-8")

(DIST / "style.css").unlink()
(DIST / "app.js").unlink()
