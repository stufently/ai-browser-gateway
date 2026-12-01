"""Стенд M31 (часть внутри контейнера): Sec-Ch-Ua* при повторе сессии в curl_cffi.

Владеет постановщик. Запускается из m31_stand.sh внутри образа one-shot с
кодом ветки поверх (/opt/abg/probe.py). Сеть контейнера отключена; цель —
локальный HTTP-сервер на 127.0.0.1, он ставит cookie и отдаёт в теле base64
от JSON со всеми заголовками запроса.

Шаги:
1. patchright и scrapling (каждый) с ABG_SESSION_EXPORT=1 открывают цель;
   запоминаются заголовки, которые прислал сам Chrome, и экспортированная
   сессия; в сессии обязан быть объект "ch".
2. hints: curl_cffi повторяет экспортированную сессию каждого браузера как
   есть; Sec-Ch-Ua, Sec-Ch-Ua-Mobile, Sec-Ch-Ua-Platform и User-Agent
   обязаны совпасть с теми, что прислал этот Chrome.
3. fallback: та же сессия без ключа "ch"; заголовки обязаны совпасть с
   выводом из UA по правилу спеки M31.
4. firefox: сессия с UA Firefox без "ch"; ни одного Sec-Ch-Ua* в запросе.
Печатает `ok` или `FAIL: ...`.
"""
import base64
import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROBE = "/opt/abg/probe.py"
CH = ("sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform")
FIREFOX_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"


class Target(BaseHTTPRequestHandler):
    def do_GET(self):
        seen = [[k.lower(), v] for k, v in self.headers.items()]
        payload = base64.b64encode(json.dumps(seen).encode()).decode()
        body = f"<html><body><p>{payload}</p></body></html>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Set-Cookie", "m31=solved; Path=/")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def fail(msg):
    print(f"FAIL: {msg}")
    sys.exit(1)


def probe(provider, url, extra_env, xvfb):
    env = {k: v for k, v in os.environ.items()
           if k not in ("ABG_SESSION", "ABG_SESSION_EXPORT", "ABG_PROXY")}
    env.update(extra_env, ABG_PROVIDER=provider)
    argv = ["python3", PROBE, url, "--content-only", "--include-content", "--budget-ms", "60000"]
    if xvfb:
        argv = ["xvfb-run", "-a", "-s", "-screen 0 1920x1080x24", *argv]
    done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120)
    try:
        result = json.loads(done.stdout)
    except ValueError:
        fail(f"{provider}: не JSON: {done.stdout[:300]!r} {done.stderr[-300:]!r}")
    if result.get("status") != 200:
        fail(f"{provider}: status {result.get('status')}: {done.stderr[-300:]!r}")
    return result


def headers_of(result):
    found = re.search(r"[A-Za-z0-9+/=]{16,}", result.get("text") or "")
    if not found:
        fail(f"в ответе нет заголовков цели: {(result.get('text') or '')[:200]!r}")
    pairs = json.loads(base64.b64decode(found.group(0)))
    out = {}
    for name, value in pairs:
        if name in out:
            fail(f"заголовок {name} пришёл дважды")
        out[name] = value
    return out


def from_ua(ua):
    major = re.search(r"Chrome/(\d+)", ua).group(1)
    brands = f'"Chromium";v="{major}", "Not.A/Brand";v="24", "Google Chrome";v="{major}"'
    if "Windows" in ua:
        platform = "Windows"
    elif "Android" in ua:
        platform = "Android"
    elif "Macintosh" in ua or "Mac OS X" in ua:
        platform = "macOS"
    elif "CrOS" in ua:
        platform = "Chrome OS"
    elif "Linux" in ua:
        platform = "Linux"
    else:
        platform = "Unknown"
    return {"sec-ch-ua": brands, "sec-ch-ua-mobile": "?1" if "Mobile" in ua else "?0",
            "sec-ch-ua-platform": f'"{platform}"'}


def replay(url, session):
    return headers_of(probe("curl_cffi", url, {"ABG_SESSION": json.dumps(session)}, False))


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Target)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/m31"

    for provider in ("patchright", "scrapling"):
        browser = probe(provider, url, {"ABG_SESSION_EXPORT": "1"}, True)
        sent = headers_of(browser)
        session = browser.get("session")
        if not isinstance(session, dict) or not session.get("cookies"):
            fail(f"{provider} не экспортировал сессию: {str(session)[:200]}")
        if any(name not in sent for name in CH):
            fail(f"{provider}: Chrome не прислал Sec-Ch-Ua*: {sorted(sent)}")
        got = replay(url, session)
        for name in (*CH, "user-agent"):
            if got.get(name) != sent.get(name):
                fail(f"hints ({provider}): {name}: curl_cffi {got.get(name)!r} != Chrome {sent.get(name)!r}")
        if not isinstance(session.get("ch"), dict):
            fail(f"hints ({provider}): в сессии нет ch: {sorted(session)}")

    bare = {"ua": session["ua"], "cookies": session["cookies"]}
    got = replay(url, bare)
    want = from_ua(session["ua"])
    for name in CH:
        if got.get(name) != want[name]:
            fail(f"fallback: {name}: {got.get(name)!r} != {want[name]!r}")

    got = replay(url, {"ua": FIREFOX_UA, "cookies": session["cookies"]})
    leaked = [name for name in got if name.startswith("sec-ch-ua")]
    if leaked or got.get("user-agent") != FIREFOX_UA:
        fail(f"firefox: Sec-Ch-Ua* {leaked}, UA {got.get('user-agent')!r}")
    print("ok")


if __name__ == "__main__":
    main()
