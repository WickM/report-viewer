#!/usr/bin/env python3
"""Report-Viewer — web viewer, parser and feedback backend.
Flask app with a REST API that any agent can use through HTTP.
Runs on localhost:8765 by default.
"""

import os
import re
import hmac
import secrets
import json
import time
import uuid
import logging
from pathlib import Path
from urllib.parse import urlsplit
from flask import Flask, request, jsonify, send_from_directory, abort, redirect, url_for, Response
from flask_cors import CORS
from markdown_it import MarkdownIt
import html as _html

from rv_store import KINDS, STATUSES, Store, TooManyWaiting, atomic_write, diff_lines, read_json

VERSION = "1.8.3"


def _script_safe(value):
    """Embed a value as a JS literal inside a <script> tag.

    Entities are not decoded there, so <, > and & become JS unicode escapes;
    </script> cannot break out.
    """
    return (json.dumps(value).replace("<", "\\u003c")
            .replace(">", "\\u003e").replace("&", "\\u0026"))

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).parent
# Data root: user-level, project-independent. Reports/comments live here, not
# inside the skill/code dir - portable across projects and agent copies.
DATA_DIR = Path(os.environ.get("REPORT_VIEWER_DATA_DIR") or Path.home() / ".report_viewer")
REPORTS_DIR = DATA_DIR / "reports"
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"

# Reports and comments are private to the user who runs the viewer.
os.umask(0o077)
REPORTS_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.chmod(0o700)

HOST = os.environ.get("REPORT_VIEWER_HOST", "127.0.0.1")
PORT = int(os.environ.get("REPORT_VIEWER_PORT", "8765"))
BASE_URL = os.environ.get("REPORT_VIEWER_BASE_URL", f"http://localhost:{PORT}")

# source_path may only read files below this directory.
SOURCE_ROOT = Path(os.environ.get("REPORT_VIEWER_ROOT", str(BASE_DIR))).resolve()

# ---------------------------------------------------------------------------
# Comment, metadata and revision storage (see rv_store.py)
# ---------------------------------------------------------------------------

store = Store(DATA_DIR / "comments", DATA_DIR / "revisions",
              int(os.environ.get("REPORT_VIEWER_REVISIONS", "20")))

# Quiz results live outside the code directory.
RESULTS_DIR = Path(os.environ.get(
    "REPORT_VIEWER_RESULTS_DIR",
    str(Path.home() / ".local" / "share" / "report-viewer" / "results"),
))
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

# Title, format, revision etc. per report; the published file itself is plain HTML.
META_PATH = REPORTS_DIR / "_meta.json"

def _load_meta() -> dict:
    with store.lock:
        return read_json(META_PATH, {})

def _save_meta(meta: dict) -> None:
    atomic_write(META_PATH, json.dumps(meta, ensure_ascii=False, indent=2))

def _update_meta(filename: str, **values) -> None:
    with store.lock:
        meta = _load_meta()
        meta.setdefault(filename, {}).update(values)
        _save_meta(meta)

def _detect_format(html: str) -> str:
    """Guess the format of a report that has no metadata."""
    if "excalidraw-app" in html:
        return "excalidraw"
    if "var QUESTIONS" in html or "quiz-card" in html:
        return "quiz"
    if 'class="fc-card"' in html or "fc-scene" in html:
        return "flashcard"
    if "reveal.js" in html.lower() and "reveal-viewport" in html:
        return "revealjs"
    # Markdown reports load KaTeX and wrap the body in report-content.
    if "katex" in html.lower() and "report-content" in html:
        return "md"
    return "html"

def _backfill_meta() -> dict:
    """Add metadata for reports that have none."""
    with store.lock:
        return _backfill_meta_locked()

def _backfill_meta_locked() -> dict:
    meta = _load_meta()
    changed = False
    for f in REPORTS_DIR.glob("*.html"):
        if meta.get(f.name, {}).get("trusted_template"):
            continue  # known since publish
        if f.name in meta and "title" in meta[f.name]:
            # Detection may have improved; keep the title
            try:
                new_fmt = _detect_format(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            if meta[f.name].get("format") != new_fmt:
                meta[f.name]["format"] = new_fmt
                changed = True
            continue
        try:
            html = f.read_text(encoding="utf-8")
        except Exception:
            continue
        m = re.search(r"<title>(.*?)</title>", html, re.DOTALL)
        title = m.group(1).strip() if m else f.stem
        meta.setdefault(f.name, {}).update(
            title=title, format=_detect_format(html),
            created=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(f.stat().st_mtime)))
        changed = True
    if changed:
        _save_meta(meta)
    return meta

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("report-viewer")


class _RedactToken(logging.Filter):
    def filter(self, record):
        record.msg, record.args = re.sub(r"(token=)[^&\s\"]+", r"\1***", record.getMessage()), ()
        return True


logging.getLogger("werkzeug").addFilter(_RedactToken())

# ---------------------------------------------------------------------------
# Markdown parser (markdown-it-py + Mermaid + KaTeX)
# ---------------------------------------------------------------------------

md = MarkdownIt("commonmark", {"html": False, "linkify": True, "typographer": True})
md.enable("table")
md.enable("strikethrough")


def _math_rule(state, silent):
    """Inline rule for $x$ and $$x$$. Never fires inside code.

    Like Pandoc, a single $ only opens before and closes after a non-space, and a
    closing $ is not followed by a digit, so "$5 and $10" stays text.
    """
    src, pos, end = state.src, state.pos, state.posMax
    if src[pos] != "$":
        return False
    mark = "$$" if src.startswith("$$", pos) else "$"
    start = pos + len(mark)
    close = src.find(mark, start, end)
    while close > 0 and src[close - 1] == "\\":
        close = src.find(mark, close + 1, end)
    if close <= start:
        return False
    tex = src[start:close]
    if mark == "$" and (tex[0].isspace() or tex[-1].isspace() or "\n" in tex
                        or src[close + 1:close + 2].isdigit()):
        return False
    if not silent:
        token = state.push("math", "", 0)
        token.content = tex.strip()
        token.markup = mark
    state.pos = close + len(mark)
    return True


def _math_html(self, tokens, idx, options, env):
    block = tokens[idx].markup == "$$"
    tex = _html.escape(tokens[idx].content)
    return f'<span class="katex-{"block" if block else "inline"}" data-tex="{tex}">{tex}</span>'


md.inline.ruler.before("escape", "math", _math_rule)
md.add_render_rule("math", _math_html)


def render_markdown(text: str) -> str:
    """Render markdown to HTML with Mermaid and KaTeX placeholders (see report.js)."""
    return re.sub(
        r'<pre><code class="language-mermaid">\s*(.*?)\s*</code></pre>',
        lambda m: f'<div class="mermaid">\n{m.group(1)}\n</div>',
        md.render(text), flags=re.DOTALL)


_NONCE_MARK = "__CSP_NONCE__"

app = Flask(__name__, static_folder=str(STATIC_DIR), template_folder=str(TEMPLATES_DIR))
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024

_LOCAL_ORIGINS = [f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"]
# "null" = sandboxed reports; only for saving quiz results.
CORS(app, resources={
    r"/api/quiz/result": {"origins": _LOCAL_ORIGINS + ["null"], "methods": ["POST"]},
    r"/api/(?!quiz/result$).*": {"origins": _LOCAL_ORIGINS},
})

FRAME_ANCESTORS = re.sub(r"[;,\s]+", " ", os.environ.get("REPORT_VIEWER_FRAME_ANCESTORS", "")).strip()
TOKEN = os.environ.get("REPORT_VIEWER_TOKEN", "")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _file_token() -> str:
    """Read the token from the data directory; create it on first use (0600)."""
    path = DATA_DIR / "token"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(24))
    return path.read_text().strip()


# Required beyond loopback unless REPORT_VIEWER_AUTH=off.
AUTH_OFF = os.environ.get("REPORT_VIEWER_AUTH", "").strip().lower() == "off"
if AUTH_OFF:
    TOKEN = ""
elif HOST not in LOOPBACK and not TOKEN:
    TOKEN = _file_token()
ALLOWED_HOSTS = LOOPBACK | {urlsplit(BASE_URL).hostname} | {
    h.strip().lower() for h in os.environ.get("REPORT_VIEWER_ALLOWED_HOSTS", "").split(",") if h.strip()
}


_FILENAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,120}\.html")     # new reports
_OLD_FILENAME = re.compile(r"[^./\\\x00-\x1f][^/\\\x00-\x1f]{0,200}\.html")  # before 0.1.5 any name was allowed


@app.url_value_preprocessor
def _check_filename(endpoint, values):
    """Only reports are addressable, never metadata or other files next to them."""
    if values and "filename" in values and endpoint not in ("static", "serve_lib", "view_quiz"):
        if not _OLD_FILENAME.fullmatch(values["filename"]):
            abort(404)


