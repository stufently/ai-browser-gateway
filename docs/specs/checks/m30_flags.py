"""Чекер M30: главный процесс Chrome запущен без MediaRouter в --disable-features.

Владеет постановщик. Запуск внутри образа с браузером:
  python3 m30_flags.py patchright|scrapling
Печатает `ok` и выходит 0 или печатает `FAIL: ...` и выходит 1.

MediaRouter в дефолтном --disable-features у patchright до 1.64.2 —
признак автоматизации (Fingerprint Pro: chromium_automation). Браузер
запускается так же, как его запускает проба (канал chrome), но headless:
флаги главного процесса от этого не зависят. Флаги читаются из
/proc/<pid>/cmdline процесса Chrome без --type= (главный процесс).
"""
import os
import sys


def main_process_features():
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as f:
                argv = f.read().split(b"\0")
        except OSError:
            continue
        args = [a.decode("utf-8", "replace") for a in argv if a]
        if not args or "chrome" not in os.path.basename(args[0]):
            continue
        if any(a.startswith("--type=") for a in args):
            continue
        feats = [a.split("=", 1)[1] for a in args if a.startswith("--disable-features=")]
        found.append(",".join(feats).split(","))
    return found


def check(found):
    if not found:
        return "FAIL: главный процесс Chrome не найден"
    for feats in found:
        if "MediaRouter" in feats:
            return "FAIL: MediaRouter в --disable-features: " + ",".join(feats)
    return "ok"


def run_patchright():
    from patchright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        try:
            browser.new_page().goto("about:blank")
            return check(main_process_features())
        finally:
            browser.close()


def run_scrapling():
    from scrapling.fetchers import StealthySession

    session = StealthySession(headless=True, real_chrome=True, google_search=False)
    session.__enter__()
    try:
        return check(main_process_features())
    finally:
        session.__exit__(None, None, None)


def main():
    which = sys.argv[1] if len(sys.argv) > 1 else ""
    runners = {"patchright": run_patchright, "scrapling": run_scrapling}
    if which not in runners:
        print("FAIL: usage: m30_flags.py patchright|scrapling")
        return 1
    try:
        verdict = runners[which]()
    except Exception as exc:  # noqa: BLE001 — любой сбой запуска = FAIL с причиной
        verdict = f"FAIL: {type(exc).__name__}: {str(exc)[:300]}"
    print(verdict)
    return 0 if verdict == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
