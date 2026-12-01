"""Чекер M31, раунд 2: новые тесты Client Hints убивают выжившие мутанты.

Владеет постановщик; исполнитель его не правит. Запуск из корня клона:
  python3 docs/specs/checks/m31r2_mutants.py      ->  печатает `ok`

Копирует bench/, gateway/ и tests/ во временный каталог, проверяет, что
валидатор подсказок в probe.py один (`_valid_client_hints`, каждый фрагмент
ниже встречается ровно один раз), что немутированная копия проходит
tests.test_client_hints, а затем по одному применяет мутанты и требует,
чтобы tests.test_client_hints падал именно по assert (failures, без errors).
Мутант, который не лёг (фрагмента нет или он не один), — FAIL.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PROBE = "bench/providers/docker/probe.py"
GATEWAY = "gateway/sessions.py"
ORDER = 'for item in sorted(ch["brands"], key=lambda b: not b["brand"].startswith("Chromium")))'
MUTANTS = [
    ("probe: non-ASCII platform", PROBE,
     're.fullmatch(r"[ -~]{0,32}", platform)', 're.fullmatch(r".{0,32}", platform)'),
    ("probe: extra brand key", PROBE,
     'set(item) == {"brand", "version"}', 'set(item) >= {"brand", "version"}'),
    ("probe: CR/LF/Tab in brand/version", PROBE,
     're.fullmatch(r"[ -~]{1,64}", text)', 're.fullmatch(r"[\\t\\n\\r -~]{1,64}", text)'),
    ("probe: prefix match of brand/version", PROBE,
     're.fullmatch(r"[ -~]{1,64}", text)', 're.match(r"[ -~]{1,64}", text)'),
    ("probe: Android means mobile", PROBE,
     '"mobile": "Mobile" in ua,', '"mobile": "Mobile" in ua or "Android" in ua,'),
    ("probe: brands reordered", PROBE, 'for item in ch["brands"])', ORDER),
    ("gateway: non-ASCII platform", GATEWAY,
     "re.fullmatch(r'[ -~]{0,32}', platform)", "re.fullmatch(r'.{0,32}', platform)"),
    ("gateway: extra brand key", GATEWAY,
     "set(item) == {'brand', 'version'}", "set(item) >= {'brand', 'version'}"),
    ("gateway: CR/LF/Tab in brand/version", GATEWAY,
     "re.fullmatch(r'[ -~]{1,64}', text)", "re.fullmatch(r'[\\t\\n\\r -~]{1,64}', text)"),
    ("gateway: prefix match of brand/version", GATEWAY,
     "re.fullmatch(r'[ -~]{1,64}', text)", "re.match(r'[ -~]{1,64}', text)"),
]


def fail(msg):
    print(f"FAIL: {msg}")
    sys.exit(1)


def run_tests(tree):
    done = subprocess.run(
        [sys.executable, "-m", "unittest", "-q", "tests.test_client_hints"],
        cwd=tree, capture_output=True, text=True, timeout=600,
        env={"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0",
             "PATH": "/usr/local/bin:/usr/bin:/bin"})
    return done.returncode, done.stdout + done.stderr


def main():
    probe = (ROOT / PROBE).read_text(encoding="utf-8")
    if len(re.findall(r"^def _valid_client_hints\(", probe, re.M)) != 1:
        fail("в probe.py нет ровно одной функции модуля _valid_client_hints")
    if probe.count("_valid_client_hints(") < 3:
        fail("_valid_client_hints не вызывается и из _session_in, и из _browser_session")
    with tempfile.TemporaryDirectory() as tmp:
        for part in ("bench", "gateway", "tests"):
            shutil.copytree(ROOT / part, Path(tmp) / part,
                            ignore=shutil.ignore_patterns("__pycache__"))
        rc, out = run_tests(tmp)
        if rc != 0:
            fail(f"немутированная копия: tests.test_client_hints rc={rc}: {out[-400:]!r}")
        for name, rel, old, new in MUTANTS:
            path = Path(tmp) / rel
            source = path.read_text(encoding="utf-8")
            if source.count(old) != 1:
                fail(f"{name}: фрагмент {old!r} встречается {source.count(old)} раз, нужен 1")
            path.write_text(source.replace(old, new), encoding="utf-8")
            try:
                rc, out = run_tests(tmp)
            finally:
                path.write_text(source, encoding="utf-8")
            if rc == 0:
                fail(f"{name}: мутант выжил")
            verdict = re.search(r"FAILED \(([^)]*)\)", out)
            if (verdict is None or "errors=" in verdict.group(1)
                    or "AssertionError" not in out):
                fail(f"{name}: тесты упали не по assert: {out[-400:]!r}")
    print("ok")


if __name__ == "__main__":
    main()