def _is_local() -> bool:
    """A direct call from this machine. Behind a reverse proxy every request comes
    from loopback, so forwarded requests never count as local."""
    return request.remote_addr in ("127.0.0.1", "::1") and not any(
        h in request.headers for h in ("X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "Forwarded", "Via"))


@app.before_request
def _guard():
    # Host check against DNS rebinding
    if urlsplit("//" + request.host).hostname not in ALLOWED_HOSTS:
        return jsonify({"error": "host not allowed (REPORT_VIEWER_ALLOWED_HOSTS)"}), 403
    # Writes: same origin (browser) or no Origin at all (curl, agents)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).netloc != request.host:
            if not (origin == "null" and request.path == "/api/quiz/result"):
                return jsonify({"error": "cross-origin request rejected"}), 403
    # No token needed: local calls, health, static files, and quiz results from
    # the sandbox (it cannot send cookies and only writes validated values).
    sandbox_quiz = (request.method == "POST" and request.path == "/api/quiz/result"
                    and request.headers.get("Origin") == "null")
    if not TOKEN or request.method == "OPTIONS" or request.path == "/api/health" \
            or request.path.startswith("/static/") or sandbox_quiz \
            or _is_local():
        return None
    auth = request.headers.get("Authorization", "")
    supplied = auth[7:] if auth.startswith("Bearer ") else request.cookies.get("rv_token", "")
    if hmac.compare_digest(supplied.encode(), TOKEN.encode()):
        return None
    query = request.args.get("token", "")
    if request.method == "GET" and hmac.compare_digest(query.encode(), TOKEN.encode()):
        resp = redirect(request.path)
        resp.set_cookie("rv_token", TOKEN, httponly=True, samesite="Strict")
        return resp
    return jsonify({"error": "token required"}), 401


@app.errorhandler(TooManyWaiting)
def _too_many(_):
    return jsonify({"error": "too many waiting requests"}), 503


@app.after_request
def _headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    # Against clickjacking; other sites can be allowed for dashboards
    csp = resp.headers.get("Content-Security-Policy")
    resp.headers["Content-Security-Policy"] = (csp + "; " if csp else "") + f"frame-ancestors 'self' {FRAME_ANCESTORS}".strip()
    if not FRAME_ANCESTORS:
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    return resp

# ---------------------------------------------------------------------------
# Comment widget HTML (injected into /view/ pages)
# ---------------------------------------------------------------------------

COMMENT_WIDGET_HTML = '<script src="/static/js/comments.js" defer></script>\n'
STYLE_LINK = '<link rel="stylesheet" href="/static/css/style.css">\n'

# ---------------------------------------------------------------------------
# Quiz results (persistent — stored outside the dev folder)
# ---------------------------------------------------------------------------

def _result_path(filename: str) -> Path:
    safe = re.sub(r'[^a-zA-Z0-9._-]+', '_', os.path.basename(filename))[:120] or "unknown"
    if not safe.endswith(".json"):
        safe = safe + ".json"
    return RESULTS_DIR / safe

def _load_results(filename: str) -> list:
    fp = _result_path(filename)
    if not fp.exists():
        return []
    try:
        return json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return []

def _quiz_key(filename: str, quiz_id: str = "") -> str:
    """Storage key: the full quiz_id as sent by the client, else the filename."""
    qid = (quiz_id or "").strip()
    if qid:
        safe = re.sub(r'[^a-zA-Z0-9._-]+', '_', qid)[:120] or "unknown"
        return f"{safe}.json"
    return os.path.basename(filename)

def _save_result(filename: str, entry: dict, quiz_id: str = "") -> dict:
    key = _quiz_key(filename, quiz_id)
    entry.setdefault("ts", time.strftime("%Y-%m-%dT%H:%M:%S"))
    entry.setdefault("id", uuid.uuid4().hex[:8])
    if quiz_id:
        entry.setdefault("quiz_id", quiz_id)
    with store.lock:
        if not _result_path(key).exists() and len(list(RESULTS_DIR.glob("*.json"))) >= 1000:
            abort(507)
        entries = _load_results(key)[-499:]
        entries.append(entry)
        atomic_write(_result_path(key), json.dumps(entries, ensure_ascii=False, indent=2))
    return entry


def _number(value):
    """A finite, non-negative number or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if 0 <= value < 1e9 else None


# ---------------------------------------------------------------------------
# Routes — Comments API
# ---------------------------------------------------------------------------

def _body() -> dict:
    data = request.get_json()
    if not isinstance(data, dict):
        abort(Response('{"error":"JSON object required"}', 400, mimetype="application/json"))
    return data


def _role(data: dict, default: str) -> str:
    """Browsers always send an Origin on writes and can never act as the agent."""
    if request.headers.get("Origin"):
        return "user"
    return data.get("role") if data.get("role") in ("user", "agent") else default


def _report_name(value) -> str:
    """The name if it is a valid report filename, else an empty string."""
    return value.strip() if isinstance(value, str) and _OLD_FILENAME.fullmatch(value.strip()) else ""


def _exists(filename: str) -> bool:
    return bool(filename) and (REPORTS_DIR / filename).is_file()


def _wait_arg(limit: int) -> int:
    return max(0, min(request.args.get("wait", 0, type=int), limit))


@app.route("/api/comments", methods=["GET"])
def api_comments_list():
    """List comments for a report (or all). Optional ?status=open,needs_input"""
    filename = request.args.get("filename")
    if filename:
        items = store.comments(_report_name(filename))
    else:
        items = sorted(store.all_comments(), key=lambda c: c.get("created", ""), reverse=True)[:200]
    status = request.args.get("status")
    if status:
        items = [c for c in items if c["status"] in status.split(",")]
    return jsonify(items)


@app.route("/api/comments", methods=["POST"])
def api_comments_add():
    """Add one comment to a report."""
    data = _body()
    filename = _report_name(data.get("filename"))
    if not filename or not isinstance(data.get("text"), str) or not data["text"].strip():
        return jsonify({"error": "filename and text required"}), 400
    if not _exists(filename):
        return jsonify({"error": "report not found"}), 404
    role, status = _role(data, "user"), data.get("status")
    if status is not None and (role != "agent" or status not in STATUSES):
        return jsonify({"error": f"status is for agents, one of {', '.join(STATUSES)}"}), 400
    return jsonify(store.add(filename, [data], data.get("author"), role, status)[0]), 201


@app.route("/api/comments/<int:cid>", methods=["PATCH"])
def api_comments_update(cid):
    """Change status, text or kind of a comment."""
    data = _body()
    status, text, kind = data.get("status"), data.get("text"), data.get("kind")
    if status is not None and status not in STATUSES:
        return jsonify({"error": f"status must be one of {', '.join(STATUSES)}"}), 400
    if kind is not None and kind not in KINDS:
        return jsonify({"error": f"kind must be one of {', '.join(KINDS)}"}), 400
    if text is not None and (not isinstance(text, str) or not text.strip()):
        return jsonify({"error": "text must be a non-empty string"}), 400
    entry = store.update(cid, _role(data, "agent"), status, text, kind)
    return jsonify(entry) if entry else (jsonify({"error": "not found"}), 404)


@app.route("/api/comments/<int:cid>/replies", methods=["POST"])
def api_comments_reply(cid):
    """Answer in the thread. A user reply reopens it; an agent may set a status."""
    data = _body()
    if not isinstance(data.get("text"), str) or not data["text"].strip():
        return jsonify({"error": "text required"}), 400
    if data.get("status") is not None and data["status"] not in STATUSES:
        return jsonify({"error": f"status must be one of {', '.join(STATUSES)}"}), 400
    entry = store.reply(cid, data.get("author"), data["text"], _role(data, "agent"),
                        data.get("status"))
    return (jsonify(entry), 201) if entry else (jsonify({"error": "not found"}), 404)


@app.route("/api/comments/<int:cid>", methods=["DELETE"])
def api_comments_delete(cid):
    """Delete a comment by id."""
    return jsonify({"deleted": store.delete(cid)})


@app.route("/api/comments/<int:cid>/resolve", methods=["POST"])
def api_comments_resolve(cid):
    """Mark a comment as done (same as PATCH status=done)."""
    return jsonify({"resolved": store.update(cid, _role({}, "agent"), "done") is not None})


# ---------------------------------------------------------------------------
# Routes — Feedback loop (agent side) and live state (browser side)
# ---------------------------------------------------------------------------

@app.route("/api/feedback", methods=["POST"])
def api_feedback_submit():
    """Submit several comments at once; a waiting agent receives them together."""
    data = _body()
    filename, items = _report_name(data.get("filename")), data.get("comments")
    if not filename or not isinstance(items, list) or not 0 < len(items) <= 200:
        return jsonify({"error": "filename and 1-200 comments required"}), 400
    if not all(isinstance(c, dict) and isinstance(c.get("text"), str) and c["text"].strip()
               for c in items):
        return jsonify({"error": "every comment needs text"}), 400
    if not _exists(filename):
        return jsonify({"error": "report not found"}), 404
    return jsonify({"comments": store.add(filename, items, data.get("author"), "user")}), 201


@app.route("/api/feedback", methods=["GET"])
def api_feedback_wait():
    """Open user feedback after ?after=<cursor>; ?wait=<1-55> holds the request."""
    filename = _report_name(request.args.get("filename"))
    if not _exists(filename):
        return jsonify({"error": "report not found"}), 404
    return jsonify(store.wait_feedback(
        filename, request.args.get("after", 0, type=int), _wait_arg(55),
        lambda: _load_meta().get(filename, {})))


@app.route("/api/reports/<filename>/state", methods=["GET"])
def api_report_state(filename):
    """Everything the comment sidebar shows; ?since=<token>&wait=<s> long-polls."""
    safe = os.path.basename(filename)
    token = store.wait_change(safe, request.args.get("since", ""), _wait_arg(25))
    info = _load_meta().get(safe, {})
    return jsonify({
        "token": token, "comments": store.comments(safe),
        "revision": info.get("revision", 1), "approved": info.get("approved"),
        "edited": info.get("edited"),
        "agent_waiting": store.agent_waiting(safe),
        "exists": (REPORTS_DIR / safe).is_file(),
    })


@app.route("/api/reports/<filename>/approve", methods=["POST"])
def api_report_approve(filename):
    """Approve the current revision. The next publish clears the approval."""
    safe = os.path.basename(filename)
    data = _body()
    with store.lock:
        if not (REPORTS_DIR / safe).is_file():
            return jsonify({"error": "not found"}), 404
        current = _load_meta().get(safe, {}).get("revision", 1)
        if data.get("revision", current) != current:
            return jsonify({"error": "a newer revision exists", "revision": current}), 409
        approved = {"revision": current, "seq": store.next_seq(),
                    "author": str(data.get("author") or "Anonymous")[:60],
                    "created": time.strftime("%Y-%m-%dT%H:%M:%S")}
        _update_meta(safe, approved=approved)
        store.notify(safe)
    return jsonify(approved)


@app.route("/api/reports/<filename>/revisions", methods=["GET"])
def api_report_revisions(filename):
    safe = os.path.basename(filename)
    return jsonify({"filename": safe, "current": _load_meta().get(safe, {}).get("revision", 1),
                    "revisions": store.revisions(safe)})


@app.route("/api/reports/<filename>", methods=["GET"])
def api_report_meta(filename):
    """Return report metadata + comment count."""
    safe = os.path.basename(filename)
    fp = REPORTS_DIR / safe
    if not fp.exists():
        return jsonify({"error": "not found"}), 404
    st = fp.stat()
    comments = store.comments(safe)
    meta = _load_meta()
    m = meta.get(safe, {})
    return jsonify({
        "filename": safe,
        "size": st.st_size,
        "modified": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(st.st_mtime)),
        "comments": len(comments),
        "open_comments": sum(c["status"] != "done" for c in comments),
        "revision": m.get("revision", 1),
        "comments_enabled": m.get("comments_enabled", True),
    })


@app.route("/quiz/<filename>")
def view_quiz(filename):
    """Serve quiz-template.html with injected quiz config (mode, quiz_id)."""
    safe = os.path.basename(filename)
    if not safe.endswith(".html"):
        safe += ".html"
    tmpl = BASE_DIR / "references" / safe
    if not tmpl.exists():
        abort(404)
    html = tmpl.read_text(encoding="utf-8")
    inject = (
        '<script>window.__REPORT_FILENAME__=' + _script_safe(safe) + ';</script>\n'
    )
    qmode = request.args.get("quiz_mode")
    qid = request.args.get("quiz_id")
    if qmode:
        inject += '<script>window.__QUIZ_MODE__=' + _script_safe(qmode) + ';</script>\n'
    if qid:
        inject += '<script>window.__QUIZ_ID__=' + _script_safe(qid) + ';</script>\n'
    if "</body>" in html:
        html = html.replace("</body>", inject + "</body>", 1)
    else:
        html += inject
    return Response(html, mimetype="text/html")


@app.route("/api/reports/<filename>/comments", methods=["PUT"])
def api_report_comments_toggle(filename):
    """Toggle comment widget for a report (on/off)."""
    safe = os.path.basename(filename)
    fp = REPORTS_DIR / safe
    if not fp.exists():
        return jsonify({"error": "not found"}), 404
    data = request.get_json() or {}
    enabled = bool(data.get("enabled", True))
    _update_meta(safe, comments_enabled=enabled)
    return jsonify({"filename": safe, "comments_enabled": enabled})


@app.route("/api/reports/<filename>", methods=["DELETE"])
def api_report_delete(filename):
    """Delete a report (html file + its comments)."""
    safe = os.path.basename(filename)
    fp = REPORTS_DIR / safe
    if not fp.exists():
        return jsonify({"error": "not found"}), 404
    with store.lock:
        fp.unlink()
        _excalidraw_save_path(safe).unlink(missing_ok=True)
        meta = _load_meta()
        meta.pop(safe, None)
        _save_meta(meta)
        store.drop(safe)
    log.info(f"Deleted report: {safe}")
    return jsonify({"deleted": safe})


def _excalidraw_save_path(filename: str) -> Path:
    """Sidecar for Excalidraw autosave, keyed by report filename."""
    safe = os.path.basename(filename)
    return REPORTS_DIR / (safe + ".excalidraw.json")


@app.route("/api/reports/<filename>/excalidraw", methods=["GET"])
def api_excalidraw_load(filename):
    """Load the autosaved Excalidraw scene for a report (if any)."""
    fp = _excalidraw_save_path(filename)
    if not fp.exists():
        return jsonify({"saved": False})
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        return jsonify({"saved": True, "data": data})
    except Exception:
        return jsonify({"saved": False})


@app.route("/api/reports/<filename>/excalidraw", methods=["POST"])
def api_excalidraw_save(filename):
    """Autosave the current Excalidraw scene (debounced from the client).
    Accepts whatever the bundle's onChange passes (object or array)."""
    data = request.get_json()
    if data is None:
        return jsonify({"error": "invalid payload"}), 400
    safe = os.path.basename(filename)
    if not _exists(safe):
        return jsonify({"error": "not found"}), 404
    rev = request.args.get("rev", type=int)
    with store.lock:
        # A tab showing an old version must not cover the new one.
        if rev is not None and rev != _load_meta().get(safe, {}).get("revision", 1):
            return jsonify({"error": "a newer revision exists"}), 409
        atomic_write(_excalidraw_save_path(safe), json.dumps(data, ensure_ascii=False))
    return jsonify({"saved": True, "ts": time.strftime("%Y-%m-%dT%H:%M:%S")})


# ---------------------------------------------------------------------------
# Routes — HTML pages
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    """Dashboard — list all reports."""
    meta = _backfill_meta()
    reports = []
    for f in sorted(REPORTS_DIR.glob("*.html"), key=lambda p: p.stat().st_mtime, reverse=True):
        stat = f.stat()
        m = meta.get(f.name, {})
        reports.append({
            "filename": f.name,
            "title": m.get("title", f.stem),
            "format": m.get("format", _detect_format(f.read_text(encoding="utf-8"))),
            "comments_enabled": m.get("comments_enabled", True),
            "open": sum(c["status"] != "done" for c in store.comments(f.name)),
            "editable": _editable_source(f.name) is not None,
            "size": stat.st_size,
            "modified": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(stat.st_mtime)),
        })
    return _render_index(reports)


def _fmt_badge(fmt: str) -> str:
    labels = {"md": "MD", "html": "HTML", "excalidraw": "EXCALIDRAW", "quiz": "QUIZ",
              "flashcard": "FLASHCARD", "revealjs": "REVEAL"}
    label = labels.get(fmt, fmt.upper())
    return f'<span class="card-fmt-badge fmt-{fmt}">{label}</span>'

def _render_index(reports):
    """Render index page inline."""
    def esc(value):
        return _html.escape(_html.unescape(str(value)))

    reports = [{**r, "title": esc(r["title"]), "filename": esc(r["filename"]),
                "format": esc(r["format"])} for r in reports]
    def badges(r):
        muted = "" if r["comments_enabled"] else '<span class="card-comments-badge">🔇</span>'
        count = (f'<a class="card-open-badge" href="/view/{r["filename"]}#comments">💬 {r["open"]} open</a>'
                 if r["open"] else "")
        return muted + count

    cards = "".join(
        f'<div class="card" data-filename="{r["filename"]}" data-format="{r["format"]}" data-mtime="{r["modified"]}" data-title="{r["title"]}" data-comments="{"off" if not r.get("comments_enabled", True) else "on"}" data-editable="{int(r["editable"])}" tabindex="0">'
        f'<button class="card-actions" data-filename="{r["filename"]}" aria-label="Actions">⋮</button>'
        f'<div class="card-head">{_fmt_badge(r["format"])}{badges(r)}</div>'
        f'<span class="card-title-read" title="{r["filename"]}">{r["title"]}</span>'
        f'<span class="card-title-slug">{r["filename"]}</span>'
        f'<span class="card-meta"><span class="card-when" data-mtime="{r["modified"]}">{r["modified"][:16].replace("T", " ")}</span> · {r["size"] // 1024} KB</span>'
        f'<span class="card-hint">Long press or right-click for actions</span>'
        f'</div>'
        for r in reports
    ) or '<p class="empty">' + "No reports yet." + '</p>'
    html = f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Report-Viewer</title>
<link rel="stylesheet" href="/static/css/style.css">
<script src="/static/js/dashboard.js?v=5" defer></script>
</head>
<body>
<header>
  <h1>📄 Report-Viewer</h1>
  <nav>
    <a href="/" class="active">Reports</a>
    <a href="/quiz-results">📊 Quiz results</a>
  </nav>
</header>
<main>
  <section class="toolbar">
    <input id="tb-search" type="search" placeholder="Search (title / filename) …" aria-label="Search">
    <select id="tb-filter" aria-label="Type">
      <option value="alle">All</option>
      <option value="md">Report (MD)</option>
      <option value="html">HTML</option>
      <option value="excalidraw">Excalidraw</option>
      <option value="quiz">Quiz</option>
      <option value="flashcard">Flashcard</option>
      <option value="revealjs">Reveal.js</option>
    </select>
    <select id="tb-sort" aria-label="Sort">
      <option value="neueste">Newest first</option>
      <option value="name">Name (A–Z)</option>
    </select>
    <span class="toolbar-note">Tip: ⋮ button, long press or right-click for actions.</span>
  </section>
  <section class="reports-grid">
    {cards}
  </section>
</main>
<footer>
  <small>Report-Viewer {VERSION}</small>
</footer>
</body>
</html>"""
    return html


# Anything that could run code or load other pages goes into the sandbox. The CSP is
# the second barrier for what this pattern misses.
_ACTIVE_CONTENT = re.compile(
    r"<(script|iframe|frame|object|embed|base|form)\b|srcdoc|http-equiv|[\s/\"']on\w+\s*=|javascript\s*:"
    r"|(href|src|action)\s*=\s*[\"']?[^\"'>]{0,200}&(#|colon|tab|newline)",
    re.IGNORECASE)


def _report_vars(safe_name: str, nonce: str = "", revision=None) -> str:
    """Inline scripts with the filename and quiz parameters."""
    values = [("__REPORT_FILENAME__", safe_name),
              ("__REPORT_REVISION__", revision),
              ("__QUIZ_MODE__", request.args.get("quiz_mode")),
              ("__QUIZ_ID__", request.args.get("quiz_id"))]
    attr = f' nonce="{nonce}"' if nonce else ""
    return "".join(f"<script{attr}>window.{k}={_script_safe(v)};</script>\n"
                   for k, v in values if v)


def _before_body_end(html: str, inject: str) -> str:
    head, sep, tail = html.rpartition("</body>")
    return head + inject + sep + tail if sep else html + inject


# The Excalidraw bundle loads further chunks from exactly this path.
_EXCALIDRAW_CDN = "https://unpkg.com/@excalidraw/excalidraw@0.17.6/dist/"


def _strict(resp: Response, nonce: str, extra: str = "") -> Response:
    resp.headers["Content-Security-Policy"] = (
        f"script-src 'self' 'nonce-{nonce}'{extra}; object-src 'none'; base-uri 'none'; "
        "form-action 'self'")
    return resp


# A link to another viewer page must not open inside the sandbox: API calls fail
# there. The frame asks its parent, which only follows links to this viewer.
_FRAME_LINKS = """<script>
document.addEventListener("click", function (e) {
  var a = e.target.closest && e.target.closest("a[href]");
  if (!a || parent === window || e.defaultPrevented || a.host !== location.host) return;
  if (a.pathname === location.pathname && a.hash) return;
  e.preventDefault();
  parent.postMessage({ rvOpen: a.href }, "*");
});
</script>
"""
_PARENT_LINKS = """addEventListener("message", function (e) {
  if (e.source !== document.querySelector("iframe.report-frame").contentWindow) return;
  if (!e.data || typeof e.data.rvOpen !== "string") return;
  var url = new URL(e.data.rvOpen, location.href);
  if (url.origin === location.origin) location.href = url.href;
});"""


@app.route("/view/<filename>")
def view_report(filename):
    """Serve a report with comment widget.

    Reports built by the server (md/excalidraw/revealjs) and reports without
    scripts are served directly with a CSP nonce. Anything with its own scripts
    runs in a sandboxed iframe without access to the API or the comments.
    """
    safe_name = os.path.basename(filename)
    filepath = REPORTS_DIR / safe_name
    if not filepath.exists():
        abort(404)
    html = filepath.read_text(encoding="utf-8")
    info = _load_meta().get(safe_name, {})
    widget = COMMENT_WIDGET_HTML if info.get("comments_enabled", True) else ""
    nonce = secrets.token_urlsafe(16)
    trusted = info.get("trusted_template", False)
    script_vars = _report_vars(safe_name, nonce, info.get("revision", 1))
    if trusted and info.get("format") == "md" and "/static/js/report.js" not in html:
        # Published before 1.8: add formula rendering
        widget += '<script src="/static/js/report.js" defer></script>\n'

    if trusted:
        # Only scripts from the server templates carry the placeholder.
        html = html.replace(f'<script nonce="{_NONCE_MARK}">', f'<script nonce="{nonce}">')
        if _editable_source(safe_name) is not None:
            link = f'<a class="rv-edit" href="/edit/{_html.escape(safe_name)}">✎ Edit</a>'
            html = html.replace("</h1>\n</header>", f"</h1>\n  {link}\n</header>", 1)
    if trusted or not _ACTIVE_CONTENT.search(html):
        page = _before_body_end(html, (STYLE_LINK if widget else "") + widget + script_vars)
        cdn = f" {_EXCALIDRAW_CDN}" if trusted and info.get("format") == "excalidraw" else ""
        return _strict(Response(page, mimetype="text/html"), nonce, cdn)

    query = request.query_string.decode()
    src = url_for("raw_report", filename=safe_name) + ("?" + query if query else "")
    title = info.get("title") or safe_name
    page = f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_html.escape(_html.unescape(title))}</title>
<style>html,body{{margin:0;padding:0;height:100%}} iframe.report-frame{{border:0;width:100%;height:100%;display:block}}</style>
</head>
<body>
<iframe class="report-frame" sandbox="allow-scripts allow-modals" src="{_html.escape(src)}"></iframe>
<script nonce="{nonce}">window.__FRAME_MODE__=true;
{_PARENT_LINKS}</script>
{widget}{script_vars}</body>
</html>"""
    return _strict(Response(page, mimetype="text/html"), nonce)


@app.route("/raw/<filename>")
def raw_report(filename):
    """Report HTML in a sandbox (opaque origin), even when opened directly."""
    safe_name = os.path.basename(filename)
    filepath = REPORTS_DIR / safe_name
    if not filepath.exists():
        abort(404)
    html = filepath.read_text(encoding="utf-8")
    rev = request.args.get("rev", type=int)
    if rev is not None:
        html = store.revision_html(safe_name, rev)
        if html is None:
            abort(404)
    html = _before_body_end(html, _report_vars(safe_name) + _FRAME_LINKS)
    resp = Response(html, mimetype="text/html")
    resp.headers["Content-Security-Policy"] = "sandbox allow-scripts allow-modals"
    return resp


@app.route("/diff/<filename>")
def view_diff(filename):
    """Source changes between two revisions (default: the last two)."""
    safe = os.path.basename(filename)
    info = _load_meta().get(safe, {})
    revisions = store.revisions(safe)
    if not revisions:
        abort(404)
    new = request.args.get("to", revisions[-1], type=int)
    old = request.args.get("from", max((r for r in revisions if r < new), default=new), type=int)
    if new not in revisions or old not in revisions:
        abort(404)
    texts = [store.revision_source(safe, r) for r in (old, new)]
    if info.get("format") == "excalidraw":
        try:
            texts = [json.dumps(json.loads(t), indent=1, ensure_ascii=False) for t in texts]
        except ValueError:
            pass  # versions from before 1.8 exist as HTML only
    esc = _html.escape
    tags = {"-": "del", "+": "ins"}
    body = "".join(
        '<div class="d-gap">⋯</div>' if kind == "…" else
        f'<div class="d-row {tags.get(kind, "ctx")}"><span>{kind}</span><code>' + "".join(
            f"<{tags[kind]}>{esc(t)}</{tags[kind]}>" if changed and kind in tags else esc(t)
            for changed, t in parts) + "</code></div>"
        for kind, parts in diff_lines(*texts)
    ) or f'<p class="empty">No differences.</p>'

    def options(selected):
        return "".join(f'<option value="{r}"{" selected" if r == selected else ""}>v{r}</option>'
                       for r in revisions)
    title = esc(_html.unescape(info.get("title") or safe))
    name = esc(safe)
    page = f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Diff</title><link rel="stylesheet" href="/static/css/style.css"></head>
<body class="report-body">
<header><a href="/view/{name}">← Report</a><h1>{title}</h1></header>
<main>
<form class="d-form" method="get">
<label>From <select name="from">{options(old)}</select></label>
<label>to <select name="to">{options(new)}</select></label>
<button>Compare</button>
<a href="/raw/{name}?rev={old}">Open old version (v{old})</a>
</form>
<div class="d-body">{body}</div>
</main></body></html>"""
    return _strict(Response(page, mimetype="text/html"), secrets.token_urlsafe(16))


# ---------------------------------------------------------------------------
# Routes — REST API: publishing
# ---------------------------------------------------------------------------

FORMATS = ("md", "html", "excalidraw", "revealjs", "flashcard")
EDITABLE = ("md", "revealjs")


def _build_html(title: str, fmt: str, raw: str) -> str:
    """Turn a source into the published page; title is already escaped."""
    if fmt == "md":
        body_html = render_markdown(raw)
        html = f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="/static/css/style.css">
<link rel="stylesheet" href="/static/lib/katex/katex.min.css">
<script src="/static/lib/katex/katex.min.js"></script>
<script src="/static/lib/mermaid/mermaid.min.js"></script>
<script src="/static/js/report.js" defer></script>
</head>
<body class="report-body">
<header>
  <a href="/">← Reports</a>
  <h1>{title}</h1>
</header>
<main class="report-content">
{body_html}
</main>
<footer>
  <small>Report-Viewer · {time.strftime("%Y-%m-%d %H:%M")}</small>
</footer>
</body>
</html>"""
    elif fmt == "html":
        html = raw
    elif fmt == "flashcard":
        # A filled template: plain HTML, the format only sets the badge
        html = raw
    elif fmt == "excalidraw":
        html = _wrap_excalidraw(title, raw)
    elif fmt == "revealjs":
        html = _wrap_revealjs(title, raw)
    else:
        raise ValueError(f"Unknown format: {fmt}. Supported: {', '.join(FORMATS)}")
    return html


def _store_version(filename: str, title: str, fmt: str, raw: str, html: str, edited_by=None):
    """Write a report and its new revision. Caller holds store.lock."""
    filepath = REPORTS_DIR / filename
    info = _load_meta().get(filename, {})
    created = not filepath.exists()
    revision = 1 if created else info.get("revision", 1)
    replaced_autosave = False
    if not created:
        if revision not in store.revisions(filename):  # published before 1.8
            store.save_revision(filename, revision, filepath.read_text(encoding="utf-8"))
        if store.revision_source(filename, revision) != raw:
            revision += 1
        autosave = _excalidraw_save_path(filename)
        if autosave.exists():
            # Otherwise the old autosave would cover the new version
            store.keep_autosave(filename, revision, autosave)
            replaced_autosave = True
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    atomic_write(filepath, html)
    store.save_revision(filename, revision, html, raw)
    _update_meta(filename, title=title, format=fmt, revision=revision, approved=None,
                 trusted_template=fmt in ("md", "excalidraw", "revealjs"),
                 edited={"revision": revision, "author": edited_by, "created": now} if edited_by else None,
                 created=info.get("created") or now)
    store.notify(filename)
    return created, revision, replaced_autosave


def _editable_source(filename: str):
    """Markdown source of the current version, or None if it cannot be edited."""
    info = _load_meta().get(filename, {})
    if info.get("format") not in EDITABLE or not (REPORTS_DIR / filename).is_file():
        return None
    return store.source(filename, info.get("revision", 1))


@app.route("/api/reports/<filename>/source", methods=["GET"])
def api_report_source(filename):
    """Source of the current version, including edits made in the browser."""
    safe = os.path.basename(filename)
    with store.lock:
        info = _load_meta().get(safe, {})
        source = store.source(safe, info.get("revision", 1))
    if source is None or not (REPORTS_DIR / safe).is_file():
        return jsonify({"error": "no source stored for this report"}), 404
    return jsonify({"filename": safe, "format": info.get("format"), "source": source,
                    "revision": info.get("revision", 1), "edited": info.get("edited")})


@app.route("/api/reports/<filename>/source", methods=["PUT"])
def api_report_edit(filename):
    """Save an edit from the browser as a new revision."""
    safe = os.path.basename(filename)
    data = _body()
    source = data.get("source")
    if not isinstance(source, str) or not source.strip():
        return jsonify({"error": "source must be non-empty text"}), 400
    with store.lock:
        current = _editable_source(safe)
        if current is None:
            return jsonify({"error": "this report cannot be edited"}), 404
        info = _load_meta()[safe]
        if data.get("base_revision") != info["revision"]:
            return jsonify({"error": "a newer version exists", "revision": info["revision"]}), 409
        revision = info["revision"]
        if source != current:
            _, revision, _ = _store_version(
                safe, info["title"], info["format"], source,
                _build_html(info["title"], info["format"], source),
                edited_by=str(data.get("author") or "Anonymous")[:60])
    return jsonify({"filename": safe, "revision": revision})


@app.route("/api/preview", methods=["POST"])
def api_preview():
    """Render Markdown without storing it."""
    source = _body().get("source")
    if not isinstance(source, str) or len(source) > 2_000_000:
        return jsonify({"error": "source required (up to 2 MB)"}), 400
    return jsonify({"html": render_markdown(source)})


@app.route("/edit/<filename>")
def edit_report(filename):
    """Markdown editor with live preview."""
    safe = os.path.basename(filename)
    with store.lock:
        source = _editable_source(safe)
        info = _load_meta().get(safe, {})
    if source is None:
        abort(404)
    nonce = secrets.token_urlsafe(16)
    title = _html.escape(_html.unescape(info["title"]))
    # The browser drops one newline right after <textarea>
    page = f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Edit: {title}</title>
<link rel="stylesheet" href="/static/css/style.css">
<link rel="stylesheet" href="/static/css/editor.css">
<link rel="stylesheet" href="/static/lib/katex/katex.min.css">
<script src="/static/lib/katex/katex.min.js"></script>
<script src="/static/lib/mermaid/mermaid.min.js"></script>
<script src="/static/js/report.js" defer></script>
<script src="/static/js/editor.js" defer></script>
</head>
<body class="editor">
<header>
  <a id="back" href="/view/{_html.escape(safe)}">← Report</a>
  <h1>{title}</h1>
  <span id="status" role="status"></span>
  <button id="save" type="button" title="Ctrl/⌘ + S" disabled>Save</button>
</header>
<div id="notice" role="alert" hidden></div>
<div class="tools" role="toolbar" aria-label="Formatting">
  <button type="button" data-tool="heading" title="Heading">H</button>
  <button type="button" data-tool="bold" title="Bold (Ctrl/⌘ + B)"><b>B</b></button>
  <button type="button" data-tool="italic" title="Italic (Ctrl/⌘ + I)"><i>I</i></button>
  <button type="button" data-tool="list" title="List">List</button>
  <button type="button" data-tool="link" title="Link">Link</button>
  <button type="button" data-tool="code" title="Code">Code</button>
  <button type="button" id="tab" aria-pressed="false">Preview</button>
</div>
<main>
  <textarea id="source" aria-label="Markdown source" spellcheck="true">
{_html.escape(source)}</textarea>
  <section id="preview" class="report-content" aria-label="Preview"></section>
</main>
{_report_vars(safe, nonce, info["revision"])}</body>
</html>"""
    return _strict(Response(page, mimetype="text/html"), nonce)


@app.route("/api/publish", methods=["POST"])
def api_publish():
    """Publish a report."""
    data = _body()
    title = _html.escape(str(data.get("title") or "Untitled"))
    fmt = data.get("format", "md")
    content = data.get("content")
    source_path = data.get("source_path")
    existing_filename = data.get("filename")

    if existing_filename:
        filename = os.path.basename(str(existing_filename))
        if not _FILENAME.fullmatch(filename) and not _exists(_report_name(filename)):
            return jsonify({"error": "invalid filename (allowed: A-Z a-z 0-9 . _ - and .html)"}), 400
    else:
        slug = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:40] or "report"
        filename = f"{slug}-{uuid.uuid4().hex[:8]}.html"

    filepath = REPORTS_DIR / filename

    if source_path:
        if not _is_local() or request.headers.get("Origin"):
            return jsonify({"error": "source_path only works for local callers; send content instead"}), 403
        # Path traversal protection
        try:
            resolved = Path(source_path).resolve()
            if not str(resolved).startswith(str(SOURCE_ROOT) + "/") and resolved != SOURCE_ROOT:
                return jsonify({"error": f"source_path outside allowed root: {SOURCE_ROOT}"}), 400
            with open(resolved, "r", encoding="utf-8") as f:
                raw = f.read()
        except Exception as e:
            return jsonify({"error": f"Cannot read source_path: {e}"}), 400
    elif isinstance(content, str):
        raw = content
    else:
        return jsonify({"error": "Either 'content' or 'source_path' required"}), 400

    try:
        html = _build_html(title, fmt, raw)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    resolve = data.get("resolve") or []
    if not isinstance(resolve, list):
        return jsonify({"error": "resolve must be a list of comment ids"}), 400
    with store.lock:
        info = _load_meta().get(filename, {})
        edited = info.get("edited")
        if edited and data.get("base_revision") != info["revision"]:
            return jsonify({
                "error": f"The user edited this report in the browser (revision {info['revision']}). Read "
                         f"/api/reports/{filename}/source, merge your changes into it, and publish with "
                         f"\"base_revision\": {info['revision']}.",
                "revision": info["revision"]}), 409
        created, revision, replaced_autosave = _store_version(filename, title, fmt, raw, html)
        resolved = store.resolve_many(filename, resolve)
    url = f"{BASE_URL}/view/{filename}"
    log.info(f"Published: {filename} r{revision} ({len(html)} bytes, created={created})")
    result = {"filename": filename, "url": url, "created": created, "revision": revision}
    if resolve:
        result["resolved"] = resolved
    if replaced_autosave:
        result["autosave_replaced"] = True
    return jsonify(result)


@app.route("/api/reports", methods=["GET"])
def api_reports():
    """List all published reports."""
    meta = _load_meta()
    reports = []
    for f in sorted(REPORTS_DIR.glob("*.html"), key=lambda p: p.stat().st_mtime, reverse=True):
        stat = f.stat()
        m = meta.get(f.name, {})
        reports.append({
            "filename": f.name,
            "title": m.get("title", f.stem),
            "format": m.get("format", "html"),
            "size": stat.st_size,
            "modified": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(stat.st_mtime)),
        })
    return jsonify(reports)


@app.route("/api/health", methods=["GET"])
def api_health():
    """Health check endpoint."""
    return jsonify({
        "status": "ok",
        "reports": len(list(REPORTS_DIR.glob("*.html"))),
        "version": VERSION,
    })


# ---------------------------------------------------------------------------
# Static files — serve JS libs locally
# ---------------------------------------------------------------------------

@app.route("/static/lib/<path:filename>")
def serve_lib(filename):
    """Serve static library files (katex, mermaid)."""
    return send_from_directory(STATIC_DIR / "lib", filename)


# ---------------------------------------------------------------------------
# Excalidraw wrapper
# ---------------------------------------------------------------------------

def _wrap_excalidraw(title: str, raw_json: str) -> str:
    """Wrap raw Excalidraw JSON into a full HTML page."""
    import json as _json
    try:
        _json.loads(raw_json)
    except Exception as e:
        raise ValueError(f"Invalid Excalidraw JSON: {e}")

    bundle_ok = (STATIC_DIR / "lib" / "excalidraw-viewer.js").is_file()
    bundle_tag = (
        '<script src="/static/lib/excalidraw-viewer.js"></script>'
        if bundle_ok else ""
    )
    if not bundle_ok:
        log.error(
            "excalidraw-viewer.js missing from static/lib — run: "
            "restore it from the skill repository"
        )

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="/static/css/style.css">
<style>
  html, body {{ margin:0; padding:0; }}
  body.report-body {{ height:100vh; display:flex; flex-direction:column; background:var(--bg); color:var(--text); }}
  #excalidraw-app {{ flex:1; min-height:0; position:relative; }}
  body.report-body header {{ flex:0 0 auto; display:flex; align-items:center; gap:1.5rem; padding:1rem 2rem; background:var(--bg-card); border-bottom:1px solid var(--border); }}
  body.report-body header h1 {{ font-size:1.2rem; margin:0; }}
  body.report-body header a {{ color:var(--text-muted); text-decoration:none; }}
  body.report-body header a:hover {{ color:var(--accent-hover); }}
  #loading {{ position:absolute; inset:0; display:flex; align-items:center; justify-content:center; font-size:1.1rem; color:var(--text-muted); }}
</style>
{bundle_tag}
</head>
<body class="report-body">
<header>
  <a href="/">← Reports</a>
  <h1>{title}</h1>
</header>
<div id="excalidraw-app">
  <div id="loading">⏳ Loading Excalidraw …</div>
</div>
<script nonce="{_NONCE_MARK}">
  (function () {{
    var loading = document.getElementById("loading");
    function fail(msg) {{
      console.error("Excalidraw init failed:", msg);
      if (loading) {{
        loading.textContent = "❌ Excalidraw could not be loaded: " + msg;
        loading.style.color = "#cc6666";
      }}
    }}

    if (!window.ExcalidrawViewer) {{
      fail("Bundle excalidraw-viewer.js not loaded (see static/lib/).");
      return;
    }}

    var Excalidraw = window.ExcalidrawViewer.Excalidraw;
    var React = window.ExcalidrawViewer.React;
    var createRoot = window.ExcalidrawViewer.createRoot;

    if (!Excalidraw || !React || typeof createRoot !== "function") {{
      fail("Bundle incomplete (Excalidraw/React/createRoot missing).");
      return;
    }}

    var saveTimer = null;
    var saveStatus = null;
    var excalApi = null;

    var lastElements = null;

    /* Objects for the comment picker (id + readable label). */
    function publishObjects(els) {{
      if (els) lastElements = els;
      var list = [];
      var arr = lastElements || [];
      if (arr && !Array.isArray(arr) && arr.elements) arr = arr.elements;
      arr.forEach(function (el, i) {{
        if (!el || el.isDeleted) return;
        var label;
        if (el.type === "text" && el.text) {{
          label = "Text: " + el.text.replace(/\\n/g, " ").slice(0, 40);
        }} else {{
          var t = el.type || "Object";
          label = t.charAt(0).toUpperCase() + t.slice(1) + " #" + (i + 1);
        }}
        list.push({{ id: el.id, label: label }});
      }});
      window.__EXCAL_OBJECTS__ = list;
      document.dispatchEvent(new CustomEvent("excal:objects", {{ detail: list }}));
    }}

    function showStatus(msg) {{
      if (!saveStatus) {{
        saveStatus = document.createElement("div");
        saveStatus.id = "excal-status";
        saveStatus.style.cssText = "position:fixed;top:8px;right:16px;z-index:10000;font-size:0.8rem;padding:4px 10px;border-radius:6px;background:rgba(40,40,50,0.9);color:#aaa;";
        document.body.appendChild(saveStatus);
      }}
      saveStatus.textContent = msg;
    }}

    function scheduleSave(state) {{
      if (saveTimer) clearTimeout(saveTimer);
      showStatus("…");
      saveTimer = setTimeout(function () {{
        fetch("/api/reports/" + encodeURIComponent(window.__REPORT_FILENAME__ || "") + "/excalidraw?rev=" + (window.__REPORT_REVISION__ || 1), {{
          method: "POST",
          headers: {{"Content-Type": "application/json"}},
          body: JSON.stringify(state)
        }}).then(function (r) {{
          showStatus(r.ok ? "✓" : "⚠");
          setTimeout(function () {{ if (saveStatus) saveStatus.textContent = ""; }}, 1200);
        }}).catch(function () {{ showStatus("⚠"); }});
      }}, 800);
    }}

    /* Load the saved drawing, else the published one.
       setTimeout(0): __REPORT_FILENAME__ is set by a script after this one. */
    setTimeout(function () {{
    fetch("/api/reports/" + encodeURIComponent(window.__REPORT_FILENAME__ || "") + "/excalidraw")
      .then(function (r) {{ return r.json(); }})
      .then(function (res) {{
        var orig = JSON.parse({_script_safe(raw_json)});
        var initialData = orig;
        if (res && res.saved && res.data) {{
          /* onChange liefert in diesem Bundle das Element-Array – zu initialData
             ({{elements, appState, files}}) normalisieren, sonst wie gespeichert. */
          if (Array.isArray(res.data)) {{
            initialData = {{ elements: res.data, appState: orig.appState || {{}} , files: orig.files || {{}} }};
          }} else {{
            initialData = res.data;
          }}
        }}
        var container = document.getElementById("excalidraw-app");
        container.innerHTML = "";
        createRoot(container).render(
          React.createElement(Excalidraw, {{
            initialData: initialData,
            viewModeEnabled: false,
            zenModeEnabled: true,
            gridModeEnabled: false,
            excalidrawAPI: function (api) {{ excalApi = api; }},
            onChange: function (state) {{ scheduleSave(state); publishObjects(state); }},
            UIOptions: {{ canvasActions: {{ export: {{ saveFileToDisk: true }} }} }}
          }})
        );
        publishObjects(initialData.elements || (Array.isArray(initialData) ? initialData : []));
        if (loading && loading.parentNode) {{
          loading.parentNode.removeChild(loading);
        }}
      }})
      .catch(function (err) {{ fail(String((err && err.message) || err)); }});
    }}, 0);
  }})();
</script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Markmap wrapper
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Reveal.js wrapper
# ---------------------------------------------------------------------------

def _wrap_revealjs(title: str, markdown: str) -> str:
    """Wrap Markdown (slides separated by ---) into a Reveal.js presentation."""
    # Convert markdown to reveal.js sections
    lines = markdown.split("\n")
    sections = []
    current = []
    for line in lines:
        if line.strip() == "---" or line.strip() == "***":
            if current:
                sections.append("\n".join(current))
                current = []
        else:
            current.append(line)
    if current:
        sections.append("\n".join(current))

    slides_html = ""
    for i, sec in enumerate(sections):
        if not sec.strip():
            continue
        rendered = render_markdown(sec)
        # Convert "- . " fragment syntax to <li class="fragment">
        rendered = re.sub(r'<li>\. ', '<li class="fragment">. ', rendered)
        if i == 0:
            slides_html += f'    <section>\n      <h1>{title}</h1>\n      {rendered}\n    </section>\n'
        else:
            slides_html += f'    <section>\n      {rendered}\n    </section>\n'

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="/static/css/style.css">
<link rel="stylesheet" href="/static/lib/revealjs/reveal.css">
<link rel="stylesheet" href="/static/lib/revealjs/highlight.css">
<style>
  html, body {{ margin:0; padding:0; }}
  body.report-body {{ height:100vh; display:flex; flex-direction:column; background:var(--bg); color:var(--text); }}
  body.report-body header {{ flex:0 0 auto; display:flex; align-items:center; gap:1.5rem; padding:1rem 2rem; background:var(--bg-card); border-bottom:1px solid var(--border); }}
  body.report-body header h1 {{ font-size:1.2rem; margin:0; }}
  body.report-body header a {{ color:var(--text-muted); text-decoration:none; }}
  body.report-body header a:hover {{ color:var(--accent-hover); }}
  .reveal {{ flex:1; min-height:0; }}
  .reveal .slides section {{ color: var(--text); }}
  .reveal h1, .reveal h2, .reveal h3 {{ color: var(--accent); }}
</style>
</head>
<body class="report-body">
<header>
  <a href="/">← Reports</a>
  <h1>{title}</h1>
</header>
<div class="reveal">
  <div class="slides">
{slides_html}
  </div>
</div>
<script src="/static/lib/revealjs/reveal.min.js?v=2"></script>
<script src="/static/lib/revealjs/highlight.js?v=2"></script>
<script src="/static/lib/revealjs/plugin/zoom.js?v=2"></script>
<script src="/static/lib/revealjs/plugin/search.js?v=2"></script>
<script nonce="{_NONCE_MARK}">
  document.addEventListener('DOMContentLoaded', function() {{
    Reveal.initialize({{
      hash: true,
      slideNumber: true,
      transition: 'slide',
      controls: true,
      progress: true,
      help: true,
      plugins: [RevealHighlight, RevealZoom, RevealSearch]
    }});
  }});
</script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Routes — Quiz results
# ---------------------------------------------------------------------------

@app.route("/api/quiz/result", methods=["POST"])
def api_quiz_result():
    """Store a quiz or flashcard result. Reachable from the sandbox, hence the limits."""
    if (request.content_length or 0) > 256 * 1024:
        return jsonify({"error": "result too large"}), 413
    data = request.get_json() or {}
    filename = (data.get("filename") or "").strip()
    if not filename:
        return jsonify({"error": "filename required"}), 400
    for key in ("score", "total", "avg_rating"):
        if data.get(key) is not None and _number(data[key]) is None:
            return jsonify({"error": f"{key} must be a number"}), 400
    for key in ("answers", "cards"):
        if data.get(key) is not None and not isinstance(data[key], list):
            return jsonify({"error": f"{key} must be a list"}), 400
    quiz_id = str(data.get("quiz_id") or "").strip()
    qtype = (data.get("type") or "quiz").strip()
    entry = {
        "type": qtype,
        "score": data.get("score"),
        "total": data.get("total"),
        "answers": data.get("answers") or [],
        "cards": data.get("cards") or [],
        "avg_rating": data.get("avg_rating"),
    }
    saved = _save_result(filename, entry, quiz_id)
    return jsonify(saved), 201


@app.route("/api/quiz/results", methods=["GET"])
def api_quiz_results():
    """List stored results, optionally for one filename."""
    filename = request.args.get("filename")
    if filename:
        return jsonify(_load_results(filename))
    out = []
    for fp in RESULTS_DIR.glob("*.json"):
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            for e in data:
                e.setdefault("_file", fp.name)
                out.append(e)
        except Exception:
            pass
    out.sort(key=lambda c: c.get("ts", ""), reverse=True)
    return jsonify(out[:200])


@app.route("/api/quiz/results", methods=["DELETE"])
def api_quiz_results_delete():
    """Delete the results of one quiz_id or filename."""
    quiz_id = request.args.get("quiz_id")
    filename = request.args.get("filename")
    if quiz_id:
        fp = _result_path(f"{quiz_id}.json")
        if fp.exists():
            fp.unlink()
            return jsonify({"deleted": quiz_id})
        return jsonify({"error": "not found"}), 404
    if filename:
        fp = _result_path(os.path.basename(filename))
        if fp.exists():
            fp.unlink()
            return jsonify({"deleted": filename})
        return jsonify({"error": "not found"}), 404
    return jsonify({"error": "quiz_id or filename required"}), 400


# ---------------------------------------------------------------------------
# Routes — Quiz results dashboard (auto-aggregiert, keine separate Datei)
# ---------------------------------------------------------------------------

@app.route("/quiz-results")
def quiz_results_page():
    """All results, grouped by quiz and version (quiz_id)."""
    import html as html_mod

    # Group by type and quiz
    groups = {}
    flash_groups = {}
    for fp in sorted(RESULTS_DIR.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True):
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        for e in data:
            qtype = e.get("type") or "quiz"
            qid = (e.get("quiz_id") or "").strip() or fp.name[:-5]
            base = re.sub(r'-v\d+$', '', qid)
            score = _number(e.get("score")) or 0
            total = _number(e.get("total")) or 1
            pct = round(100 * score / total) if total else 0
            entry = {
                "version": qid,
                "type": qtype,
                "score": score,
                "total": total,
                "pct": pct,
                "ts": e.get("ts", ""),
                "id": e.get("id", ""),
                "answers": e.get("answers") or [],
                "cards": e.get("cards") or [],
                "avg_rating": e.get("avg_rating"),
            }
            if qtype == "flashcard":
                flash_groups.setdefault(base, []).append(entry)
            else:
                groups.setdefault(base, []).append(entry)

    for base in groups:
        groups[base].sort(key=lambda x: x["ts"], reverse=True)
    for base in flash_groups:
        flash_groups[base].sort(key=lambda x: x["ts"], reverse=True)

    # Build cards: Quiz zuerst
    cards = []
    for base, entries in sorted(groups.items(), key=lambda kv: kv[1][0]["ts"] if kv[1] else "", reverse=True):
        total_score = sum(e["score"] for e in entries)
        total_total = sum(e["total"] for e in entries)
        overall_pct = round(100 * total_score / total_total) if total_total else 0
        versions_html = "".join(
            f'<li class="quiz-version" data-quiz-id="{html_mod.escape(e["version"])}">'
            f'<span class="ver-label">{html_mod.escape(e["version"])}</span>'
            f'<span class="ver-score">{e["score"]}/{e["total"]} · {e["pct"]}%</span>'
            f'<span class="ver-ts">{html_mod.escape(e["ts"])}</span>'
            f'<span class="ver-hint">Right-click or long press the quiz to delete</span>'
            f'</li>'
            for e in entries
        )
        cards.append(
            f'<div class="card quiz-group">'
            f'<details>'
            f'<summary class="quiz-summary" data-quiz-base="{html_mod.escape(base)}">'
            f'<span class="card-title">📝 {html_mod.escape(base)}</span>'
            f'<span class="card-meta">{len(entries)} attempt(s) · total {total_score}/{total_total} · {overall_pct}%</span>'
            f'<span class="quiz-score-bar"><span style="width:{overall_pct}%"></span></span>'
            f'</summary>'
            f'<ul class="quiz-versions">{versions_html}</ul>'
            f'</details>'
            f'</div>'
        )

    # Flashcard-Karten separat
    fc_cards = []
    for base, entries in sorted(flash_groups.items(), key=lambda kv: kv[1][0]["ts"] if kv[1] else "", reverse=True):
        latest = entries[0]
        avg = latest.get("avg_rating")
        avg_str = f" · avg. rating {html_mod.escape(str(avg))}" if avg else ""
        versions_html = "".join(
            '<li class="quiz-version" data-quiz-id="%s">'
            '<span class="ver-label">%s</span>'
            '<span class="ver-score">%d cards</span>'
            '<span class="ver-ts">%s</span>'
            '<span class="ver-hint">Right-click or long press the quiz to delete</span>'
            '</li>' % (
                html_mod.escape(e["version"]),
                html_mod.escape(e["version"]),
                len(e["cards"]),
                html_mod.escape(e["ts"]),
            )
            for e in entries
        )
        fc_cards.append(
            f'<div class="card quiz-group fc-group">'
            f'<details>'
            f'<summary class="quiz-summary" data-quiz-base="{html_mod.escape(base)}">'
            f'<span class="card-title">🃏 {html_mod.escape(base)}</span>'
            f'<span class="card-meta">{len(entries)} attempt(s){avg_str} · {html_mod.escape(entries[0]["ts"])}</span>'
            f'<span class="quiz-score-bar"><span style="width:100%"></span></span>'
            f'</summary>'
            f'<ul class="quiz-versions">{versions_html}</ul>'
            f'</details>'
            f'</div>'
        )

    quiz_part = "".join(cards) or '<p class="empty">No quiz results yet.</p>'
    fc_part = "".join(fc_cards) or '<p class="empty">No flashcard results yet.</p>'
    cards_html = f'<section id="quiz-section"><h2>📝 Quiz results</h2>{quiz_part}</section><section id="flashcard-section"><h2>🃏 Flashcard results</h2>{fc_part}</section>'

    detail = json.dumps(groups, ensure_ascii=False, indent=2)

    html = f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Quiz results</title>
<link rel="stylesheet" href="/static/css/style.css">
<style>
  /* ── Quiz results ─────────────────────────── */
  main {{ max-width: 960px; }}

  .quiz-progress {{
    color: var(--text-muted); font-size: 0.9rem; margin-bottom: 1.5rem;
    padding: 0.75rem 1rem; background: var(--bg-card);
    border: 1px solid var(--border); border-radius: var(--radius);
  }}

  .quiz-group {{
    background: var(--bg-card);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    margin-bottom: 1rem;
    overflow: hidden;
    transition: border-color 0.15s;
  }}
  .quiz-group:hover {{ border-color: var(--accent); }}

  .quiz-group details {{ width: 100%; }}

  .quiz-summary {{
    cursor: pointer; padding: 1rem 1.2rem 1rem 2.2rem; list-style: none; position: relative;
    -webkit-user-select: none; user-select: none;
    -webkit-touch-callout: none; touch-action: manipulation;
    display: flex; flex-direction: column; gap: 0.4rem;
    transition: background 0.15s;
  }}
  .quiz-summary:hover {{ background: var(--bg-hover); }}
  .quiz-summary::-webkit-details-marker {{ display: none; }}

  .quiz-summary::before {{
    content: '▶'; font-size: 0.65rem; color: var(--text-muted);
    position: absolute; left: 1rem; top: 1.35rem;
    transition: transform 0.15s;
  }}
  .quiz-group details[open] .quiz-summary::before {{ content: '▼'; }}

  .card-title {{
    font-weight: 600; font-size: 1rem; color: var(--text);
    display: flex; align-items: center; gap: 0.5rem;
  }}
  .card-meta {{ color: var(--text-muted); font-size: 0.85rem; }}

  .quiz-score-bar {{
    display: block; height: 6px; background: var(--bg-hover);
    border-radius: 3px; overflow: hidden; margin-top: 0.3rem;
  }}
  .quiz-score-bar > span {{
    display: block; height: 100%; background: var(--accent);
    border-radius: 3px; transition: width 0.3s;
  }}

  .quiz-versions {{
    list-style: none; padding: 0; margin: 0;
    border-top: 1px solid var(--border);
    background: var(--bg);
  }}
  .quiz-versions li {{
    display: flex; gap: 0.8rem; padding: 0.6rem 1.2rem;
    border-bottom: 1px solid var(--border);
    cursor: pointer; align-items: center;
    transition: background 0.12s;
  }}
  .quiz-versions li:last-child {{ border-bottom: none; }}
  .quiz-versions li:hover {{ background: var(--bg-hover); }}

  .ver-label {{ font-weight: 500; color: var(--text); font-size: 0.85rem; min-width: 7rem; }}
  .ver-score {{ color: var(--accent); font-size: 0.85rem; min-width: 5.5rem; }}
  .ver-ts {{ flex: 1; color: var(--text-muted); font-size: 0.8rem; }}
  .ver-hint {{
    color: var(--text-muted); font-size: 0.72rem; opacity: 0;
    transition: opacity 0.15s;
  }}
  .quiz-versions li:hover .ver-hint {{ opacity: 0.7; }}

  .ctx-menu {{
    position: fixed; z-index: 9999; min-width: 180px;
    background: var(--bg-card); border: 1px solid var(--border);
    border-radius: var(--radius); box-shadow: 0 8px 32px rgba(0,0,0,0.55);
    padding: 5px; display: flex; flex-direction: column; gap: 1px;
  }}
  .ctx-menu[hidden] {{ display: none; }}
  .ctx-menu button {{
    background: none; border: none; color: var(--text);
    text-align: left; padding: 9px 14px; font-size: 0.9rem;
    border-radius: 6px; cursor: pointer; white-space: nowrap;
    display: flex; align-items: center; gap: 0.5rem;
    transition: background 0.12s;
  }}
  .ctx-menu button:hover {{ background: var(--bg-hover); }}
  .ctx-menu button.danger {{ color: var(--error); }}
  .ctx-menu button.danger:hover {{ background: rgba(204,102,102,0.15); }}

  .json-overlay {{
    position: fixed; inset: 0; background: rgba(0,0,0,0.55);
    display: flex; align-items: center; justify-content: center; z-index: 1000;
    padding: 2rem;
  }}
  .json-overlay[hidden] {{ display: none; }}
  .json-overlay-content {{
    background: var(--bg-card); border: 1px solid var(--border);
    border-radius: var(--radius); padding: 1.5rem; width: 90%; max-width: 800px;
    max-height: 80vh; overflow: auto; font-family: var(--font-mono); font-size: 0.8rem;
    white-space: pre-wrap; line-height: 1.5; color: var(--text);
  }}
  .json-overlay-close {{
    margin-top: 1rem; padding: 0.5rem 1.2rem; background: var(--accent);
    color: #fff; border: none; border-radius: var(--radius);
    cursor: pointer; font-size: 0.9rem; font-family: var(--font-sans);
    transition: background 0.15s;
  }}
  .json-overlay-close:hover {{ background: var(--accent-hover); }}

  @media (max-width: 640px) {{
    .quiz-summary {{ padding: 0.9rem 1rem; }}
    .quiz-versions li {{ padding: 0.5rem 1rem; flex-wrap: wrap; }}
    .ver-hint {{ display: none; }}
    .json-overlay {{ padding: 1rem; }}
  }}
</style>
</head>
<body>
<header>
  <a href="/">← Reports</a>
  <h1>📊 Quiz results</h1>
</header>
<main>
  <p class="quiz-progress">All saved attempts, grouped by quiz and version.</p>
  {cards_html}
</main>
<footer><small>Report-Viewer · Quiz results</small></footer>

<div class="json-overlay" id="json-overlay" hidden>
  <div class="json-overlay-content" id="json-overlay-content"></div>
  <button class="json-overlay-close" id="json-overlay-close">Close</button>
</div>

<script>
(function () {{
  "use strict";

  var ctx = null;
  var pressTimer = null;
  var longPressed = false;
  var startX = 0, startY = 0;

  /* Context menu, as on the dashboard */
  function buildContext() {{
    var menu = document.createElement("div");
    menu.id = "ctx-menu";
    menu.className = "ctx-menu";
    menu.hidden = true;
    menu.innerHTML =
      '<button data-act="show-json">📋 JSON Details</button>' +
      '<button data-act="download-json">⬇️ Download JSON</button>' +
      '<button data-act="delete-version" class="danger">🗑️ Delete</button>';
    document.body.appendChild(menu);
    return menu;
  }}

  function showContext(x, y, base) {{
    if (!ctx) ctx = buildContext();
    ctx.dataset.quizBase = base;
    ctx.hidden = false;
    var w = ctx.offsetWidth, h = ctx.offsetHeight;
    ctx.style.left = Math.min(x, window.innerWidth - w - 8) + "px";
    ctx.style.top = Math.min(y, window.innerHeight - h - 8) + "px";
  }}

  function hideContext() {{ if (ctx) ctx.hidden = true; }}

  /* Quiz the menu was opened for */
  function currentBase() {{
    return (ctx && ctx.dataset.quizBase) ? ctx.dataset.quizBase : "";
  }}

  /* quiz_ids shown in that card */
  function versionIds(base) {{
    var summary = document.querySelector('.quiz-summary[data-quiz-base="' + CSS.escape(base) + '"]');
    if (!summary) return [];
    var details = summary.closest("details") || summary.parentElement;
    return Array.prototype.map.call(
      details.querySelectorAll(".quiz-version"),
      function (li) {{ return li.dataset.quizId; }}
    );
  }}

  /* Results of that card, filtered here */
  function fetchJson(base) {{
    return fetch("/api/quiz/results")
      .then(function (r) {{ return r.json(); }})
      .then(function (all) {{
        var vids = versionIds(base);
        return all.filter(function (r) {{
          var f = (r._file || "").replace(/\.json$/, "");
          return vids.some(function (v) {{ return f === v || f.indexOf(v) === 0; }});
        }});
      }});
  }}

  function onContextAction(act) {{
    var base = currentBase();
    hideContext();

    if (act === "delete-version") {{
      if (!confirm('Delete all results of "' + base + '"?')) return;
      Promise.all(versionIds(base).map(function (qid) {{
        return fetch("/api/quiz/results?quiz_id=" + encodeURIComponent(qid), {{ method: "DELETE" }});
      }})).then(function () {{ location.reload(); }});
      return;
    }}

    fetchJson(base).then(function (rows) {{
      var payload = rows.length === 1 ? rows[0] : {{ quizzes: rows }};
      var jsonStr = JSON.stringify(payload, null, 2);

      if (act === "show-json") {{
        var overlay = document.getElementById("json-overlay");
        var content = document.getElementById("json-overlay-content");
        if (!overlay || !content) return;
        content.textContent = jsonStr;
        overlay.hidden = false;
      }} else if (act === "download-json") {{
        var blob = new Blob([jsonStr], {{ type: "application/json" }});
        var url = URL.createObjectURL(blob);
        var a = document.createElement("a");
        a.href = url;
        a.download = base + "-results.json";
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
      }}
    }});
  }}

  document.addEventListener("DOMContentLoaded", function () {{
    ctx = buildContext();
    ctx.addEventListener("click", function (e) {{
      var btn = e.target.closest("button[data-act]");
      if (!btn) return;
      onContextAction(btn.dataset.act);
    }});

    /* Cards */
    document.querySelectorAll(".quiz-summary").forEach(function (summary) {{
      var base = summary.dataset.quizBase;

      /* Ignore the click that ends a long press */
      summary.addEventListener("click", function (e) {{
        if (e.target.closest("#ctx-menu")) return;
        if (longPressed) {{ longPressed = false; return; }}
      }});

      /* Right-click */
      summary.addEventListener("contextmenu", function (e) {{
        e.preventDefault();
        showContext(e.clientX, e.clientY, base);
      }});

      /* Long press, mouse */
      summary.addEventListener("mousedown", function (e) {{
        if (e.button !== 0) return;
        if (e.target.closest("#ctx-menu")) return;
        longPressed = false;
        pressTimer = setTimeout(function () {{
          longPressed = true;
          showContext(e.clientX, e.clientY, base);
        }}, 500);
      }});
      summary.addEventListener("mouseup", function () {{ clearTimeout(pressTimer); }});
      summary.addEventListener("mouseleave", function () {{ clearTimeout(pressTimer); }});

      /* Long press, touch */
      summary.addEventListener("touchstart", function (e) {{
        if (e.touches.length !== 1) return;
        var t = e.touches[0];
        startX = t.clientX; startY = t.clientY;
        longPressed = false;
        pressTimer = setTimeout(function () {{
          longPressed = true;
          showContext(startX, startY, base);
        }}, 500);
      }}, {{ passive: true }});

      summary.addEventListener("touchend", function () {{ clearTimeout(pressTimer); }});
      summary.addEventListener("touchmove", function (e) {{
        if (e.touches.length !== 1) return;
        var t = e.touches[0];
        if (Math.abs(t.clientX - startX) > 10 || Math.abs(t.clientY - startY) > 10) {{
          clearTimeout(pressTimer);
        }}
      }}, {{ passive: true }});
    }});

    /* Escape closes menu and overlay */
    document.addEventListener("keydown", function (e) {{
      if (e.key !== "Escape") return;
      hideContext();
      var ov = document.getElementById("json-overlay");
      if (ov) ov.hidden = true;
    }});

    /* Close the overlay */
    var overlay = document.getElementById("json-overlay");
    var closeBtn = document.getElementById("json-overlay-close");
    if (overlay && closeBtn) {{
      closeBtn.addEventListener("click", function () {{ overlay.hidden = true; }});
      overlay.addEventListener("click", function (e) {{
        if (e.target === overlay) overlay.hidden = true;
      }});
    }}
  }});
}})();
</script>
</body>
</html>"""
    return Response(html, mimetype="text/html")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    log.info(f"Report-Viewer {VERSION} starting on {HOST}:{PORT}")
    log.info(f"Reports dir: {REPORTS_DIR}")
    log.info(f"Base URL: {BASE_URL}")
    if AUTH_OFF and HOST not in LOOPBACK:
        log.warning("REPORT_VIEWER_AUTH=off: every device on the network can read, change and delete reports.")
    app.run(host=HOST, port=PORT, debug=False)
