"""Цель стенда M30-fix: HTTP-сервер в изолированной docker-сети.

Владеет постановщик; исполнитель его не правит. Запускает m30fix_stand.sh.
Пути:
  /clean    обычная страница без признаков Cloudflare, текст «m30fix clean page»;
  /cfmark   200 с заголовком «Just a moment...» (признак CF-заглушки для
            detect_challenge), без cType и без виджета; текст «m30fix cf marker»;
  /redir-cf?ms=N&to=D     200 «Redirecting», через N мс (по умолчанию 50) после
                          load уходит скриптом на /cfmark?d=D;
  /redir-clean?ms=N&to=D  то же, но уходит на /clean?d=D.
  /go?ms=N&u=P            то же, но уходит на локальный путь P (url-кодирован,
                          начинается с «/»);
  /stream?late=D          200, первая часть HTML («m30fix stream start») сразу,
                          вторая (`__cf_chl` и «m30fix late marker») через D мс;
  /nocontent              204 без тела;
  /download               200 с Content-Disposition: attachment.
Параметр d=D у любого пути — задержка ответа D мс (по умолчанию 0, до 10 с).
Каждый запрос печатается в stderr: `TARGET <path> authz=<0|1>`.
"""
import http.server
import sys
import time
from urllib.parse import unquote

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
        args = {"ms": 50, "d": 0, "to": 0, "late": 0}
        go = "/clean"
        for part in query.split("&"):
            name, _, value = part.partition("=")
            if name in args and value.isdigit():
                args[name] = min(int(value), 10000)
            elif name == "u" and unquote(value).startswith("/"):
                go = unquote(value)
        ms, delay = args["ms"], args["d"]
        if delay:
            time.sleep(delay / 1000)
        authz = 1 if self.headers.get("Authorization") else 0
        sys.stderr.write(f"TARGET {path} authz={authz}\n")
        if path == "/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"<html><head><title>M30fix stream</title></head><body>"
                             b"<p>m30fix stream start</p>" + b" " * 4096)
            self.wfile.flush()
            time.sleep(args["late"] / 1000)
            self.wfile.write(b"<script>var m='__cf_chl';</script><p>m30fix late marker</p></body></html>")
            self.wfile.flush()
            self.close_connection = True
            return
        if path == "/nocontent":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/download":
            data = b"m30fix download"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="m30fix.bin"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        body = {"/clean": CLEAN, "/cfmark": CFMARK,
                "/redir-cf": redirect(f"/cfmark?d={args['to']}", ms),
                "/redir-clean": redirect(f"/clean?d={args['to']}", ms),
                "/go": redirect(go, ms)}.get(path)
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
