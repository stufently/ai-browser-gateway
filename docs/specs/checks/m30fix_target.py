"""Цель стенда M30-fix: HTTP-сервер в изолированной docker-сети.

Владеет постановщик; исполнитель его не правит. Запускает m30fix_stand.sh.
Пути:
  /clean    обычная страница без признаков Cloudflare, текст «m30fix clean page»;
  /cfmark   200 с заголовком «Just a moment...» (признак CF-заглушки для
            detect_challenge), без cType и без виджета; текст «m30fix cf marker».
Каждый запрос печатается в stderr: `TARGET <path> authz=<0|1>`.
"""
import http.server
import sys

CLEAN = (b"<html><head><title>M30fix clean</title></head><body>"
         b"<p>m30fix clean page</p></body></html>")
CFMARK = (b"<html><head><title>Just a moment...</title></head><body>"
          b"<p>m30fix cf marker</p></body></html>")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        authz = 1 if self.headers.get("Authorization") else 0
        sys.stderr.write(f"TARGET {path} authz={authz}\n")
        body = {"/clean": CLEAN, "/cfmark": CFMARK}.get(path)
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
