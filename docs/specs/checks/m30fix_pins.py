"""Чекер M30-fix: пины M30 с новым playwright в образе провайдера playwright.

Владеет постановщик. Запуск из корня клона (хватает голого python):
  python3 docs/specs/checks/m30fix_pins.py   ->  печатает `ok`
Берёт ожидания m30_pins.py без изменений и меняет только две записи
образа провайдера playwright: пакет playwright==1.65.2 и libatomic1
(драйвер node в playwright 1.65.x без неё не стартует) и пин в
constraints/playwright.txt. One-shot и scrapling остаются на 1.64.1.
Иначе печатает `FAIL: ...` по каждой проблеме и выходит 1.
"""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLAYWRIGHT = "playwright==1.65.2"


def load_m30():
    spec = importlib.util.spec_from_file_location("m30_pins", HERE / "m30_pins.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check():
    m30 = load_m30()
    dockerfile = m30.PROV + "Dockerfile.playwright"
    lock = m30.PROV + "constraints/playwright.txt"
    base, _needles, lock_file = m30.EXPECT[dockerfile]
    m30.EXPECT[dockerfile] = (base, [f'"{PLAYWRIGHT}"', "libatomic1"], lock_file)
    m30.LOCK_PINS[lock] = [PLAYWRIGHT]
    errors = m30.check()
    text = (m30.ROOT / dockerfile).read_text(encoding="utf-8")
    if "playwright==1.64.1" in text:
        errors.append(f"{dockerfile}: остался playwright==1.64.1")
    return errors


def main():
    errors = check()
    for error in errors:
        print(f"FAIL: {error}")
    if not errors:
        print("ok")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
