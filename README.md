# Report-Viewer

Browser-viewable reports (Markdown with Mermaid/KaTeX, HTML dashboards, Excalidraw boards, Reveal.js slides) with a feedback loop between reader and agent. Works with any agent that can run `curl`.

## Quick Start

```bash
bash start.sh
# → http://localhost:8765
```

Needs Python 3.9+ and bash. `SKILL.md` describes the workflow for agents, including settings and security.

## Updating

```bash
clawhub update report-viewer   # or git pull
bash start.sh                  # replaces the running version
```

Reports, comments and quiz results live in `~/.report_viewer` and `~/.local/share/report-viewer`, not in the skill folder. They are kept, and old comments are converted when they are read. All API calls from 0.1.x still work. Back up your own changes inside the skill folder first, for example to templates.

What changes when you come from 0.1.x:

| Change | What to do |
|---|---|
| Only reachable from this machine by default (since 0.1.1) | Set `REPORT_VIEWER_HOST=0.0.0.0` and `REPORT_VIEWER_BASE_URL` in `~/.report_viewer/env` |
| Other devices need a token (since 0.1.5) | Open `/?token=<token>` once, or set `REPORT_VIEWER_AUTH=off` |
| `source_path` only for calls from the same machine, inside `REPORT_VIEWER_ROOT` | Send `content`, or set `REPORT_VIEWER_ROOT` |
| Other sites cannot embed the viewer | Set `REPORT_VIEWER_FRAME_ANCESTORS` |
| HTML reports with scripts, and all reports published before 0.1.5, run in a sandbox | Comment on them as a whole. Publish Markdown, slides and drawings again to mark text |
| Old Markdown reports have no stored source | Publish them again to edit them in the browser |
| Comments are sent as a batch | Click **Send**; drafts are only in your browser |
| Interface in English | – |

To go back, install the old version (`clawhub install report-viewer --version 0.1.5 --force`) and restart the viewer. It can still read the data, but ignores versions, threads and statuses.

## What the viewer can do

### 1. Publish reports
`POST /api/publish` publishes or revises a report (`md`, `html`, `excalidraw`, `revealjs`, `flashcard`). It is served under `/view/<filename>`; the URL stays the same across versions, and `/diff/<filename>` shows what changed.

### 2. Feedback loop
Readers mark text, or click an image or diagram, and collect comments in a sidebar. **Send** hands them over as one batch. The agent waits with `scripts/wait-feedback.sh <filename>`, answers in threads, sets a status and publishes a new version. The page shows all of this live. **Approve** ends the loop.

#### How the agent is woken

```
Agent                     wait-feedback.sh            Viewer                 Browser
  | start in background ------> |                        |                      |
  | end turn (no tokens used)   | GET /api/feedback ---> |                      |
  |                             |   (held open <= 50 s,  | -- agent waiting --> |
  |                             |    then asked again)   |                      |
  |                             |                        | <------ Send ------- |
  |                             | <----- feedback ------ |                      |
  | <-- process exits: new turn |                        |                      |
  | reply, status, new version ------------------------> | ---- live update --> |
  | start the script again with the new cursor           |                      |
```

- The viewer never contacts the agent. The agent platform starts a new turn because a background process has ended. OpenClaw does this; no webhook or configuration is needed.
- The `cursor` is a bookmark: the next wait only returns newer feedback.
- Platforms without this feature can run the script in the foreground, or ask after the user has written in the chat.
- The wait ends after a time limit (default one hour) or when the platform restarts. Comments stay stored, and the sidebar shows whether an agent is waiting.

**Edit** opens Markdown and Reveal.js reports in an editor with live preview. Saving creates a new version. The agent cannot overwrite such an edit by accident: publishing then requires `base_revision`.

Drafts live in the browser (`localStorage`) until they are sent.

### 3. Interactive quizzes (working)
HTML quiz pages served under `/view/<filename>`. Supported question types:

