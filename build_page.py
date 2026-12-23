"""Builds the public page: one file with the frontend and the bank's Python code in it."""

import base64
import io
import json
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent
FRONTEND = ROOT / "frontend"
DIST = ROOT / "dist"


def swap(text, old, new):
    assert text.count(old) == 1, f"{old} should be there once"
    return text.replace(old, new)


def read(name):
    return (FRONTEND / name).read_text(encoding="utf-8")


packed = io.BytesIO()
with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as bank:
    for file in sorted((ROOT / "backend" / "app").rglob("*.py")):
        bank.write(file, file.relative_to(ROOT / "backend"))

# Everything goes into one file. Browsers keep files for a while, so with separate files
# an old page could load new code after an update.
bank_url = "data:application/zip;base64," + base64.b64encode(packed.getvalue()).decode()
worker = json.dumps(swap(read("worker.js"), "bank.zip", bank_url))
worker_url = f"URL.createObjectURL(new Blob([{worker}], {{ type: 'text/javascript' }}))"
code = swap(read("app.js"), "'worker.js'", worker_url)
style = read("style.css")
assert "</script" not in code and "</style" not in style

html = swap(read("index.html"), 'data-engine="server"', 'data-engine="browser"')
html = swap(html, '<link rel="stylesheet" href="style.css">', f"<style>\n{style}</style>")
html = swap(html, '<script src="app.js"></script>', f"<script>\n{code}</script>")

shutil.rmtree(DIST, ignore_errors=True)
DIST.mkdir()
shutil.copy(FRONTEND / "icon.svg", DIST)
(DIST / "index.html").write_text(html, encoding="utf-8")
