#!/usr/bin/env python3
"""onplatform studio: a design studio in the browser, driven by Claude Code.

Claude Code starts this file as the plugin's MCP server (see .mcp.json).
It speaks MCP over stdin/stdout and, once Claude calls `studio_open`, also
serves the studio on http://127.0.0.1:<port>. Nothing listens on any other
interface and nothing goes online.

    Claude Code  --stdio/MCP-->  this process  --HTTP-->  the studio in a browser
                 <--requests--                 <--clicks, "make this bolder"--

The browser shows every screen of the design live. When the person clicks a
part of a screen and asks for a change, the request is queued here and
handed to Claude in one of two ways:

  * `studio_next_request`, a tool Claude calls between edits, which waits
    for the next request. Works in every Claude Code session.
  * a channel event, when the session was started with channels for this
    plugin (`--channels plugin:onplatform@onplatform`, or the development
    flag). Then a request reaches Claude even while it is idle.

Run it by hand to try the studio without Claude Code:

    python3 studio/server.py --serve ./design        # prints the address

Standard library only, like the rest of the plugin's scripts.
"""

import argparse
import hashlib
import json
import os
import queue
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent
UI = HERE / "ui"
WORKFLOW = PLUGIN / ".claude" / "skills" / "design-workflow"
VERSION = "1.0.0"
SKIP = {".git", "node_modules", "__pycache__", ".visual-review", ".studio"}
TYPES = {
    ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8", ".json": "application/json",
    ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
    ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf",
    ".otf": "font/otf", ".md": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8",
}


def log(*args):
    """stdout belongs to MCP; everything human goes to stderr."""
    print("[studio]", *args, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# What the studio knows about the design folder

def read_text(path, limit=None):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit) if limit else f.read()
    except OSError:
        return ""


def folder_version(root):
    """Changes whenever a file in the folder is added, removed or edited."""
    newest, count = 0.0, 0
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP]
        for f in files:
            try:
                newest = max(newest, os.stat(os.path.join(dirpath, f)).st_mtime)
                count += 1
            except OSError:
                pass
    return f"{newest:.3f}-{count}"


KINDS = {
    "iphone": "ios", "ios": "ios", "ipad": "ipados", "ipados": "ipados",
    "mac": "macos", "macos": "macos", "android": "android", "web": "web",
}


def describe(root):
    """Name, platform, screens, sheets and states, read from the files."""
    root = Path(root)
    html = read_text(root / "index.html")
    design_md = read_text(root / "DESIGN.md", 4000)
    name, kind = root.name, "ios"
    m = re.search(r"^#\s+(.+)$", design_md, re.M)
    if m and m.group(1).strip().lower() in ("design direction", "design"):
        m = None  # the scaffold's placeholder heading
    if m:
        title = m.group(1).strip()
        parts = re.split(r"\s+[—–-]\s+", title, maxsplit=1)
        name = parts[0].strip()
        if len(parts) > 1:
            kind = KINDS.get(parts[1].strip().lower().split()[0], kind)
    else:
        t = re.search(r"<title>([^<]+)</title>", html, re.I)
        if t:
            name = t.group(1).strip()
        k = re.search(r"^`(ios|ipados|macos|android|web)`", design_md, re.M)
        if k:
            kind = k.group(1)
    if "md-" in html and "ios-" not in html:
        kind = "android"
    elif re.search(r'class="[^"]*\bmac-window\b', html):
        kind = "macos"

    screens, sheets = [], []
    for m in re.finditer(r'<[a-zA-Z][^>]*\sdata-(screen|sheet)-id="([^"]+)"', html):
        kind_, sid = m.group(1), m.group(2)
        if any(x["id"] == sid for x in screens + sheets):
            continue
        if kind_ == "sheet":
            sheets.append({"id": sid, "label": label_for(html, m.start(), sid), "how": "sheet"})
            continue
        how = "push" if (re.search(r'data-push="%s"' % re.escape(sid), html)
                         and not re.search(r'data-go="%s"' % re.escape(sid), html)) else "go"
        screens.append({"id": sid, "label": label_for(html, m.start(), sid), "how": how})
    states = list(dict.fromkeys(re.findall(r'data-set="([^"]+)"', html))) or ["populated"]
    return {
        "name": name, "kind": kind, "screens": screens, "sheets": sheets,
        "states": states, "exists": bool(html), "folder": str(root),
    }


