"""Чекер M30-fix, раунд 4: каждый новый тест гейта scrapling убивает свой мутант.

Владеет постановщик; исполнитель его не правит. Запуск из корня клона
(внутри python-образа, дерево можно смонтировать только на чтение):
  python3 docs/specs/checks/m30fix_mutants.py   ->  печатает `ok`
Копирует bench/ и tests/ во временный каталог; без мутанта тесты раунда 4
обязаны пройти; на каждом мутанте (ровно одна замена в
bench/providers/docker/probe.py) свой тест обязан упасть именно провалом
проверки (`FAILED (failures=N)` без `errors=`), а не ошибкой. Иначе печатает
`FAIL: ...` и выходит 1.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PROBE = "bench/providers/docker/probe.py"
T = "tests.test_probe.ScraplingAdapterTests."
TESTS = {
    "quiet": T + "test_scrapling_cf_gate_navigation_started_during_read_is_not_quiet",
    "deadline": T + "test_scrapling_cf_gate_deadline_boundaries",
    "first": T + "test_scrapling_cf_gate_first_read_waits_for_pending_navigation",
    "forget": T + "test_scrapling_cf_gate_forgets_navigation_after_fetch",
    "frame": T + "test_scrapling_cf_gate_ignores_child_frame_requests",
}
# (имя, старая строка, новая строка, тест, который обязан упасть)
MUTANTS = (
    ("M1 спокойный шаг без проверки незавершённых запросов",
     "if detected is False and current == previous and not navigation.pending_requests:",
     "if detected is False and current == previous:", "quiet"),
    ("M2 дедлайн в цикле <= 1000 -> < 0",
     "        if remaining_ms <= 1000:\n",
     "        if remaining_ms < 0:\n", "deadline"),
    ("M2b дедлайн в цикле <= 1000 -> < 1000",
     "        if remaining_ms <= 1000:\n",
     "        if remaining_ms < 1000:\n", "deadline"),
    ("M3 первое чтение без проверки незавершённых запросов",
     "    if not navigation.pending_requests:\n        last_detection = _scrapling_needs_cf_solver(",
     "    if True:\n        last_detection = _scrapling_needs_cf_solver(", "first"),
    ("M4 navigate не сбрасывает self._navigation",
     "            self._navigation = None\n            # Scrapling reuses",
     "            # Scrapling reuses", "forget"),
    ("M5 запрос любого фрейма считается навигацией главного",
     "if request.is_navigation_request() and request.frame is page.main_frame:",
     "if request.is_navigation_request():", "frame"),
    ("M6 нет проверки дедлайна на входе",
     "    if _scrapling_remaining_ms() < 1000:\n        return False\n    last_detection",
     "    last_detection", "deadline"),
)


def run(tree, names):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HOME=str(tree))
    proc = subprocess.run([sys.executable, "-m", "unittest", "-q", *names], cwd=tree,
                          env=env, capture_output=True, text=True, timeout=600)
    return proc.returncode, (proc.stdout + proc.stderr).strip().splitlines()


def main():
    errors = []
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp)
        for part in ("bench", "tests"):
            shutil.copytree(ROOT / part, tree / part)
        source = (tree / PROBE).read_text(encoding="utf-8")
        rc, out = run(tree, list(TESTS.values()))
        if rc != 0:
            errors.append(f"без мутанта тесты раунда 4 не прошли: {out[-1:] if out else out}")
        for name, old, new, test in MUTANTS:
            if source.count(old) != 1:
                errors.append(f"{name}: исходная строка встречается {source.count(old)} раз")
                continue
            (tree / PROBE).write_text(source.replace(old, new, 1), encoding="utf-8")
            rc, out = run(tree, [TESTS[test]])
            last = out[-1] if out else ""
            if rc == 0:
                errors.append(f"{name}: мутант выжил ({TESTS[test]})")
            elif not (last.startswith("FAILED (failures=") and "errors=" not in last):
                errors.append(f"{name}: тест упал не провалом проверки: {last}")
        (tree / PROBE).write_text(source, encoding="utf-8")
    for error in errors:
        print(f"FAIL: {error}")
    if not errors:
        print("ok")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
