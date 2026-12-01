"""Цель стенда M30-fix: HTTP-сервер в изолированной docker-сети.

Владеет постановщик; исполнитель его не правит. Запускает m30fix_stand.sh.
Пути:
  /clean    обычная страница без признаков Cloudflare, текст «m30fix clean page»;
  /cfmark   200 с заголовком «Just a moment...» (признак CF-заглушки для
            detect_challenge), без cType и без виджета; текст «m30fix cf marker»;
  /redir-cf?ms=N&to=D     200 «Redirecting», через N мс (по умолчанию 50) после
                          load уходит скриптом на /cfmark?d=D;
  /redir-clean?ms=N&to=D  то же, но уходит на /clean?d=D.
Параметр d=D у любого пути — задержка ответа D мс (по умолчанию 0, до 10 с).
Каждый запрос печатается в stderr: `TARGET <path> authz=<0|1>`.
"""
import http.server
import sys
import time

CLEAN = (b"<html><head><title>M30fix clean</title></head><body>"
         b"<p>m30fix clean page</p></body></html>")
CFMARK = (b"<html><head><title>Just a moment...</title></head><body>"
          b"<p>m30fix cf marker</p></body></html>")


def redirect(target, ms):
    return (f"<html><head><title>Redirecting</title></head><body><p>Redirecting</p>"
            f"<script>addEventListener('load',function(){{setTimeout(function(){{"
            f"location.href='{target}';}},{ms});}});</script></body></html>").encode()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        path, _, query = self.path.partition("?")
        args = {"ms": 50, "d": 0, "to": 0}
        for part in query.split("&"):
            name, _, value = part.partition("=")
            if name in args and value.isdigit():
                args[name] = min(int(value), 10000)
        ms, delay = args["ms"], args["d"]
        if delay:
            time.sleep(delay / 1000)
        authz = 1 if self.headers.get("Authorization") else 0
        sys.stderr.write(f"TARGET {path} authz={authz}\n")
        body = {"/clean": CLEAN, "/cfmark": CFMARK,
                "/redir-cf": redirect(f"/cfmark?d={args['to']}", ms),
                "/redir-clean": redirect(f"/clean?d={args['to']}", ms)}.get(path)
        if body is None:
            self.send_response(404)
            body = b"not found"
        else:
            self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
