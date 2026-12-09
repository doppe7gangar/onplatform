#!/usr/bin/env python3
"""The studio: its MCP server, its local web server, and the round trip.

Starts studio/server.py the way Claude Code does (MCP over stdio) and
checks that:

  * it answers initialize, lists its tools and declares the channel;
  * studio_open serves the design on 127.0.0.1 and reads its screens;
  * the web side refuses other hosts, cross-site posts, posts without the
    page's token, and paths outside the folder;
  * the dark path makes the design's dark media queries apply;
  * a request posted from the page comes back from studio_next_request
    with the line it points at, and studio_reply shows up in the page's
    state;
  * with channels on, a request is pushed as a channel event instead;
  * when Playwright is installed, a real click in a frame selects an
    element and "Send to Claude" delivers it.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SERVER = os.path.join(ROOT, "studio", "server.py")
FAILED = []

DESIGN = """<!doctype html>
<meta charset="utf-8">
<title>Pebble</title>
<link rel="stylesheet" href="theme.css">
<style>[data-screen-id][hidden]{display:none}</style>
<div class="demo">
 <div class="demo__bar"><button data-set="populated">Populated</button><button data-set="empty">Empty</button></div>
 <div class="phone">
  <div data-screen-id="home">
   <h1 class="largetitle">Home</h1>
   <p class="hero__figure">42 stones</p>
   <ul><li class="row" data-push="stone">Granite</li></ul>
  </div>
  <div data-screen-id="settings" hidden><h1 class="largetitle">Settings</h1></div>
  <div data-screen-id="stone" hidden><h1 class="largetitle">Granite</h1></div>
  <nav><button data-go="home">Home</button><button data-go="settings">Settings</button></nav>
 </div>
</div>
<script src="prototype.js"></script>
"""
THEME = """:root{--bg:#fff}
@media (prefers-color-scheme: dark){:root{--bg:#000}}
"""


def expect(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        FAILED.append(label)
        if detail:
            print("       " + str(detail)[-600:])


class Client:
    """Just enough of Claude Code's side of MCP."""

    def __init__(self, env=None):
        self.p = subprocess.Popen([sys.executable, SERVER], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, env={**os.environ, "ONPLATFORM_STUDIO_NO_BROWSER": "1", **(env or {})})
        self.next = 1
        self.pending = {}
        self.notes = []
        self.lock = threading.Lock()
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.p.stdout:
            msg = json.loads(line)
            if "id" in msg and msg["id"] in self.pending:
                self.pending[msg["id"]].append(msg)
            elif "method" in msg:
                self.notes.append(msg)

    def call(self, method, params=None, timeout=20):
        with self.lock:
            mid = self.next
            self.next += 1
            box = self.pending[mid] = []
            self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}) + "\n")
            self.p.stdin.flush()
        end = time.time() + timeout
        while not box and time.time() < end:
            time.sleep(0.02)
        return box[0] if box else None

    def tool(self, name, args=None, timeout=20):
        r = self.call("tools/call", {"name": name, "arguments": args or {}}, timeout)
        return r["result"]["content"][0]["text"] if r else None

    def close(self):
        self.p.kill()