def label_for(html, start, sid):
    """A screen's own title, else its id in title case."""
    chunk = html[start:start + 4000]
    opening = chunk[:chunk.find(">") + 1]
    m = re.search(r'aria-label="([^"]{2,40})"', opening)
    if m:
        return m.group(1)
    m = re.search(r'class="[^"]*(?:ios-navbar__title|ios-largetitle|largetitle|ios-sheet__title|'
                  r'md-top-app-bar__title|m3-top-app-bar__title)[^"]*"[^>]*>\s*([^<]{2,40})<', chunk)
    if not m:
        m = re.search(r"<h[12][^>]*>\s*([^<]{2,40})<", chunk)
    if m:
        return m.group(1).strip()
    return sid.replace("-", " ").replace("_", " ").title()


def locate(root, opening_tag, nth=0):
    """The line in index.html where an element's opening tag sits."""
    html = read_text(Path(root) / "index.html")
    if not html or not opening_tag:
        return None
    # Match on tag name plus class, which survives attribute reordering.
    tag = re.match(r"<\s*([a-zA-Z0-9-]+)", opening_tag)
    cls = re.search(r'class="([^"]*)"', opening_tag)
    if not tag:
        return None
    pat = r"<%s\b[^>]*" % re.escape(tag.group(1))
    if cls:
        pat += r'class="%s"' % re.escape(cls.group(1))
    hits = [m.start() for m in re.finditer(pat, html)]
    if not hits:
        return None
    pos = hits[min(nth, len(hits) - 1)]
    return html.count("\n", 0, pos) + 1


