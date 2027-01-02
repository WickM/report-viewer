# Changelog

## 1.8.3

Makes updating from the ClawHub versions 0.1.x safe. See "Updating" in `README.md`.

- `start.sh` replaces a running older version and updates the Python packages. Before, the old server kept running.
- Reports with spaces or umlauts in the filename (possible before 0.1.5) work again; 1.8.2 had blocked them.
- `REPORT_VIEWER_FRAME_ANCESTORS` allows other sites, such as a dashboard, to embed the viewer.
- An upgrade test runs against the published old versions.

## 1.8.2

- The comment count on the dashboard is a link that opens the report with its comments.
- The sidebar opens by itself on wide screens when the agent has asked something.
- Agents can set `status` when they add a comment; `SKILL.md` explains how agents comment themselves.
- Security review (see `SECURITY.md`):
  - Requests through a reverse proxy no longer skip the token.
  - The token no longer appears in the log.
  - `source_path` only works for local callers.
  - Report URLs can no longer reach or delete internal files such as the metadata.
  - Limits for quiz results from the sandbox and for waiting requests.
  - Stricter sandbox detection, clickjacking protection, private file permissions, pinned Python packages.
  - KaTeX updated.
- Comments and drawings are only accepted for existing reports.
- Fixed: a link such as "← Reports" inside a quiz or other scripted report opened the next page inside the sandbox, where comments could not load.
- Fixed: fonts for formulas were missing.

## 1.8.1

- Fixed: `scripts/wait-feedback.sh` was not executable. The docs now call both scripts through `bash`, because some installers drop the executable bit.
- Approving a report with open comments asks for confirmation.
- `SKILL.md` and `README.md` explain in detail how a waiting agent is woken.

## 1.8.0

### Added
- Comment sidebar: drafts sent as one batch, threads, status, change/question, approval, undo, comments on the whole report, phone layout.
- Edit mode for Markdown and Reveal.js reports: live preview, local draft, conflict check. `publish` refuses to overwrite such edits unless `base_revision` is sent.
- `GET /api/feedback` long-polls for new feedback; `scripts/wait-feedback.sh` wraps it for any agent.
- Live updates in the browser, and a display of whether an agent is waiting.
- Versions per report (`REPORT_VIEWER_REVISIONS`) with `/diff/<filename>`.
- `publish` accepts `resolve`, and returns `revision`.
- Unit tests and a browser test.

### Fixed
- Comments were lost when two were saved at the same time; the same applied to quiz results and metadata.
- Comments on text with bold parts or links, and on repeated text, are marked at the right place.
- Resolved comments are shown as done. The close button works.
- Republishing no longer re-enables disabled comments, and an old Excalidraw autosave no longer hides the new version.
- Formulas in Markdown render. `$` in code and prices is left alone.
- The dashboard no longer changes the format of Reveal.js reports.
- Quiz template: several accepted answers (`;` separated) are recognised.
- `start.sh` respects `REPORT_VIEWER_PORT` and does not start a second server.

### Changed
- `created` in the publish response is `true` for the first publish even if `filename` was given.
- Log file moved to `~/.report_viewer/rv.log`. All pages, templates and docs are in English.

## 1.5.3

- Fix: comments and quiz parameters were broken by HTML escaping inside `<script>`.
- Security: script injection through Markdown, Excalidraw JSON and filenames closed.
- Security: CSP, sandbox for scripted HTML reports, host and origin checks, token required beyond loopback (`REPORT_VIEWER_AUTH=off` disables it).
- Validation of `filename`, Excalidraw JSON and quiz results.

## [1.5.2] — 2026-12-19

- `SKILL.md` documents all features; `allowed-tools` added. License changed to MIT-0.

## [1.5.1] — 2026-12-19

- Fix: XSS through `quiz_mode`, `quiz_id` and `avg_rating`.
- Reveal.js declared as a supported format. Default host `127.0.0.1`.

## [1.5.0] — 2026-12-19

- Security: path traversal protection for static files and `source_path`, CORS limited to localhost, default host `127.0.0.1`, report titles escaped.

## [1.4.0] — 2026-12-19

### Changed
- SKILL.md description now fully covers all capabilities: quizzes, flashcards, Excalidraw viewer bundle (vendored, offline), local-only REST API on localhost:8765
- Added `allowed-tools` frontmatter declaring the runtime tool scope (Bash, Read, Write, Edit, Grep, Glob)
- Documented that the vendored Excalidraw bundle contains an optional user-triggered library-publish dialog that is **not** wired into the skill workflow and never invoked automatically
- Clarified `REPORT_VIEWER_HOST` default (`0.0.0.0`) is for container-internal HA Supervisor network reachability; set to `127.0.0.1` for loopback-only

## [1.3.0] — 2026-11-30

### Added
- `revealjs` format: slide presentations from Markdown (slides separated by `---`)
- Local libs: `static/lib/revealjs/` (reveal.js, highlight.js, notes.js)
- Format badges + filter options in dashboard

### Removed
- `markmap` format (replaced by Excalidraw for mindmaps)

## [1.0.0] — 2026-11-22

### Added
- Flask backend with REST API (`POST /api/publish`, `GET /api/comments`, `POST /api/comments/<id>/resolve`, `DELETE /api/reports/<filename>`)
- OpenClaw skill (`skill/SKILL.md`) with auto-start, pre-flight check, and REST workflow
- Mermaid, KaTeX, Excalidraw, and Chart.js support
- Comment loop: inline text marking + element selection (charts, images, KPI cards) on HTML dashboards
- Thread popover positioning near clicked element
- Report deletion with cascade comment cleanup
- `.gitignore` excludes runtime data (`reports/`, `.comments/`, `logs/`, `backups/`, `__pycache__/`)
- Apache-2.0 license

### Smoke Tests (all green)
- ✅ Pre-flight: backend already running → "already running"
- ✅ Publish md with Mermaid + KaTeX → URL returned
- ✅ Comment created → listed via API → overwrite in-place (same URL) → resolved
- ✅ Delete report → comments cascade-deleted