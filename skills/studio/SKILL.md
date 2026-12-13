---
description: Open the onplatform studio, a live design canvas in the browser, and design with it. Click any part of a screen there, ask for a change, and the assistant makes it here.
argument-hint: "<what you want to build> | <design folder> [--no-browser]"
disable-model-invocation: true
---

# The studio

What to open: $ARGUMENTS

The studio is this plugin's own MCP server (`studio`). Its tools are
`studio_open`, `studio_status`, `studio_next_request`, `studio_reply` and
`studio_critic`. It serves on 127.0.0.1 only; nothing goes online.

Scripts live in `${CLAUDE_PLUGIN_ROOT}/.claude/skills/design-workflow/`; below,
`D` stands for that folder.

## 1. Open it

- If the arguments name a folder that holds `index.html`, that's the design.
  Otherwise they're a brief: the design goes in `./design` (or a folder named
  after the app if `./design` already holds another one).
- Call `studio_open` with the folder. With `--no-browser`, pass
  `open_browser: false`.
- Tell the person in one line: the address, and that they can click any part
  of a screen there and ask for a change.

## 2. Build it, in view

For a brief, follow the `onplatform:design-workflow` skill exactly as
`/onplatform:design` does (settle the brief, scaffold with `D/new_project.py`,
build real content and every state, check, stress, critic). The studio adds
two habits:

- **Scaffold first**, so screens appear in the studio within the first
  minute, then fill them in.
- **Say what you're doing**: `studio_status` with a few words and the
  `screen` id you're on ("Building Today", screen `today`) before each
  screen, and `done: true` when a step is finished. Keep it to one call per
  step, not per edit.

## 3. The critic decides when it's done

The studio's checks panel runs `check_design.py` on every save. A design is
not done while it fails. When it passes, hand the folder to the
`onplatform:design-critic` agent, fix what it ranks highest, and call
`studio_critic` with its verdict (`pass` or `fail`) and its top notes, one
line each. Export stays blocked in the studio until both pass. Look at the
renders in `.visual-review/` yourself before calling anything finished:
passing checks is not the same as looking right.

## 4. Listen

Then call `studio_next_request`. Each request says what the person asked,
the element they selected (its opening tag, its text, how it renders) and the
line in `index.html` where it is.

- **A change**: make it in the design files, keep the kit's recipes, run
  `check_design.py`, then `studio_reply` with the id and one sentence on what
  changed. If it can't be done well (it would break the platform's
  conventions or the design's own rules), say so in the reply and offer the
  closest good version.
- **`export-figma`**: follow `/onplatform:figma` for this folder.
- **`export-swiftui`**: follow `/onplatform:handoff`; ask in the terminal
  where the Xcode project should go if it isn't clear.
- **`export-compose`**: build a Jetpack Compose project with the
  `onplatform:ui-kit-for-android` skill (`build_m3_theme.py` for the theme),
  one composable per screen and state, keeping every screen and state.
- **`export-store`**: follow `/onplatform:store`.
- **`critic`**: run the design-critic agent and report with `studio_critic`.

Before any export, the checks and the critic must pass. If the critic hasn't
run since the last change, run it first.

After each request, call `studio_next_request` again. When it says nothing
came in, stop and end your turn with one line: the studio stays open, and
anything asked there is picked up the next time the person writes here.

Requests can also arrive as `<channel source="studio" ...>` events, when
the CLI was started with channels for this plugin. Handle them the same
way and reply with `studio_reply`.

## Terminal only

With `--no-browser`, the person may never open the address. After each
round, render with `python3 D/render_review.py <folder>`, look at the
screenshots, and give their paths in the reply, so the work can be judged
without the studio.
