/* Markdown editor: live preview, local draft, conflict check on save. */
(function () {
  "use strict";

  var FILE = window.__REPORT_FILENAME__;
  var KEY = "rv-edit:" + FILE;
  var URL_SOURCE = "/api/reports/" + encodeURIComponent(FILE) + "/source";
  function el(id) { return document.getElementById(id); }
  var area = el("source"), preview = el("preview"), save = el("save"), status = el("status"), notice = el("notice");
  var base = window.__REPORT_REVISION__;
  var saved = area.value;
  var saving = false;

  function dirty() { return area.value !== saved; }

  function api(method, url, body) {
    return fetch(url, {
      method: method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        return { ok: r.ok, code: r.status, data: data };
      });
    });
  }

  function draft(value) {
    try {
      if (value === undefined) return JSON.parse(localStorage.getItem(KEY));
      if (value) localStorage.setItem(KEY, JSON.stringify(value));
      else localStorage.removeItem(KEY);
    } catch (e) { /* storage blocked: the leave warning still protects the text */ }
    return null;
  }

  function say(text, actions) {
    notice.replaceChildren(text);
    (actions || []).forEach(function (a) {
      var node = document.createElement(a.href ? "a" : "button");
      node.textContent = a.label;
      if (a.href) { node.href = a.href; node.target = "_blank"; }
      else { node.type = "button"; node.addEventListener("click", a.run); }
      notice.append(node);
    });
    notice.hidden = false;
  }

  function update() {
    save.disabled = saving || !dirty() || !area.value.trim();
    status.textContent = saving ? "Saving …" : dirty() ? "Unsaved changes" : "";
  }

  /* ── Preview ────────────────────────────────────────────────── */

  var timer, request = 0;
  function render() {
    var mine = ++request;
    api("POST", "/api/preview", { source: area.value }).then(function (r) {
      if (mine !== request) return;              /* a newer one is on its way */
      if (!r.ok) throw new Error(r.code);
      preview.innerHTML = r.data.html;           /* the server escapes raw HTML */
      window.rvRender(preview);
      follow();
    }).catch(function () { status.textContent = "Preview not available"; });
  }

  function follow() {
    var room = area.scrollHeight - area.clientHeight;
    if (room > 0) preview.scrollTop = area.scrollTop / room * (preview.scrollHeight - preview.clientHeight);
  }

  function changed() {
    draft(dirty() ? { text: area.value, base: base } : null);
    update();
    clearTimeout(timer);
    timer = setTimeout(render, 250);
  }

  /* ── Save ───────────────────────────────────────────────────── */

  function store() {
    if (saving || !dirty() || !area.value.trim()) return;
    saving = true;
    update();
    var text = area.value, author = "";
    try { author = JSON.parse(localStorage.getItem("rv-author")) || ""; } catch (e) { /* no name */ }
    api("PUT", URL_SOURCE, { source: text, base_revision: base, author: author }).then(function (r) {
      saving = false;
      if (r.code === 409) return conflict(r.data.revision);
      if (!r.ok) throw new Error(r.data.error || r.code);
      saved = text;
      base = r.data.revision;
      notice.hidden = true;
      if (dirty()) return changed();             /* typed on while saving */
      draft(null);
      location.href = el("back").href;
    }).catch(function (err) {
      saving = false;
      say("Not saved: " + err.message + ". Your text is still here.");
    }).then(update);
  }

  function conflict(current) {
    say("Version " + current + " was published while you were editing. Your text is not saved yet.", [
      { label: "See what changed", href: "/diff/" + encodeURIComponent(FILE) + "?from=" + base + "&to=" + current },
      { label: "Save mine as a new version", run: function () { base = current; store(); } },
      { label: "Discard mine", run: discard }
    ]);
  }

  function discard() {
    draft(null);
    saved = area.value;                          /* no leave warning */
    location.reload();
  }

  /* ── Formatting ─────────────────────────────────────────────── */

  function insert(text, from, to) {
    area.focus();
    area.setSelectionRange(from, to);
    /* execCommand keeps the browser's undo history, setRangeText does not */
    if (!document.execCommand("insertText", false, text)) {
      area.setRangeText(text, from, to, "end");
      changed();
    }
  }

  function wrap(before, after, sample) {
    var from = area.selectionStart, to = area.selectionEnd;
    var text = area.value.slice(from, to) || sample;
    insert(before + text + after, from, to);
    area.setSelectionRange(from + before.length, from + before.length + text.length);
  }

  function prefix(mark) {
    var from = area.value.lastIndexOf("\n", area.selectionStart - 1) + 1;
    var to = area.value.indexOf("\n", area.selectionEnd);
    if (to < 0) to = area.value.length;
    insert(area.value.slice(from, to).split("\n").map(function (l) { return mark + l; }).join("\n"), from, to);
  }

  var TOOLS = {
    heading: function () { prefix("## "); },
    bold: function () { wrap("**", "**", "bold"); },
    italic: function () { wrap("*", "*", "italic"); },
    list: function () { prefix("- "); },
    link: function () { wrap("[", "](https://)", "text"); },
    code: function () {
      var block = area.value.slice(area.selectionStart, area.selectionEnd).indexOf("\n") >= 0;
      wrap(block ? "```\n" : "`", block ? "\n```" : "`", "code");
    }
  };

  /* ── Setup ──────────────────────────────────────────────────── */

  document.querySelectorAll("[data-tool]").forEach(function (b) {
    b.addEventListener("click", function () { TOOLS[b.dataset.tool](); });
  });
  el("tab").addEventListener("click", function () {
    var on = document.body.classList.toggle("show-preview");
    this.setAttribute("aria-pressed", on);
    this.textContent = on ? "Write" : "Preview";
    if (on) follow();
  });
  area.addEventListener("input", changed);
  area.addEventListener("scroll", follow);
  save.addEventListener("click", store);
  document.addEventListener("keydown", function (e) {
    if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey) return;
    var key = e.key.toLowerCase();
    if (key === "s") { e.preventDefault(); store(); }
    else if (document.activeElement === area && (key === "b" || key === "i")) {
      e.preventDefault();
      TOOLS[key === "b" ? "bold" : "italic"]();
    }
  });
  addEventListener("beforeunload", function (e) { if (dirty()) e.preventDefault(); });

  var old = draft();
  if (old && old.text !== saved) {
    area.value = old.text;
    base = old.base;                             /* saving then detects a newer version */
    say("Your unsaved changes were restored.", [{ label: "Discard them", run: discard }]);
  }
  update();
  render();
})();