def http(url, data=None, headers=None):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def main():
    tmp = tempfile.mkdtemp(prefix="studio-test-")
    design = os.path.join(tmp, "design")
    os.makedirs(design)
    with open(os.path.join(design, "index.html"), "w") as f:
        f.write(DESIGN)
    with open(os.path.join(design, "theme.css"), "w") as f:
        f.write(THEME)
    shutil.copy(os.path.join(ROOT, ".claude", "skills", "design-workflow", "prototype.js"), design)
    with open(os.path.join(tmp, "secret.txt"), "w") as f:
        f.write("outside")

    c = Client()
    try:
        init = c.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "test", "version": "0"}})
        caps = init["result"]["capabilities"]
        expect("initialize declares tools and the claude/channel capability",
               "tools" in caps and "claude/channel" in caps.get("experimental", {}), caps)
        names = [t["name"] for t in c.call("tools/list")["result"]["tools"]]
        expect("lists the five studio tools",
               names == ["studio_open", "studio_status", "studio_next_request", "studio_reply", "studio_critic"], names)

        expect("a tool before studio_open says to open it first",
               "studio_open" in (c.tool("studio_status", {"text": "x"}) or ""))

        out = c.tool("studio_open", {"folder": design})
        m = re.search(r"http://127\.0\.0\.1:(\d+)/", out or "")
        expect("studio_open returns a 127.0.0.1 address and the screen count", m and "3 screens" in out, out)
        base = m.group(0)

        status, page = http(base)
        token = re.search(r'name="studio-token" content="([^"]+)"', page).group(1)
        expect("the studio page arrives with its token", status == 200 and len(token) > 16)

        state = json.loads(http(base + "api/state")[1])
        d = state["design"]
        expect("reads the screens, how each opens, and the states",
               [(s["id"], s["label"], s["how"]) for s in d["screens"]] ==
               [("home", "Home", "go"), ("settings", "Settings", "go"), ("stone", "Granite", "push")]
               and d["states"] == ["populated", "empty"], d)

        dark = http(base + "design/dark/theme.css")[1]
        light = http(base + "design/light/theme.css")[1]
        expect("the dark path turns the dark media query on", "min-width: 0px" in dark and "prefers-color-scheme" not in dark, dark)
        expect("the light path turns it off", "max-width: 0px" in light, light)

        expect("a file outside the folder is refused",
               http(base + "design/light/../../secret.txt")[0] in (403, 404) and
               http(base + "design/light/%2e%2e/secret.txt")[0] in (403, 404))

        req = urllib.request.Request(base + "api/state", headers={"Host": "evil.example"})
        try:
            code = urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            code = e.code
        expect("a request for another host name is refused (DNS rebinding)", code == 403, code)

        body = {"kind": "change", "text": "Make this bolder",
                "target": {"opening": '<p class="hero__figure">', "nth": 0, "text": "42 stones",
                           "selector": "p.hero__figure", "screen": "home", "screenLabel": "Home",
                           "styles": {"font": "17px Regular (400)"}}}
        expect("a post without the page's token is refused", http(base + "api/request", body)[0] == 403)
        expect("a cross-site post is refused even with the token",
               http(base + "api/request", body, {"X-Studio-Token": token, "Origin": "https://evil.example"})[0] == 403)

        status, out = http(base + "api/request", body, {"X-Studio-Token": token, "Origin": base.rstrip("/")})
        rid = json.loads(out).get("id")
        expect("the page's own post is queued", status == 200 and rid == "r1", out)

        hook = os.path.join(ROOT, "hooks", "studio_inbox.py")
        said = subprocess.run([sys.executable, hook], input=json.dumps({"cwd": os.getcwd()}),
                              capture_output=True, text=True).stdout
        expect("the prompt hook tells Claude a request is waiting",
               "1 request" in said and "Make this bolder" in said and "studio_next_request" in said, said)

        got = c.tool("studio_next_request", {"wait_seconds": 5})
        said = subprocess.run([sys.executable, hook], input=json.dumps({"cwd": os.getcwd()}),
                              capture_output=True, text=True).stdout
        expect("and goes quiet once it was taken", said.strip() == "", said)
        expect("studio_next_request returns it with the line it points at",
               got and "Make this bolder" in got and "index.html:11" in got and "42 stones" in got, got)

        t0 = time.time()
        none = c.tool("studio_next_request", {"wait_seconds": 5}, timeout=15)
        expect("with nothing queued it waits, then says nothing came in",
               none and "Nothing came in" in none and time.time() - t0 >= 4.5, none)

        holder = {}
        th = threading.Thread(target=lambda: holder.update(r=c.tool("studio_next_request", {"wait_seconds": 20}, 30)))
        th.start()
        time.sleep(0.5)
        http(base + "api/request", {"kind": "export-figma", "text": ""}, {"X-Studio-Token": token})
        th.join(10)
        expect("a waiting studio_next_request wakes as soon as a request arrives",
               "Export to Figma" in (holder.get("r") or ""), holder)

        c.tool("studio_reply", {"id": "r1", "text": "Made the figure semibold."})
        c.tool("studio_critic", {"verdict": "fail", "notes": ["Two heroes on Home"]})
        state = json.loads(http(base + "api/state")[1])
        expect("studio_reply and studio_critic show in the page's state",
               any(f["who"] == "claude" and "semibold" in f["text"] for f in state["feed"])
               and state["critic"]["verdict"] == "fail", state["feed"])

        with open(os.path.join(design, "index.html"), "a") as f:
            f.write("<!-- edit -->\n")
        time.sleep(1.2)
        v2 = json.loads(http(base + "api/state")[1])["version"]
        expect("an edit to the folder changes the version the page watches", v2 != state["version"])

        if os.environ.get("SKIP_BROWSER"):
            print("  skip browser pass (SKIP_BROWSER)")
        else:
            browser_pass(base, c)
    finally:
        c.close()

    # Channels on: a request becomes a channel event straight away.
    c = Client({"ONPLATFORM_STUDIO_CHANNEL": "1"})
    try:
        c.call("initialize", {"protocolVersion": "2025-06-18"})
        out = c.tool("studio_open", {"folder": design})
        base = re.search(r"http://127\.0\.0\.1:\d+/", out).group(0)
        token = re.search(r'content="([^"]+)"', http(base)[1].split('name="studio-token"')[1]).group(1)
        http(base + "api/request", {"kind": "change", "text": "Calmer"}, {"X-Studio-Token": token})
        time.sleep(0.5)
        ev = [n for n in c.notes if n["method"] == "notifications/claude/channel"]
        expect("with channels on, a request is pushed as a channel event",
               ev and "Calmer" in ev[0]["params"]["content"] and ev[0]["params"]["meta"]["request_id"] == "r1", c.notes)
        later = c.tool("studio_next_request", {"wait_seconds": 5}, 15)
        expect("and isn't handed out a second time", "Nothing came in" in (later or ""), later)
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if FAILED:
        print(f"{len(FAILED)} failed")
        sys.exit(1)
    print("studio: all passed")


