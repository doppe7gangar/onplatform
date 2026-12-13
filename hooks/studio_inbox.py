#!/usr/bin/env python3
"""On each prompt: mention requests waiting in the onplatform studio.

When the assistant isn't listening (it ended its turn), a change asked for in the
studio waits on the studio server. The next time the person writes in the
terminal, this adds one line of context so the assistant picks the requests up
with studio_next_request. Silent when the studio isn't open or nothing waits.
"""

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    cwd = data.get("cwd") or os.getcwd()
    key = hashlib.sha1(os.path.realpath(cwd).encode()).hexdigest()[:16]
    path = Path(tempfile.gettempdir()) / "onplatform-studio" / f"{key}.json"
    try:
        inbox = json.loads(path.read_text())
    except (OSError, ValueError):
        return
    try:
        os.kill(int(inbox["pid"]), 0)
    except (OSError, KeyError, ValueError):
        return  # the studio server is gone
    n = inbox.get("waiting", 0)
    if not n:
        return
    asks = "; ".join(f"“{a}”" for a in inbox.get("asks", []))
    note = (f"The onplatform studio ({inbox.get('url')}) has {n} request{'s' if n > 1 else ''} "
            f"from the person waiting: {asks}. After answering this prompt, call studio_next_request "
            f"to take them, one by one, and studio_reply to each.")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": note}}))


if __name__ == "__main__":
    main()