| Type | Fields | Evaluation |
|------|--------|------------|
| `mc` | `q`, `options`, `correct` (index), `why` | click an option |
| `tf` | `q`, `correct` (true/false), `why` | click true or false |
| `cloze` | `q` (with `__` gap), `answer`, `why` | typed input |
| `text` | `q`, `answer` (several accepted answers: `;` separated), `why` | typed input |

Quiz results post to `/api/quiz/result` on completion and appear on `/quiz-results`.

### 4. Flashcards (working)
Flashcard pages served under `/view/<filename>`. Each card shows a question on the front; the learner flips it, then rates it right or wrong. Card data is `{ q, a }`. Results post to `/api/quiz/result`.

### 5. Templates in `references/`
- `quiz-template.html` — quiz page with placeholder `QUESTIONS` array
- `flashcard-template.html` — flashcard page with placeholder `CARDS` array
- `weekly-status.md`, `research-summary.md`, `architecture-decision.md` — Markdown report templates
- `CUSTOM.md` — how to add your own template

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/publish` | Publish or overwrite a report |
| GET | `/api/health` | Health check |
| GET | `/api/reports` | List all reports |
| DELETE | `/api/reports/<filename>` | Delete report + comments |
| GET | `/api/comments` | List comments (`?filename=`, `?status=open,needs_input`) |
| POST | `/api/comments` | Add one comment |
| PATCH | `/api/comments/<id>` | Change `status`, `text` or `kind` |
| POST | `/api/comments/<id>/replies` | Reply in the thread, optional `status` |
| POST | `/api/comments/<id>/resolve` | Mark as done |
| DELETE | `/api/comments/<id>` | Delete a comment |
| POST | `/api/feedback` | Submit several comments at once |
| GET | `/api/feedback` | Agent: new feedback (`?filename=&after=<cursor>&wait=<0-55>`) |
| GET | `/api/reports/<filename>/state` | Browser: live state (`?since=<token>&wait=<0-25>`) |
| POST | `/api/reports/<filename>/approve` | Approve the current version |
| GET | `/api/reports/<filename>/revisions` | Stored versions |
| GET, PUT | `/api/reports/<filename>/source` | Read or edit the Markdown source |
| POST | `/api/preview` | Render Markdown without storing it |
| GET | `/edit/<filename>` | Editor |
| GET | `/diff/<filename>` | Changes between versions (`?from=&to=`) |
| POST | `/api/quiz/result` | Save a quiz attempt result |
| GET | `/api/quiz/results` | List all quiz results |
| DELETE | `/api/quiz/results` | Delete quiz results |
| GET | `/quiz-results` | Quiz results dashboard |
| GET | `/view/<filename>` | Serve a published report |
| GET | `/quiz/<filename>` | Serve quiz template (legacy query mode) |

## Tests

```bash
~/.report_viewer/venv/bin/python -m unittest discover tests
node tests/e2e.cjs   # browser test, see the header of the file
```

## Design decision: static assets

The viewer bundles `static/lib/mermaid/mermaid.min.js`, `static/lib/katex/*` and `static/lib/excalidraw-viewer.js` directly in the repo instead of loading them from a CDN or requiring `npm install` at startup.

**Why:**

- **Offline-first:** The viewer works without external network access (exception: Excalidraw, see `SKILL.md`).
- **No build step:** The skill starts with `python3 app.py` and needs no `npm` or bundler on the target.
- **Deterministic:** Same library versions on every machine; no "works on my machine" from CDN version drift.

**Comparison with other public OpenClaw skill libraries** (researched 2026-11-23):

| Library | Skills | Static UI assets |
|---------|--------|------------------|
| `FreedomIntelligence/OpenClaw-Medical-Skills` | 869 | None — pure `SKILL.md` + `references/` Markdown |
| `tuya/tuya-openclaw-skills` | 1 | None — `SKILL.md` + Markdown + Python scripts |

These are procedure skills without an interactive UI, so they don't need UI libraries. The report-viewer is a special case because it serves an interactive HTML page. That's why it bundles its own libraries.

## License

MIT-0
