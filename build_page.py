"""Builds the public page in dist/: the frontend plus the bank's Python code to run in it."""

import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent
DIST = ROOT / "dist"

shutil.copytree(ROOT / "frontend", DIST, dirs_exist_ok=True)

with zipfile.ZipFile(DIST / "bank.zip", "w", zipfile.ZIP_DEFLATED) as bank:
    for file in sorted((ROOT / "backend" / "app").rglob("*.py")):
        bank.write(file, file.relative_to(ROOT / "backend"))

page = DIST / "index.html"
html = page.read_text(encoding="utf-8")
assert 'data-engine="server"' in html
page.write_text(html.replace('data-engine="server"', 'data-engine="browser"'), encoding="utf-8")
