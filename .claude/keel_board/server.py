"""Local, READ-ONLY web viewer for the work board — stdlib `http.server`, 127.0.0.1 only.

Routes (GET only):
  /             the single-page viewer (static/index.html)
  /api/board    the LAST snapshot (.keel/board.json) — written only when /keel-board runs
  /api/file     ?path=<repo-relative .md> — the text of one report, for the detail panel

Security, because a local server is still a server:
  - binds 127.0.0.1; a request whose Host header is not localhost/127.0.0.1 is refused (DNS
    rebinding: a web page cannot point a name it controls at our port and read the repo);
  - /api/file serves ONLY `.md` files whose REAL path is inside the repo, never through a
    symlink, never a dotfile/dot-directory (`.env`, `.git`, `.claude`), never a name matching a
    secret pattern; everything else is 404 — no listing, no other extension;
  - no write route exists (Step 1 is read-only; rules §10.42 keeps one writer per shared file).
"""

from __future__ import annotations

import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
# STRONG words (secret, credential, password, api key/token, private key) are refused as a
# separate word ANYWHERE in a dir or file stem: `aws_prod_credentials`, `db_password_reset`.
# AMBIGUOUS words (token, key, private, env) only when they ARE the name, with at most one
# qualifier: `tokens.md`, `my.env.local` refused; `token-budget.md`, `key-decisions.md`,
# `private-beta-plan.md` are ordinary docs and stay readable.
SECRET_NAME = re.compile(r"(?i)(?:^|[._-])(?:secrets?|credentials?|passwords?|passwd|"
                         r"api[._-]?(?:keys?|tokens?)|private[._-]?keys?)(?:[._-]|$)"
                         r"|^(?:[a-z0-9]+[._-])?(?:env|tokens?|keys?|private)"
                         r"(?:[._-](?:local|prod|production|dev|staging|test|old|bak|backup|\d+))?$"
                         r"|\.(?:key|pem|p12)$")
MAX_FILE = 2_000_000


def safe_md_path(root: str, rel: str):
    """The absolute path of a repo-relative Markdown file the viewer may show — or None."""
    if not rel or "\x00" in rel or rel.startswith(("/", "\\")) or not rel.endswith(".md"):
        return None
    parts = rel.replace("\\", "/").split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        return None
    if any(SECRET_NAME.search(p) for p in parts[:-1] + [parts[-1][:-3]]):   # dirs too
        return None
    root_real = os.path.realpath(root)
    full = os.path.join(root_real, *parts)
    real = os.path.realpath(full)
    if real != full or not real.startswith(root_real + os.sep):   # a symlink somewhere on the way
        return None
    if not os.path.isfile(real):
        return None
    return real


class SnapshotCache:
    """Serves the LAST snapshot `/keel-board` wrote — the server never rebuilds the board itself.
    Refreshing is a deliberate act (the skill, run by the orchestrator or a solo session), so
    the page shows `generated_at` and a stale board is visibly stale, never silently recomputed."""

    def __init__(self, snapshot: str):
        self.snapshot = snapshot
        self.lock = threading.Lock()
        self.mtime, self.payload = None, None

    def get(self) -> bytes:
        with self.lock:
            try:
                m = os.stat(self.snapshot).st_mtime_ns
            except OSError:
                raise FileNotFoundError("no snapshot at %s — run /keel-board (or `make board-json`)"
                                        % self.snapshot) from None
            if m != self.mtime:
                with open(self.snapshot, "rb") as fh:
                    self.payload = fh.read()
                self.mtime = m
            return self.payload


def make_handler(root: str, cache: SnapshotCache, port: int, lang: str):
    # DNS-rebinding guard: the NAME must be loopback. The port is not checked — an editor's port
    # forward (VS Code Remote, `ssh -L 9000:127.0.0.1:8765`) arrives as localhost:<its own port>.
    host_ok = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?", re.I | re.A)
    index_path = os.path.join(HERE, "static", "index.html")

    class Handler(BaseHTTPRequestHandler):
        server_version = "keel-board"

        def log_message(self, *args):   # quiet: one line per request is noise in a terminal
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; img-src data:")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802 — http.server's naming
            if not host_ok.fullmatch(self.headers.get("Host", "")):
                return self._send(403, b"forbidden host", "text/plain; charset=utf-8")
            url = urlparse(self.path)
            q = parse_qs(url.query)
            if url.path == "/":
                with open(index_path, "rb") as fh:
                    html = fh.read().replace(b"__KEEL_LANG__", lang.encode()[:5])
                return self._send(200, html, "text/html; charset=utf-8")
            if url.path == "/api/board":
                try:
                    body = cache.get()
                except Exception as exc:  # noqa: BLE001 — surface the error to the page
                    msg = json.dumps({"error": "%s: %s" % (type(exc).__name__, exc)})
                    return self._send(500, msg.encode(), "application/json")
                return self._send(200, body, "application/json; charset=utf-8")
            if url.path == "/api/file":
                full = safe_md_path(root, (q.get("path") or [""])[0])
                if not full:
                    return self._send(404, b"not available", "text/plain; charset=utf-8")
                with open(full, "rb") as fh:
                    data = fh.read(MAX_FILE)
                return self._send(200, data, "text/plain; charset=utf-8")
            return self._send(404, b"not found", "text/plain; charset=utf-8")

        def do_POST(self):  # noqa: N802
            self._send(405, b"read-only", "text/plain; charset=utf-8")

        do_PUT = do_DELETE = do_PATCH = do_POST  # noqa: N815

    return Handler


def serve(root: str, port: int, snapshot: str, lang: str):
    cache = SnapshotCache(snapshot)
    try:
        cache.get()
    except FileNotFoundError as exc:
        print("[keel] %s" % exc)
        return 1
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(root, cache, port, lang))
    except OSError as exc:
        print("[keel] cannot listen on 127.0.0.1:%d (%s) — pick another: --port N, or "
              "\"port\" in .claude/keel-board.json" % (port, exc.strerror or exc))
        return 1
    print("[keel] work board: http://127.0.0.1:%d  (read-only snapshot; Ctrl-C to stop)" % port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
