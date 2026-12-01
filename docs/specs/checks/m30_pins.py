"""Чекер M30: пины базовых образов, пакетов и constraints в Dockerfile'ах.

Владеет постановщик. Запуск из корня клона (хватает голого python):
  python3 docs/specs/checks/m30_pins.py      ->  печатает `ok`
Иначе печатает `FAIL: ...` по каждой проблеме и выходит 1.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BOOKWORM = ("python:3.14.10-slim-bookworm@sha256:"
            "e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d")
SLIM = ("python:3.14.10-slim@sha256:"
        "f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604")
DOCKER_CLI = ("docker:29.10.1-cli@sha256:"
              "4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25")
PROV = "bench/providers/docker/"

# Файл -> (ожидаемый FROM, обязательные подстроки, constraints-файл или None).
EXPECT = {
    "deploy/Dockerfile.oneshot": (BOOKWORM, [
        "curl_cffi==0.17.0", "patchright==1.64.4", "playwright==1.64.1",
        '"scrapling[fetchers]==0.5.2"',
        "cmp $SP/playwright/driver/node $SP/patchright/driver/node",
    ], "deploy/oneshot-constraints.txt"),
    "deploy/Dockerfile": (SLIM, ["COPY --from=" + DOCKER_CLI], None),
    PROV + "Dockerfile.curl_cffi": (BOOKWORM, ['"curl_cffi==0.17.0"'],
                                    PROV + "constraints/curl_cffi.txt"),
    PROV + "Dockerfile.patchright": (BOOKWORM, ['"patchright==1.64.4"'],
                                     PROV + "constraints/patchright.txt"),
    PROV + "Dockerfile.playwright": (BOOKWORM, ['"playwright==1.64.1"'],
                                     PROV + "constraints/playwright.txt"),
    PROV + "Dockerfile.scrapling": (BOOKWORM, ['"scrapling[fetchers]==0.5.2"'],
                                    PROV + "constraints/scrapling.txt"),
    PROV + "Dockerfile.camoufox": (BOOKWORM, ['"camoufox[geoip]==0.5.6"'], None),
    PROV + "Dockerfile.primp": (BOOKWORM, ['"primp==2.0.0"'], None),
    PROV + "Dockerfile.pydoll": (BOOKWORM, ['"pydoll-python==2.26.0"'], None),
    PROV + "Dockerfile.curl": (BOOKWORM, [], None),
    PROV + "Dockerfile.rss": (SLIM, [], None),
    PROV + "Dockerfile.wayback": (SLIM, [], None),
}
# Пины, которые обязаны стоять в constraints-файле.
LOCK_PINS = {
    "deploy/oneshot-constraints.txt": ["curl-cffi==0.17.0", "patchright==1.64.4",
                                       "playwright==1.64.1", "scrapling==0.5.2"],
    PROV + "constraints/curl_cffi.txt": ["curl-cffi==0.17.0"],
    PROV + "constraints/patchright.txt": ["patchright==1.64.4"],
    PROV + "constraints/playwright.txt": ["playwright==1.64.1"],
    PROV + "constraints/scrapling.txt": ["scrapling==0.5.2", "patchright==1.64.4",
                                         "playwright==1.64.1", "curl-cffi==0.17.0"],
}
LINE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*==[A-Za-z0-9.+!_-]+")


def check():
    errors = []
    found = sorted(str(p.relative_to(ROOT)) for p in (ROOT / PROV).glob("Dockerfile.*"))
    found += ["deploy/Dockerfile", "deploy/Dockerfile.oneshot"]
    for name in sorted(set(found) - set(EXPECT)):
        errors.append(f"{name}: неизвестный Dockerfile")
    for name, (base, needles, lock) in EXPECT.items():
        path = ROOT / name
        if not path.is_file():
            errors.append(f"{name}: нет файла")
            continue
        text = path.read_text(encoding="utf-8")
        froms = re.findall(r"^FROM\s+(\S+)", text, re.M)
        if froms != [base]:
            errors.append(f"{name}: FROM {froms} вместо [{base}]")
        for needle in needles:
            if needle not in text:
                errors.append(f"{name}: нет {needle!r}")
        for ref in re.findall(r"--from=(\S+)", text):
            if "@sha256:" not in ref:
                errors.append(f"{name}: COPY --from={ref} без дайджеста")
        if lock is not None:
            # Строго: `COPY <lock> /tmp/constraints.txt` и строка
            # `RUN pip install --no-cache-dir -c /tmp/constraints.txt ...`,
            # обе вне комментариев.
            code = [l for l in text.splitlines() if not l.lstrip().startswith("#")]
            src = lock if name == "deploy/Dockerfile.oneshot" else lock[len(PROV):]
            if f"COPY {src} /tmp/constraints.txt" not in code:
                errors.append(f"{name}: нет строки 'COPY {src} /tmp/constraints.txt'")
            pip = [l for l in code if l.startswith("RUN pip install ")]
            if len(pip) != 1 or not pip[0].startswith(
                    "RUN pip install --no-cache-dir -c /tmp/constraints.txt "):
                errors.append(f"{name}: pip install не с -c /tmp/constraints.txt: {pip}")
    for lock, pins in LOCK_PINS.items():
        path = ROOT / lock
        if not path.is_file():
            errors.append(f"{lock}: нет файла")
            continue
        lines = [l.strip() for l in path.read_text(encoding="utf-8").splitlines()]
        entries = [l for l in lines if l and not l.startswith("#")]
        bad = [l for l in entries if not LINE.fullmatch(l)]
        if bad:
            errors.append(f"{lock}: строки не вида имя==версия: {bad[:3]}")
        if entries != sorted(entries) or len(entries) != len({e.split('==')[0] for e in entries}):
            errors.append(f"{lock}: не отсортирован или есть дубли")
        for pin in pins:
            if pin not in entries:
                errors.append(f"{lock}: нет {pin}")
        if any(e.split("==")[0] in ("pip", "setuptools", "wheel") for e in entries):
            errors.append(f"{lock}: pip/setuptools/wheel в constraints")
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