def run_checks(root):
    """check_design.py's static pass, parsed into rows. Fast (~0.1 s)."""
    script = WORKFLOW / "check_design.py"
    if not (Path(root) / "index.html").exists():
        return {"ran": False, "rows": [], "summary": "Nothing to check yet."}
    try:
        out = subprocess.run(
            [sys.executable, str(script), str(root), "--no-browser"],
            capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ran": False, "rows": [], "summary": f"The checks could not run: {e}"}
    rows = []
    for line in out.splitlines():
        m = re.match(r"\s+(ok|warn|FAIL)\s+(.*)", line)
        if m:
            text = re.sub(r"^index\.html:\s*", "", m.group(2))
            if "playwright not installed" in text:
                continue
            rows.append({"level": m.group(1).lower(), "text": text})
    fails = sum(r["level"] == "fail" for r in rows)
    passed = sum(r["level"] == "ok" for r in rows)
    return {"ran": True, "rows": rows, "fails": fails, "passed": passed,
            "summary": (f"{fails} check{'s' if fails != 1 else ''} failing" if fails
                        else f"All {passed} checks pass")}


def inbox_path(cwd):
    """Where the UserPromptSubmit hook looks for requests still waiting."""
    key = hashlib.sha1(os.path.realpath(cwd).encode()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / "onplatform-studio" / f"{key}.json"


# --------------------------------------------------------------------------
# Shared state between the MCP side and the HTTP side

class Studio:
    def __init__(self):
        self.lock = threading.RLock()
        self.root = None
        self.httpd = None
        self.port = None
        self.token = secrets.token_urlsafe(18)
        self.requests = []          # every request the person sent
        self.feed = []              # what the activity column shows
        self.waiting = 0            # studio_next_request calls now waiting
        self.cond = threading.Condition(self.lock)
        self.listeners = set()      # SSE queues
        self.version = ""
        self.checks = {"ran": False, "rows": [], "summary": "Nothing to check yet."}
        self.critic = None          # the design-critic's last verdict
        self.status = {"text": "Waiting for Claude", "busy": False}
        self.channel = None         # a function that pushes a channel event
        self.next_id = 1

    # -- events to the browser
    def emit(self, kind, data):
        msg = f"event: {kind}\ndata: {json.dumps(data)}\n\n"
        for q in list(self.listeners):
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass

    def add_feed(self, who, text, **extra):
        item = {"who": who, "text": text, "at": time.time(), **extra}
        with self.lock:
            self.feed.append(item)
            self.feed = self.feed[-200:]
        self.emit("feed", item)
        return item

    def set_status(self, text, busy=True, screen=None):
        with self.lock:
            self.status = {"text": text, "busy": busy, "screen": screen}
        self.emit("status", self.status)

    def snapshot(self):
        with self.lock:
            return {
                "design": describe(self.root) if self.root else None,
                "feed": self.feed[-80:], "status": self.status,
                "checks": self.checks, "critic": self.critic,
                "listening": self.waiting > 0 or self.channel is not None,
                "version": self.version,
                "requests": {r["id"]: r["state"] for r in self.requests},
            }

    # -- the folder
    def open(self, folder, port=0):
        root = Path(folder).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        with self.lock:
            changed = root != self.root
            self.root = root
            if changed:
                self.version = ""
            if self.httpd is None:
                self.httpd, self.port = start_http(self, port)
                threading.Thread(target=self.watch, daemon=True).start()
        if changed:
            self.emit("design", describe(root))
        return f"http://127.0.0.1:{self.port}/"

    def watch(self):
        """Poll the folder; on a change, tell the browser and re-run checks."""
        while True:
            time.sleep(0.5)
            root = self.root
            if root is None:
                continue
            v = folder_version(root)
            if v != self.version:
                first = not self.version
                self.version = v
                self.emit("version", {"version": v, "design": describe(root)})
                self.checks = run_checks(root)
                self.emit("checks", self.checks)
                if not first:
                    pass

    def persist(self):
        """Tell the prompt hook how many requests wait, so a session that
        stopped listening still hears about them on the next prompt."""
        try:
            path = inbox_path(os.getcwd())
            path.parent.mkdir(parents=True, exist_ok=True)
            waiting = [r for r in self.requests if not r["delivered"]]
            path.write_text(json.dumps({
                "pid": os.getpid(), "url": f"http://127.0.0.1:{self.port}/",
                "waiting": len(waiting),
                "asks": [r["text"][:80] or kind_label(r["kind"]) for r in waiting][:5],
            }))
        except OSError:
            pass

    # -- requests from the person
    def submit(self, body):
        text = (body.get("text") or "").strip()
        kind = body.get("kind") or "change"
        if not text and kind == "change":
            return None
        target = body.get("target") or None
        if target and self.root and target.get("opening"):
            target["line"] = locate(self.root, target["opening"], target.get("nth", 0))
        with self.lock:
            rid = f"r{self.next_id}"
            self.next_id += 1
            req = {"id": rid, "kind": kind, "text": text, "target": target,
                   "view": body.get("view") or {}, "at": time.time(),
                   "state": "queued", "delivered": False}
            self.requests.append(req)
            self.cond.notify_all()
        self.add_feed("you", text or kind_label(kind), id=rid, kind=kind,
                      target=summary_of(target))
        # A session with channels on hears it right away, unless Claude is
        # already sitting in studio_next_request, which will take it.
        if self.channel and self.waiting == 0:
            if self.channel(req):
                req["delivered"] = True
                req["state"] = "sent"
                self.emit("request", {"id": rid, "state": "sent"})
        self.persist()
        return req

    def take(self, wait):
        deadline = time.time() + wait
        with self.cond:
            self.waiting += 1
            self.emit("listening", {"listening": True})
            try:
                while True:
                    for r in self.requests:
                        if not r["delivered"]:
                            r["delivered"] = True
                            r["state"] = "working"
                            self.emit("request", {"id": r["id"], "state": "working"})
                            self.persist()
                            return r
                    left = deadline - time.time()
                    if left <= 0:
                        return None
                    self.cond.wait(min(left, 5))
            finally:
                self.waiting -= 1
                self.emit("listening", {"listening": self.waiting > 0 or self.channel is not None})


def kind_label(kind):
    return {"export-figma": "Export to Figma", "export-swiftui": "Export to SwiftUI",
            "export-compose": "Export to Jetpack Compose", "critic": "Run the critic",
            "new-screen": "Add a screen"}.get(kind, kind)


def summary_of(target):
    if not target:
        return None
    bits = [target.get("screenLabel") or target.get("screen")]
    t = (target.get("text") or "").strip()
    if t:
        bits.append(f"“{t[:40]}”")
    else:
        bits.append(target.get("tag", "element"))
    return " · ".join(b for b in bits if b)


def request_for_claude(req, root):
    """The text Claude reads for one request."""
    lines = [f"Studio request {req['id']} from the person:", f"  {req['text'] or kind_label(req['kind'])}"]
    if req["kind"] != "change":
        lines.append(f"  Action: {kind_label(req['kind'])}")
    v = req.get("view") or {}
    if v:
        lines.append(f"  Viewing: {v.get('screenLabel') or v.get('screen') or 'first screen'}"
                     f" · {v.get('appearance', 'light')} · state {v.get('state', 'populated')}")
    t = req.get("target")
    if t:
        where = f"{root}/index.html:{t['line']}" if t.get("line") else f"{root}/index.html"
        lines.append(f"  Selected: {t.get('opening', '')[:200]}")
        if t.get("text"):
            lines.append(f"  Its text: “{t['text'][:120]}”")
        lines.append(f"  Where: {where}")
        if t.get("selector"):
            lines.append(f"  Selector: {t['selector']}")
        if t.get("styles"):
            lines.append("  Renders as: " + ", ".join(f"{k} {v}" for k, v in t["styles"].items()))
        if t.get("screen"):
            lines.append(f"  On screen: {t['screen']}")
    lines.append(f"When it's done, call studio_reply with id {req['id']} and one short sentence.")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# HTTP

DARK_RE = re.compile(r"prefers-color-scheme\s*:\s*dark", re.I)
LIGHT_RE = re.compile(r"prefers-color-scheme\s*:\s*light", re.I)


def force_scheme(text, appearance):
    """Make the design's media queries answer as if the system were light or dark.

    A frame can't change prefers-color-scheme on its own, so the server
    rewrites the query: in the dark path every `prefers-color-scheme: dark`
    block always applies and every `light` block never does."""
    on, off = "min-width: 0px", "max-width: 0px"
    if appearance == "dark":
        return LIGHT_RE.sub(off, DARK_RE.sub(on, text))
    return DARK_RE.sub(off, LIGHT_RE.sub(on, text))


def start_http(studio, port):
    class Handler(BaseHTTPRequestHandler):
        server_version = "onplatform-studio"

        def log_message(self, fmt, *args):
            pass

        def local(self):
            host = (self.headers.get("Host") or "").lower()
            return re.fullmatch(r"(localhost|127\.0\.0\.1)(:\d+)?", host) is not None

        def same_origin(self):
            origin = self.headers.get("Origin")
            if origin is None:
                return True
            return origin in (f"http://127.0.0.1:{studio.port}", f"http://localhost:{studio.port}")

        def send(self, code, body, ctype="application/json", extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self.local():
                return self.send(403, "forbidden", "text/plain")
            url = urlparse(self.path)
            path = unquote(url.path)
            if path in ("/", "/index.html"):
                page = read_text(UI / "index.html").replace("{{TOKEN}}", studio.token)
                return self.send(200, page, TYPES[".html"])
            if path.startswith("/ui/"):
                return self.file(UI, path[4:])
            if path.startswith("/kit/fonts/"):
                return self.file(PLUGIN / ".claude" / "skills" / "ui-kit-for-apple-platforms" / "fonts", path[11:])
            if path == "/api/state":
                return self.send(200, studio.snapshot())
            if path == "/api/events":
                return self.events()
            m = re.match(r"^/design/(light|dark)/(.*)$", path)
            if m:
                if studio.root is None:
                    return self.send(404, "no design open", "text/plain")
                return self.file(studio.root, m.group(2) or "index.html", scheme=m.group(1))
            return self.send(404, "not found", "text/plain")

        def do_POST(self):
            if not self.local() or not self.same_origin():
                return self.send(403, {"error": "forbidden"})
            if self.headers.get("X-Studio-Token") != studio.token:
                return self.send(403, {"error": "bad token"})
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(min(length, 200_000)) or b"{}")
            except ValueError:
                return self.send(400, {"error": "not json"})
            path = urlparse(self.path).path
            if path == "/api/request":
                req = studio.submit(body)
                if req is None:
                    return self.send(400, {"error": "empty"})
                return self.send(200, {"id": req["id"], "state": req["state"],
                                       "listening": studio.waiting > 0 or studio.channel is not None})
            if path == "/api/check":
                studio.checks = run_checks(studio.root) if studio.root else studio.checks
                studio.emit("checks", studio.checks)
                return self.send(200, studio.checks)
            return self.send(404, {"error": "not found"})

        def file(self, base, rel, scheme=None):
            base = Path(base).resolve()
            target = (base / rel).resolve()
            if base not in target.parents and target != base:
                return self.send(403, "outside the folder", "text/plain")
            if target.is_dir():
                target = target / "index.html"
            if not target.is_file():
                return self.send(404, "not found", "text/plain")
            ext = target.suffix.lower()
            ctype = TYPES.get(ext, "application/octet-stream")
            if scheme and ext in (".html", ".css"):
                data = force_scheme(read_text(target), scheme).encode()
            else:
                data = target.read_bytes()
            return self.send(200, data, ctype)

        def events(self):
            q = queue.Queue(maxsize=500)
            studio.listeners.add(q)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(b": hello\n\n")
                self.wfile.flush()
                while True:
                    try:
                        msg = q.get(timeout=15)
                    except queue.Empty:
                        msg = ": ping\n\n"
                    self.wfile.write(msg.encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                studio.listeners.discard(q)

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    last = None
    for p in ([port] if port else range(8770, 8800)):
        try:
            httpd = Server(("127.0.0.1", p), Handler)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            log(f"serving on http://127.0.0.1:{p}/")
            return httpd, p
        except OSError as e:
            last = e
    raise RuntimeError(f"no free port for the studio: {last}")


# --------------------------------------------------------------------------
# MCP over stdio

INSTRUCTIONS = """\
The onplatform studio shows the design Claude is building in the person's browser, live, and lets them click any part of a screen and ask for a change.

- `studio_open` starts it for a design folder and opens the browser. Give the person the address it returns.
- While you build, call `studio_status` with a few words on what you are doing ("Building the Today screen"); the studio shows it.
- After each piece of work, call `studio_next_request` to hear what the person asks for in the studio. Each request names the element they selected and the line in index.html. Do what it asks in the design files, then call `studio_reply` with its id and one short sentence. Then call `studio_next_request` again. When it returns that nothing came in, stop listening and end your turn with one line saying the studio stays open.
- Studio requests may also arrive as <channel source="studio" request_id="..."> events; treat them exactly the same, and ignore one whose id you already answered.
- After the design-critic agent reviews the design, call `studio_critic` with its verdict so the studio shows it. Export buttons stay blocked while the critic or the checks fail.
"""

TOOLS = [
    {
        "name": "studio_open",
        "description": "Open the onplatform studio for a design folder: serves it on 127.0.0.1 and opens the person's browser. Returns the address.",
        "inputSchema": {"type": "object", "properties": {
            "folder": {"type": "string", "description": "The design folder (holds index.html and DESIGN.md). Created if missing."},
            "open_browser": {"type": "boolean", "description": "Open the browser (default true). False for terminal-only use."},
        }, "required": ["folder"]},
    },
    {
        "name": "studio_status",
        "description": "Show a few words in the studio about what Claude is doing now, e.g. 'Building the Today screen'. done=true when finished.",
        "inputSchema": {"type": "object", "properties": {
            "text": {"type": "string"}, "done": {"type": "boolean"},
            "screen": {"type": "string", "description": "data-screen-id being worked on, so the studio can show it"},
        }, "required": ["text"]},
    },
    {
        "name": "studio_next_request",
        "description": "Wait for the next change the person asks for in the studio and return it, with the element they selected and where it is in index.html. Returns a 'nothing came in' note after wait_seconds.",
        "inputSchema": {"type": "object", "properties": {
            "wait_seconds": {"type": "integer", "description": "How long to wait, 5-600 (default 180)."},
        }},
    },
    {
        "name": "studio_reply",
        "description": "Answer a studio request once it's done (or say why it can't be): one short sentence the person sees next to their request.",
        "inputSchema": {"type": "object", "properties": {
            "id": {"type": "string"}, "text": {"type": "string"},
        }, "required": ["id", "text"]},
    },
    {
        "name": "studio_critic",
        "description": "Show the design-critic's verdict in the studio. verdict 'pass' unblocks export; 'fail' keeps it blocked. notes: the top issues, one line each.",
        "inputSchema": {"type": "object", "properties": {
            "verdict": {"type": "string", "enum": ["pass", "fail"]},
            "notes": {"type": "array", "items": {"type": "string"}},
        }, "required": ["verdict"]},
    },
]


class MCP:
    def __init__(self, studio, channel_on):
        self.studio = studio
        self.out = threading.Lock()
        self.channel_on = channel_on

    def write(self, msg):
        with self.out:
            sys.stdout.write(json.dumps(msg) + "\n")
            sys.stdout.flush()

    def push(self, req):
        root = self.studio.root
        self.write({"jsonrpc": "2.0", "method": "notifications/claude/channel", "params": {
            "content": request_for_claude(req, root),
            "meta": {"request_id": req["id"], "kind": req["kind"]},
        }})
        return True

    def serve(self):
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "id" in msg and msg.get("method") == "tools/call":
                threading.Thread(target=self.call, args=(msg,), daemon=True).start()
            elif "id" in msg and "method" in msg:
                self.handle(msg)

    def handle(self, msg):
        method, mid = msg["method"], msg["id"]
        if method == "initialize":
            caps = {"tools": {}}
            caps["experimental"] = {"claude/channel": {}}
            if self.channel_on:
                self.studio.channel = self.push
            requested = (msg.get("params") or {}).get("protocolVersion", "2025-06-18")
            return self.write({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": requested, "capabilities": caps,
                "serverInfo": {"name": "studio", "version": VERSION},
                "instructions": INSTRUCTIONS,
            }})
        if method == "tools/list":
            return self.write({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        if method == "ping":
            return self.write({"jsonrpc": "2.0", "id": mid, "result": {}})
        self.write({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}})

    def call(self, msg):
        params = msg.get("params") or {}
        name, args = params.get("name"), params.get("arguments") or {}
        try:
            text = tool(self.studio, name, args)
            result = {"content": [{"type": "text", "text": text}]}
        except Exception as e:  # report, don't die: the session keeps going
            result = {"content": [{"type": "text", "text": f"studio: {e}"}], "isError": True}
        self.write({"jsonrpc": "2.0", "id": msg["id"], "result": result})


def tool(studio, name, args):
    if name == "studio_open":
        url = studio.open(args["folder"])
        d = describe(studio.root)
        opened = ""
        if args.get("open_browser", True) and not os.environ.get("ONPLATFORM_STUDIO_NO_BROWSER"):
            try:
                opened = " (opened in the browser)" if webbrowser.open(url) else ""
            except Exception:
                opened = ""
        studio.set_status("Claude is ready", busy=False)
        n = len(d["screens"])
        what = f"{d['name']}, {n} screen{'s' if n != 1 else ''}" if d["exists"] else "empty folder, waiting for the first screen"
        return f"Studio: {url}{opened} · {what}"
    if studio.root is None:
        raise RuntimeError("the studio isn't open yet; call studio_open with the design folder first")
    if name == "studio_status":
        done = bool(args.get("done"))
        studio.set_status(args["text"], busy=not done, screen=args.get("screen"))
        return "shown"
    if name == "studio_next_request":
        wait = max(5, min(int(args.get("wait_seconds") or 180), 600))
        studio.set_status("Listening for your next change", busy=False)
        req = studio.take(wait)
        if req is None:
            return (f"Nothing came in from the studio in {wait} s. It stays open at "
                    f"http://127.0.0.1:{studio.port}/ ; stop listening for now.")
        studio.set_status(f"Working on: {req['text'][:60] or kind_label(req['kind'])}", busy=True,
                          screen=(req.get("target") or {}).get("screen") or (req.get("view") or {}).get("screen"))
        return request_for_claude(req, studio.root)
    if name == "studio_reply":
        rid = args["id"]
        for r in studio.requests:
            if r["id"] == rid:
                r["state"] = "done"
                r["delivered"] = True
        studio.emit("request", {"id": rid, "state": "done"})
        studio.add_feed("claude", args["text"], reply_to=rid)
        studio.set_status("Done", busy=False)
        return "shown"
    if name == "studio_critic":
        studio.critic = {"verdict": args["verdict"], "notes": args.get("notes") or [], "at": time.time()}
        studio.emit("critic", studio.critic)
        verdict = "passes" if args["verdict"] == "pass" else "doesn't pass yet"
        studio.add_feed("critic", f"The critic says the design {verdict}.", notes=studio.critic["notes"])
        return "shown"
    raise RuntimeError(f"unknown tool {name}")


def channel_enabled():
    """True when this session loaded the studio as a channel.

    Claude Code drops channel events silently when it didn't, so the
    server looks at how its parent was started rather than guess."""
    if os.environ.get("ONPLATFORM_STUDIO_CHANNEL"):
        return os.environ["ONPLATFORM_STUDIO_CHANNEL"] not in ("0", "false", "no")
    try:
        ppid = os.getppid()
        cmd = ""
        proc = Path(f"/proc/{ppid}/cmdline")
        if proc.exists():
            cmd = proc.read_bytes().replace(b"\0", b" ").decode(errors="replace")
        else:
            cmd = subprocess.run(["ps", "-o", "args=", "-p", str(ppid)],
                                 capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return False
    return bool(re.search(r"--(channels|dangerously-load-development-channels)\b[^-]*(plugin:onplatform|server:studio)", cmd))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--serve", metavar="FOLDER", help="serve the studio for a folder without Claude Code")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--open", action="store_true", help="with --serve, open the browser")
    args = ap.parse_args()
    studio = Studio()
    if args.serve:
        url = studio.open(args.serve, args.port)
        print(f"onplatform studio: {url}  (Ctrl-C stops it)", flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return
    MCP(studio, channel_enabled()).serve()


if __name__ == "__main__":
    main()
