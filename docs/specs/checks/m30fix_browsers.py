"""Помощник стенда M30-fix: версии сборок Chrome пакета playwright в образе.

Владеет постановщик. Запускается внутри образа провайдера playwright:
  python3 -I m30fix_browsers.py
Печатает по строке на сборку: `<имя> <версия бинаря> <версия из browsers.json>`.
Версия бинаря — из `--version`; пустое поле, если бинаря нет.
"""
import json
import os
import re
import subprocess
from pathlib import Path

import playwright

ROOT = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "/ms-playwright"))
BUILDS = {
    "chromium": ("chromium-{rev}", "chrome-linux64/chrome"),
    "chromium-headless-shell": ("chromium_headless_shell-{rev}",
                                "chrome-headless-shell-linux64/chrome-headless-shell"),
}
browsers = json.loads((Path(playwright.__file__).parent / "driver/package/browsers.json")
                      .read_text(encoding="utf-8"))["browsers"]
for entry in browsers:
    if entry["name"] not in BUILDS:
        continue
    folder, binary = BUILDS[entry["name"]]
    path = ROOT / folder.format(rev=entry["revision"]) / binary
    version = ""
    if path.is_file():
        out = subprocess.run([str(path), "--version"], capture_output=True, text=True,
                             timeout=60).stdout
        found = re.search(r"\d+\.\d+\.\d+\.\d+", out)
        version = found.group(0) if found else ""
    print(entry["name"], version or "-", entry["browserVersion"])