def browser_pass(base, c):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  skip browser pass (playwright not installed)")
        return
    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception:
            exe = os.environ.get("CHROMIUM") or "/opt/pw-browsers/chromium"
            b = p.chromium.launch(executable_path=exe)
        page = b.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base)
        page.wait_for_timeout(1500)
        labels = page.locator(".frame__label > span:first-child").all_inner_texts()
        expect("the canvas shows one frame per screen", labels == ["Home", "Settings", "Granite"], labels)
        shown = page.frame_locator('.frame[data-id="settings"] iframe').locator('[data-screen-id="settings"]').is_visible()
        expect("each frame opens its own screen", shown)
        bar = page.frame_locator('.frame[data-id="home"] iframe').locator(".demo__bar").is_visible()
        expect("the design's own state bar is hidden in the frames", not bar)
        page.frame_locator('.frame[data-id="home"] iframe').locator(".hero__figure").click()
        page.wait_for_timeout(200)
        expect("a click in Select mode selects the element",
               page.locator("#sel-tag").inner_text() == "p.hero__figure", page.locator("#sel-tag").inner_text())
        page.fill("#ask-text", "Bigger, please")
        page.click("#ask-send")
        got = c.tool("studio_next_request", {"wait_seconds": 5})
        expect("Send to Claude delivers the request with its target",
               got and "Bigger, please" in got and "hero__figure" in got and "On screen: home" in got, got)
        expect("no script errors in the studio", not errors, errors)
        b.close()


if __name__ == "__main__":
    main()
