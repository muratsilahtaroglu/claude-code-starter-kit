"""Local web viewer for the work board — stdlib `http.server`, 127.0.0.1 only.

Routes:
  GET  /                  the single-page viewer (static/index.html)
  GET  /api/board         the LAST snapshot (.keel/board.json) — written only when /keel-board runs
  GET  /api/file          ?path=<repo-relative .md> — the text of one report, for the detail panel
  GET  /api/live          live rounds (reports/live/*/round.json + verdicts.jsonl), derived state
  POST /api/live/verdict  the ONE write route: the owner's mark on one live test, appended to that
                          round's verdicts.jsonl (live.py). Nothing else is ever written.

Security, because a local server is still a server:
  - binds 127.0.0.1; a request whose Host header is not localhost/127.0.0.1 is refused (DNS
    rebinding: a web page cannot point a name it controls at our port and read the repo);
  - /api/file serves ONLY `.md` files whose REAL path is inside the repo, never through a
    symlink, never a dotfile/dot-directory (`.env`, `.git`, `.claude`), never a name matching a
    secret pattern; everything else is 404 — no listing, no other extension;
  - the one write route needs a per-start random token embedded in the page (another local
    page cannot forge it), a loopback Host AND Origin, JSON under 16 KB, and a body the Verdict
    model accepts; it appends to an EXISTING round only, and never commits (rules §10.42: the
    owner writes the verdicts file through this page, the orchestrator commits it at sync).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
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
MAX_POST = 16_384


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


def make_handler(root: str, cache: SnapshotCache, port: int, lang: str, token: str = ""):
    # DNS-rebinding guard: the NAME must be loopback. The port is not checked — an editor's port
    # forward (VS Code Remote, `ssh -L 9000:127.0.0.1:8765`) arrives as localhost:<its own port>.
    host_ok = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?", re.I | re.A)
    index_path = os.path.join(HERE, "static", "index.html")

    class Handler(BaseHTTPRequestHandler):
        server_version = "keel-board"
        timeout = 15   # a Content-Length larger than the body must not pin a thread forever

        def log_message(self, *args):   # quiet: one line per request is noise in a terminal
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")   # the page holds the token: no framing
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; img-src data:; "
                             "frame-ancestors 'none'; form-action 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802 — http.server's naming
            if not host_ok.fullmatch(self.headers.get("Host", "")):
                return self._send(403, b"forbidden host", "text/plain; charset=utf-8")
            url = urlparse(self.path)
            q = parse_qs(url.query)
            if url.path == "/":
                with open(index_path, "rb") as fh:
                    html = fh.read().replace(b"__KEEL_LANG__", lang.encode()[:5]) \
                        .replace(b"__KEEL_TOKEN__", token.encode())
                return self._send(200, html, "text/html; charset=utf-8")
            if url.path == "/api/board":
                try:
                    body = cache.get()
                except Exception as exc:  # noqa: BLE001 — surface the error to the page
                    msg = json.dumps({"error": "%s: %s" % (type(exc).__name__, exc)})
                    return self._send(500, msg.encode(), "application/json")
                return self._send(200, body, "application/json; charset=utf-8")
            if url.path == "/api/live":
                try:
                    import live
                    body = json.dumps(live.snapshot(root), ensure_ascii=False).encode()
                except Exception as exc:  # noqa: BLE001
                    body = json.dumps({"error": "%s: %s" % (type(exc).__name__, exc)}).encode()
                    return self._send(500, body, "application/json")
                return self._send(200, body, "application/json; charset=utf-8")
            if url.path == "/api/file":
                full = safe_md_path(root, (q.get("path") or [""])[0])
                if not full:
                    return self._send(404, b"not available", "text/plain; charset=utf-8")
                with open(full, "rb") as fh:
                    data = fh.read(MAX_FILE)
                return self._send(200, data, "text/plain; charset=utf-8")
            return self._send(404, b"not found", "text/plain; charset=utf-8")

        def _json(self, code: int, obj):
            return self._send(code, json.dumps(obj, ensure_ascii=False).encode(),
                              "application/json; charset=utf-8")

        def do_POST(self):  # noqa: N802
            if urlparse(self.path).path != "/api/live/verdict" or not token:
                return self._send(405, b"read-only", "text/plain; charset=utf-8")
            origin = self.headers.get("Origin", "")
            if not host_ok.fullmatch(self.headers.get("Host", "")) or (
                    origin and not re.fullmatch(r"https?://" + host_ok.pattern, origin, re.I | re.A)):
                return self._json(403, {"error": "forbidden host/origin"})
            if not secrets.compare_digest(self.headers.get("X-Keel-Token", ""), token):
                return self._json(403, {"error": "bad token — reload the page"})
            if self.headers.get_content_type() != "application/json":
                return self._json(415, {"error": "json only"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if not 0 < n <= MAX_POST:
                return self._json(413, {"error": "body too large or empty"})
            import live
            try:
                v = live.Verdict.model_validate_json(self.rfile.read(n))
                rec = live.append_verdict(root, v)
            except LookupError as exc:
                return self._json(404, {"error": str(exc)})
            except live.StaleTest as exc:
                return self._json(409, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001 — a validation message is for the owner
                msg = str(exc)
                if hasattr(exc, "errors"):
                    msg = "; ".join(e.get("msg", "") for e in exc.errors())
                return self._json(400, {"error": msg[:500]})
            return self._json(200, {"ok": True, "verdict": rec})

        def do_PUT(self):  # noqa: N802
            self._send(405, b"read-only", "text/plain; charset=utf-8")

        do_DELETE = do_PATCH = do_PUT  # noqa: N815

    return Handler


def _ports(reserved) -> Optional[set]:
    """`reserved_ports` as written by a person: a list, one number, "8035, 8139", 8035.0.
    None = something unreadable is in it — the caller refuses to start (fail closed)."""
    if reserved is None or reserved == "":
        return set()
    items = reserved if isinstance(reserved, (list, tuple, set)) else [reserved]
    out = set()
    for x in items:
        for tok in re.split(r"[,;\s]+", str(x).strip()):
            if not tok:
                continue
            try:
                f = float(tok)
            except ValueError:
                return None
            if f != int(f) or not 0 < f < 65536:
                return None
            out.add(int(f))
    return out


def _free_port(start: int, reserved: set) -> Optional[int]:
    """The next port after `start` that 127.0.0.1 can bind right now and is not reserved."""
    import socket
    for p in range(start + 1, min(start + 200, 65535)):
        if p in reserved:
            continue
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    return None


def serve(root: str, port: int, snapshot: str, lang: str, reserved=()):
    ports = _ports(reserved)
    if ports is None:
        print("[keel] reserved_ports in .claude/keel-board.json is unreadable (%r) — not starting; "
              "write a list of port numbers" % (reserved,))
        return 1
    if port in ports:
        print("[keel] port %d is in reserved_ports (.claude/keel-board.json) — pick another: --port N"
              % port)
        return 1
    cache = SnapshotCache(snapshot)
    try:
        cache.get()
    except FileNotFoundError as exc:
        # The live-rounds tab works without a board snapshot; the board tabs say what is missing.
        print("[keel] %s — live rounds still served" % exc)
    token = secrets.token_urlsafe(24)
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(root, cache, port, lang, token))
    except OSError as exc:
        free = _free_port(port, ports)
        print("[keel] cannot listen on 127.0.0.1:%d (%s) — pick another: --port N, or "
              "\"port\" in .claude/keel-board.json" % (port, exc.strerror or exc))
        if free:
            print("[keel] free now: make board PORT=%d   (or: board.py --port %d)" % (free, free))
        return 1
    print("[keel] work board: http://127.0.0.1:%d  (read-only board; live-round marks are the "
          "only write; Ctrl-C to stop)" % port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
