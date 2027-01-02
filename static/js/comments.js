/* Report-Viewer comment sidebar.
 * Lives in a shadow root so report styles and the sidebar cannot affect each other.
 * Drafts stay in localStorage until they are sent; everything else is server state,
 * kept current by long-polling /api/reports/<file>/state. */
(function () {
  "use strict";

  var FILE = window.__REPORT_FILENAME__;
  if (!FILE) return;
  var PAGE_REV = window.__REPORT_REVISION__ || 1;
  var FRAME = !!window.__FRAME_MODE__;
  var STATE_URL = "/api/reports/" + encodeURIComponent(FILE) + "/state";

  /* ── Texts ──────────────────────────────────────────────────── */

  var TEXT = {
    de: {
      comments: "Kommentare", comment: "Kommentieren", close: "Schließen", change: "Änderung",
      question: "Frage", open: "Offen", in_progress: "In Arbeit", needs_input: "Rückfrage",
      done: "Erledigt", draft: "Entwurf", drafts: "Entwürfe", lost: "Stelle nicht mehr gefunden",
      whole: "Ganzer Report", element: "Element", card: "Karte", addWhole: "Zum ganzen Report",
      placeholder: "Was soll der Agent tun oder beantworten?", name: "Dein Name (optional)",
      add: "Hinzufügen", save: "Speichern", cancel: "Abbrechen", edit: "Bearbeiten",
      del: "Löschen", reply: "Antworten", replyPh: "Antwort …", sendReply: "Antwort senden",
      resolve: "Erledigt", reopen: "Wieder öffnen", send1: "1 Kommentar an Agent senden",
      sendN: "{n} Kommentare an Agent senden", approve: "Freigeben",
      approved: "Version {n} freigegeben", empty: "Noch keine Kommentare.",
      emptyHint: "Markiere Text oder klicke auf ein Bild oder Diagramm.",
      emptyFrame: "Dieser Report läuft isoliert. Kommentiere ihn als Ganzes.",
      waiting: "Agent wartet auf dein Feedback", working: "Agent arbeitet daran",
      away: "Gesendet. Sag deinem Agenten im Chat Bescheid.", idle: "Agent wartet gerade nicht",
      offline: "Keine Verbindung zum Viewer", copy: "Nachricht kopieren", copied: "Kopiert",
      prompt: "Bitte bearbeite das Feedback zum Report {f}.",
      newVersion: "Neue Version {n}", reload: "Neu laden", diff: "Änderungen", deleted: "Gelöscht",
      undo: "Rückgängig", failed: "Nicht gespeichert: ", object: "Objekt (optional)",
      gone: "Dieser Report wurde gelöscht.", you: "Du", kind: "Art"
    },
    en: {
      comments: "Comments", comment: "Comment", close: "Close", change: "Change",
      question: "Question", open: "Open", in_progress: "In progress", needs_input: "Needs input",
      done: "Done", draft: "Draft", drafts: "Drafts", lost: "Passage no longer found",
      whole: "Whole report", element: "Element", card: "Card", addWhole: "On the whole report",
      placeholder: "What should the agent do or answer?", name: "Your name (optional)",
      add: "Add", save: "Save", cancel: "Cancel", edit: "Edit",
      del: "Delete", reply: "Reply", replyPh: "Reply …", sendReply: "Send reply",
      resolve: "Done", reopen: "Reopen", send1: "Send 1 comment to agent",
      sendN: "Send {n} comments to agent", approve: "Approve",
      approved: "Version {n} approved", empty: "No comments yet.",
      emptyHint: "Select text, or click an image or diagram.",
      emptyFrame: "This report runs isolated. Comment on it as a whole.",
      waiting: "Agent is waiting for your feedback", working: "Agent is working on it",
      away: "Sent. Let your agent know in the chat.", idle: "Agent is not waiting right now",
      offline: "No connection to the viewer", copy: "Copy message", copied: "Copied",
      prompt: "Please process the feedback on report {f}.",
      newVersion: "New version {n}", reload: "Reload", diff: "Changes", deleted: "Deleted",
      undo: "Undo", failed: "Not saved: ", object: "Object (optional)",
      gone: "This report was deleted.", you: "You", kind: "Kind"
    }
  };
  var LANG = /^de/i.test(navigator.language || "") ? "de" : "en";
  function t(key, vars) {
    return TEXT[LANG][key].replace(/\{(\w)\}/g, function (_, k) { return vars[k]; });
  }
  var ICON = { draft: "✎", open: "●", in_progress: "◐", needs_input: "?", done: "✓" };

  /* ── Small helpers ──────────────────────────────────────────── */

  function h(tag, attrs) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      var v = attrs[k];
      if (k.slice(0, 2) === "on") node.addEventListener(k.slice(2), v);
      else if (k in node && k !== "list") node[k] = v;
      else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v);
    });
    for (var i = 2; i < arguments.length; i++) {
      [].concat(arguments[i]).forEach(function (c) {
        if (c || c === 0) node.append(c);
      });
    }
    return node;
  }
  var store = {
    get: function (area, key, fallback) {
      try { return JSON.parse(window[area].getItem(key)) || fallback; } catch (e) { return fallback; }
    },
    set: function (area, key, value) {
      try { window[area].setItem(key, JSON.stringify(value)); } catch (e) { /* storage blocked */ }
    }
  };
  function api(method, url, body) {
    return fetch(url, {
      method: method, headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) throw new Error(data.error || r.status);
        return data;
      });
    });
  }

  /* ── State ──────────────────────────────────────────────────── */

  var DRAFT_KEY = "rv-drafts:" + FILE;
  var state = { comments: [], revision: PAGE_REV, approved: null, agent_waiting: false, exists: true };
  var drafts = store.get("localStorage", DRAFT_KEY, []);
  var composer = null;        /* {anchor, kind, text, draftId, commentId} */
  var reply = null;           /* {id, text} */
  var hiddenIds = {};         /* deleted, undo still possible */
  var flushDelete = null;
  var active = null;
  var online = true;
  var showDone = false;
  var found = {};             /* id -> true if the anchor was located */
  var pending = null;         /* anchor behind the floating button */
  var ui = {};

  function saveDrafts() { store.set("localStorage", DRAFT_KEY, drafts); }
  function author() { return store.get("localStorage", "rv-author", ""); }

  /* ── Anchoring: quote plus surrounding text ─────────────────── */

  var SKIP = "script, style, noscript, textarea, button, select, svg, .mermaid, .katex-inline, .katex-block, #rv-comments";

  /* Visible text with collapsed whitespace; map[i] = [node, offset] of character i. */
  function textIndex() {
    var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode: function (n) {
        if (n.nodeType === 1) return n.matches(SKIP) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP;
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    var chars = [], map = [], space = true, node;
    while ((node = walker.nextNode())) {
      var v = node.nodeValue;
      for (var i = 0; i < v.length; i++) {
        var ws = /\s/.test(v[i]);
        if (ws && space) continue;
        chars.push(ws ? " " : v[i]);
        map.push([node, i]);
        space = ws;
      }
    }
    return { text: chars.join(""), map: map };
  }

  function rangeAnchor(range) {
    var idx = textIndex(), from = -1, to = -1;
    for (var i = 0; i < idx.map.length; i++) {
      var node = idx.map[i][0], off = idx.map[i][1];
      if (range.comparePoint(node, off) === 0 && range.comparePoint(node, off + 1) === 0) {
        if (from < 0) from = i;
        to = i + 1;
      }
    }
    while (from >= 0 && from < to && idx.text[from] === " ") from++;
    while (to > from && idx.text[to - 1] === " ") to--;
    if (from < 0 || to - from < 2) return null;
    return {
      quote: idx.text.slice(from, to), pos: from,
      prefix: idx.text.slice(Math.max(0, from - 40), from), suffix: idx.text.slice(to, to + 40)
    };
  }

  function locate(idx, c) {
    var quote = (c.quote || "").replace(/\s+/g, " ").trim();
    if (!quote) return null;
    var prefix = c.prefix || "", suffix = c.suffix || "";
    var best = null, at = idx.text.indexOf(quote);
    while (at >= 0) {
      var score = 0, end = at + quote.length, i;
      for (i = 1; i <= prefix.length && idx.text[at - i] === prefix[prefix.length - i]; i++) score++;
      for (i = 0; i < suffix.length && idx.text[end + i] === suffix[i]; i++) score++;
      var dist = Math.abs(at - (c.pos || 0));
      if (!best || score > best.score || (score === best.score && dist < best.dist)) {
        best = { from: at, to: end, score: score, dist: dist };
      }
      at = idx.text.indexOf(quote, at + 1);
    }
    /* A short quote in entirely different surroundings is a coincidence, not a match. */
    if (best && quote.length < 12 && best.score < Math.min(3, prefix.length + suffix.length)) return null;
    return best;
  }

  function anchored(c) {
    if (c.element) {
      try { return document.querySelector(c.element); } catch (e) { return null; }
    }
    return null;
  }

  function mark(idx, hit, c, status) {
    var segments = [];
    for (var i = hit.from; i < hit.to; i++) {
      var last = segments[segments.length - 1], m = idx.map[i];
      if (last && last.node === m[0]) last.end = m[1] + 1;
      else segments.push({ node: m[0], start: m[1], end: m[1] + 1 });
    }
    return segments.filter(function (s) {
      return s.node.nodeValue.slice(s.start, s.end).trim();
    }).map(function (s) { s.id = c.id; s.status = status; return s; });
  }

  var anchorKey = null;
  function renderMarks() {
    if (FRAME) return;
    var items = drafts.map(function (d) { return [d, "draft"]; }).concat(
      visible().filter(function (c) { return c.status !== "done"; })
        .map(function (c) { return [c, c.status]; }));
    var key = JSON.stringify(items.map(function (x) { return [x[0].id, x[1], x[0].quote]; }));
    if (key === anchorKey) return;
    anchorKey = key;
    document.querySelectorAll("mark.rv-mark").forEach(function (m) {
      var parent = m.parentNode;
      m.replaceWith.apply(m, [].slice.call(m.childNodes));
      parent.normalize();
    });
    found = {};
    var idx = textIndex(), segments = [];
    items.forEach(function (x) {
      var c = x[0];
      if (c.element) { found[c.id] = !!anchored(c); return; }
      var hit = locate(idx, c);
      if (hit) { found[c.id] = true; segments = segments.concat(mark(idx, hit, c, x[1])); }
    });
    /* Cut every text node at all segment borders: overlapping comments share pieces. */
    var byNode = new Map();
    segments.forEach(function (s) {
      if (!byNode.has(s.node)) byNode.set(s.node, []);
      byNode.get(s.node).push(s);
    });
    byNode.forEach(function (list, node) {
      var cuts = {};
      list.forEach(function (s) { cuts[s.start] = cuts[s.end] = 1; });
      cuts = Object.keys(cuts).map(Number).sort(function (a, b) { return b - a; });
      for (var i = 0; i < cuts.length - 1; i++) {
        var end = cuts[i], start = cuts[i + 1];
        var own = list.filter(function (s) { return s.start <= start && s.end >= end; });
        if (!own.length) continue;
        var piece = node.splitText(start);
        if (piece.nodeValue.length > end - start) piece.splitText(end - start);
        var el = h("mark", { className: "rv-mark rv-" + own[own.length - 1].status });
        el.dataset.ids = own.map(function (s) { return s.id; }).join(" ");
        piece.replaceWith(el);
        el.append(piece);
      }
    });
    paintActive();
  }

  function marksOf(id) {
    return [].filter.call(document.querySelectorAll("mark.rv-mark"), function (m) {
      return m.dataset.ids.split(" ").indexOf(String(id)) >= 0;
    });
  }

  function paintActive() {
    document.querySelectorAll(".rv-active").forEach(function (m) { m.classList.remove("rv-active"); });
    if (active === null) return;
    marksOf(active).forEach(function (m) { m.classList.add("rv-active"); });
    var c = byId(active), node = c && anchored(c);
    if (node) node.classList.add("rv-active");
  }

  function byId(id) {
    return drafts.concat(state.comments).filter(function (c) { return String(c.id) === String(id); })[0];
  }

  function focusComment(id, from) {
    active = id;
    var c = byId(id);
    if (c && c.status === "done") showDone = true;
    render();
    paintActive();
    if (from === "text") {
      var card = ui.list.querySelector('[data-id="' + id + '"]');
      if (card) card.scrollIntoView({ block: "nearest" });
    } else {
      var target = marksOf(id)[0] || (c && anchored(c));
      if (!target) return;
      var slide = window.Reveal && Reveal.slide && target.closest(".slides section");
      if (slide) { var i = Reveal.getIndices(slide); Reveal.slide(i.h, i.v); }
      else target.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }

  /* ── Elements (images, charts, diagrams) ────────────────────── */

  var ELEMENTS = "img, canvas, .mermaid, svg, .card, .chart, [data-chart], [data-commentable]";

  function elementAnchor(node) {
    var path = [], n = node;
    while (n && n !== document.body) {
      var same = [].filter.call(n.parentNode.children, function (s) { return s.tagName === n.tagName; });
      path.unshift(n.tagName.toLowerCase() + ":nth-of-type(" + (same.indexOf(n) + 1) + ")");
      n = n.parentNode;
    }
    var heading = node.querySelector && node.querySelector("h1, h2, h3, h4, title");
    var label = node.getAttribute("alt") || node.getAttribute("aria-label") || node.title ||
      (heading && heading.textContent) || node.id ||
      (node.matches(".mermaid") ? "Mermaid" : node.tagName.toLowerCase());
    return { element: "body > " + path.join(" > "), element_label: String(label).trim().slice(0, 80) };
  }

  /* ── Floating button ────────────────────────────────────────── */

  function showFloat(anchor, rect) {
    pending = anchor;
    ui.float.hidden = false;
    var w = ui.float.offsetWidth, top = rect.top - 44;
    if (top < 8) top = Math.min(rect.bottom + 8, innerHeight - 48);
    ui.float.style.left = Math.max(8, Math.min(rect.left + rect.width / 2 - w / 2, innerWidth - w - 8)) + "px";
    ui.float.style.top = top + "px";
  }
  function hideFloat() { pending = null; ui.float.hidden = true; }

  function onSelect() {
    var sel = getSelection();
    if (!sel.rangeCount || sel.isCollapsed) { if (pending && pending.quote) hideFloat(); return; }
    var range = sel.getRangeAt(0);
    var anchor = rangeAnchor(range);
    if (anchor) showFloat(anchor, range.getBoundingClientRect());
  }

  function onPageClick(e) {
    if (e.target === ui.host) return;
    var m = e.target.closest("mark.rv-mark");
    if (m && getSelection().isCollapsed) {
      e.preventDefault();
      var ids = m.dataset.ids.split(" ");
      openPanel();
      focusComment(ids[(ids.indexOf(String(active)) + 1) % ids.length], "text");
      return;
    }
    if (!getSelection().isCollapsed) return;
    hideFloat();
    if (e.target.closest("a, button, input, textarea, select, #excalidraw-app")) return;
    var node = e.target.closest(".mermaid") || e.target.closest(ELEMENTS);
    if (node) showFloat(elementAnchor(node), node.getBoundingClientRect());
  }

  /* ── Actions ────────────────────────────────────────────────── */

  function isOpen() { return !ui.panel.hidden; }
  function openPanel() {
    ui.panel.hidden = false;
    ui.toggle.hidden = true;
    document.documentElement.classList.add("rv-open");
    store.set("sessionStorage", "rv-open", true);
    dispatchEvent(new Event("resize"));
  }
  function closePanel() {
    ui.panel.hidden = true;
    ui.toggle.hidden = false;
    document.documentElement.classList.remove("rv-open");
    store.set("sessionStorage", "rv-open", false);
    dispatchEvent(new Event("resize"));
    ui.toggle.focus();
  }

  function compose(anchor, existing) {
    if (composer && composer.text.trim() && !existing) commitComposer();
    composer = {
      anchor: anchor, kind: existing ? existing.kind : "change", text: existing ? existing.text : "",
      draftId: existing && existing.status === "draft" ? existing.id : null,
      commentId: existing && existing.status !== "draft" ? existing.id : null
    };
    hideFloat();
    openPanel();
    render();
    renderComposer();
    ui.composer.querySelector("textarea").focus();
  }

  /* Takes the text from the composer into the drafts; false if there was none. */
  function commitComposer() {
    if (!composer || !composer.text.trim()) return false;
    var c = composer;
    if (c.commentId) {
      act(api("PATCH", "/api/comments/" + c.commentId, { text: c.text, kind: c.kind })
        .then(function () { if (composer === c) closeComposer(); }));
      return true;
    }
    if (c.draftId) {
      drafts.forEach(function (d) { if (d.id === c.draftId) { d.text = c.text; d.kind = c.kind; } });
    } else {
      drafts.push(Object.assign({}, c.anchor, {
        id: "d" + Date.now() + Math.random().toString(36).slice(2, 6), status: "draft",
        kind: c.kind, text: c.text.trim(), revision: PAGE_REV
      }));
    }
    saveDrafts();
    closeComposer();
    return true;
  }
  function closeComposer() { composer = null; renderComposer(); render(); }

  function act(promise) {
    return promise.then(refresh, function (err) { toast(t("failed") + err.message); });
  }

  var sending = false;
  function sendDrafts() {
    if (composer && !composer.commentId) commitComposer();
    if (!drafts.length || sending) return;
    sending = true;
    var batch = drafts.slice();
    render();
    act(api("POST", "/api/feedback", { filename: FILE, author: author(), comments: batch })
      .then(function () {
        drafts = drafts.filter(function (d) { return batch.indexOf(d) < 0; });
        saveDrafts();
      })).then(function () { sending = false; render(); });
  }

  function remove(c) {
    if (flushDelete) flushDelete();
    var wasDraft = c.status === "draft", timer;
    if (wasDraft) { drafts = drafts.filter(function (d) { return d !== c; }); saveDrafts(); }
    else hiddenIds[c.id] = true;
    function finish() {
      clearTimeout(timer);
      flushDelete = null;
      ui.toast.hidden = true;
      if (wasDraft) return;
      fetch("/api/comments/" + c.id, { method: "DELETE", keepalive: true }).then(function (r) {
        if (!r.ok) throw new Error(r.status);
      }).catch(function (err) {
        delete hiddenIds[c.id];
        render();
        toast(t("failed") + err.message);
      });
    }
    flushDelete = finish;
    timer = setTimeout(finish, 6000);
    render();
    toast(t("deleted"), t("undo"), function () {
      clearTimeout(timer);
      flushDelete = null;
      if (wasDraft) { drafts.push(c); saveDrafts(); } else delete hiddenIds[c.id];
      render();
    });
  }

  var toastTimer;
  function toast(text, label, action) {
    clearTimeout(toastTimer);
    ui.toast.replaceChildren(text);
    if (label) ui.toast.append(h("button", { onclick: function () { ui.toast.hidden = true; action(); } }, label));
    ui.toast.hidden = false;
    toastTimer = setTimeout(function () { ui.toast.hidden = true; }, 6000);
  }

  function copyPrompt(e) {
    var button = e.currentTarget, text = t("prompt", { f: FILE });
    function ok() { button.textContent = t("copied"); }
    function fallback() {           /* clipboard API needs HTTPS or localhost */
      var area = h("textarea", { value: text });
      document.body.append(area);
      area.select();
      var done = document.execCommand("copy");
      area.remove();
      if (done) ok(); else toast(text);
    }
    if (navigator.clipboard) navigator.clipboard.writeText(text).then(ok, fallback);
    else fallback();
  }

  /* ── Rendering ──────────────────────────────────────────────── */

  function visible() { return state.comments.filter(function (c) { return !hiddenIds[c.id]; }); }

  function where(c) {
    if (c.element) return t("element") + ": " + c.element_label;
    if (c.excal_id) {
      var obj = (window.__EXCAL_OBJECTS__ || []).filter(function (o) { return o.id === c.excal_id; })[0];
      return obj ? obj.label : t("element");
    }
    if (c.quote) return "„" + c.quote + "“";
    return t("whole");
  }

  function message(m) {
    var agent = m.role === "agent";
    var who = agent ? (m.author || "Agent") : (!m.author || m.author === "Anonym" ? t("you") : m.author);
    return h("div", { className: "msg" + (agent ? " agent" : "") },
      h("div", { className: "meta" }, h("b", {}, who), " ", (m.created || "").slice(0, 16).replace("T", " ")),
      h("div", { className: "text" }, m.text));
  }

  function card(c) {
    var draft = c.status === "draft", quiet = { type: "button", className: "quiet" };
    function btn(label, fn, cls) {
      return h("button", Object.assign({}, quiet, {
        className: "quiet " + (cls || ""), onclick: function (e) { e.stopPropagation(); fn(); }
      }), label);
    }
    function setStatus(s) { return function () { act(api("PATCH", "/api/comments/" + c.id, { status: s })); }; }
    var actions = h("div", { className: "actions" });
    if (!draft && c.status !== "done") {
      actions.append(btn(t("reply"), function () {
        reply = { id: c.id, text: "" };
        render();
        ui.list.querySelector(".reply textarea").focus();
      }), btn(t("resolve"), setStatus("done")));
    }
    if (c.status === "done") actions.append(btn(t("reopen"), setStatus("open")));
    if (draft || (c.status === "open" && c.role !== "agent" && !c.replies.length)) {
      actions.append(btn(t("edit"), function () { compose(c, c); }));
    }
    actions.append(btn(t("del"), function () { remove(c); }, "danger"));

    var node = h("article", {
      className: "card s-" + c.status + (String(active) === String(c.id) ? " active" : ""), tabIndex: 0,
      onclick: function (e) {
        if (!e.target.closest("button, textarea") && String(ui.root.getSelection ? ui.root.getSelection() : "") === "") {
          focusComment(c.id, "panel");
        }
      },
      onkeydown: function (e) { if (e.key === "Enter" && e.target === node) focusComment(c.id, "panel"); }
    },
      h("div", { className: "top" },
        h("span", { className: "status" }, h("i", { "aria-hidden": "true" }, ICON[c.status]), " ", t(c.status)),
        h("span", { className: "kind" }, t(c.kind)),
        c.card_ref !== undefined && h("span", { className: "kind" }, t("card") + " " + (c.card_ref + 1))),
      h("div", { className: "quote" }, where(c)),
      draft ? h("div", { className: "text" }, c.text) : message(c),
      (c.replies || []).map(message),
      actions);
    node.dataset.id = c.id;
    if (reply && reply.id === c.id) {
      var area = h("textarea", {
        rows: 2, value: reply.text, placeholder: t("replyPh"), "aria-label": t("reply"),
        oninput: function () { reply.text = area.value; },
        onkeydown: submitKey(sendReply, function () { reply = null; render(); })
      });
      node.append(h("div", { className: "reply" }, area, h("div", { className: "row" },
        btn(t("cancel"), function () { reply = null; render(); }),
        h("button", { type: "button", className: "primary", onclick: sendReply }, t("sendReply")))));
    }
    function sendReply() {
      if (!reply || !reply.text.trim()) return;
      act(api("POST", "/api/comments/" + c.id + "/replies", { text: reply.text, author: author() })
        .then(function () { reply = null; }));
    }
    return node;
  }

  function submitKey(submit, cancel) {
    return function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); submit(); }
      else if (e.key === "Escape") { e.stopPropagation(); cancel(); }
    };
  }

  function renderComposer() {
    var c = composer;
    ui.composer.hidden = !c;
    if (!c) { ui.composer.replaceChildren(); return; }
    var area = h("textarea", {
      rows: 3, value: c.text, placeholder: t("placeholder"), "aria-label": t("comment"),
      oninput: function () { c.text = area.value; renderFooter(); },
      onkeydown: submitKey(commitComposer, closeComposer)
    });
    var kinds = ["change", "question"].map(function (k) {
      return h("label", {}, h("input", {
        type: "radio", name: "kind", checked: c.kind === k, onchange: function () { c.kind = k; }
      }), h("span", {}, t(k)));
    });
    var objects = window.__EXCAL_OBJECTS__ || [], picker = null;
    if (objects.length && !c.draftId && !c.commentId) {
      picker = h("select", {
        "aria-label": t("object"),
        onchange: function () { c.anchor = picker.value ? { excal_id: picker.value } : {}; }
      }, h("option", { value: "" }, t("object")),
        objects.map(function (o) { return h("option", { value: o.id }, o.label); }));
      picker.value = c.anchor.excal_id || "";
    }
    var name = h("input", {
      type: "text", maxLength: 60, value: author(), placeholder: t("name"), "aria-label": t("name"),
      oninput: function () { store.set("localStorage", "rv-author", name.value.trim()); }
    });
    ui.composer.replaceChildren(
      h("div", { className: "quote" }, where(c.anchor)), picker || "",
      h("div", { className: "kinds", role: "radiogroup", "aria-label": t("kind") }, kinds),
      area, name,
      h("div", { className: "row" },
        h("button", { type: "button", className: "quiet", onclick: closeComposer }, t("cancel")),
        h("button", { type: "button", className: "primary", title: "Ctrl/⌘ + Enter", onclick: commitComposer },
          c.draftId || c.commentId ? t("save") : t("add"))));
  }

  function renderFooter() {
    var writing = composer && !composer.commentId && !composer.draftId && composer.text.trim() ? 1 : 0;
    var n = drafts.length + writing;
    var isApproved = state.approved && state.approved.revision === PAGE_REV && state.revision === PAGE_REV;
    var kids = [h("button", { type: "button", className: "quiet", onclick: function () { compose({}); } }, "+ " + t("addWhole"))];
    if (n) {
      kids.push(h("button", { type: "button", className: "primary send", disabled: sending, onclick: sendDrafts },
        n === 1 ? t("send1") : t("sendN", { n: n })));
    } else if (isApproved) {
      kids.push(h("span", { className: "approved" }, "✓ " + t("approved", { n: state.approved.revision })));
    } else if (state.revision === PAGE_REV) {
      kids.push(h("button", {
        type: "button", className: "secondary", onclick: function () {
          act(api("POST", "/api/reports/" + encodeURIComponent(FILE) + "/approve",
            { revision: PAGE_REV, author: author() }));
        }
      }, "✓ " + t("approve")));
    }
    ui.footer.replaceChildren.apply(ui.footer, kids);
  }

  function renderPresence() {
    var list = visible(), key = "idle";
    if (!online) key = "offline";
    else if (!state.exists) key = "gone";
    else if (state.agent_waiting) key = "waiting";
    else if (list.some(function (c) { return c.status === "in_progress"; })) key = "working";
    else if (list.some(function (c) { return c.status === "open"; })) key = "away";
    if (ui.presence.dataset.key === key) return;
    ui.presence.dataset.key = key;
    ui.presence.replaceChildren(h("i", { "aria-hidden": "true" }), h("span", {}, t(key)),
      key === "away" ? h("button", { type: "button", className: "quiet", onclick: copyPrompt }, t("copy")) : "");
  }

  function render() {
    renderMarks();
    var all = visible();
    var focused = ui.root.activeElement, inReply = focused && focused.closest(".reply");
    var caret = inReply && focused.tagName === "TEXTAREA" ? [focused.selectionStart, focused.selectionEnd] : null;
    var top = ui.list.scrollTop, kids = [];
    function isLost(c) { return !FRAME && (c.element || (c.quote && c.quote.indexOf("[Element: ") !== 0)) && !found[c.id]; }
    function section(title, items) {
      if (items.length) kids.push(h("h3", {}, title + " · " + items.length), items.map(card));
    }
    var openItems = all.filter(function (c) { return c.status !== "done"; });
    var done = all.filter(function (c) { return c.status === "done"; });
    section(t("drafts"), drafts);
    section(t("open"), openItems.filter(function (c) { return !isLost(c); }));
    section(t("lost"), openItems.filter(isLost));
    if (done.length) {
      var box = h("details", { open: showDone }, h("summary", {}, t("done") + " · " + done.length), done.map(card));
      box.addEventListener("toggle", function () { showDone = box.open; });
      kids.push(box);
    }
    if (!kids.length && !composer) {
      kids.push(h("div", { className: "empty" }, h("b", {}, t("empty")), h("p", {}, t(FRAME ? "emptyFrame" : "emptyHint"))));
    }
    ui.list.replaceChildren.apply(ui.list, [].concat.apply([], kids));
    ui.list.scrollTop = top;
    if (caret) {
      var area = ui.list.querySelector(".reply textarea");
      if (area) { area.focus(); area.setSelectionRange(caret[0], caret[1]); }
    }

    ui.badge.textContent = openItems.length + drafts.length || "";
    ui.toggle.classList.toggle("attention", openItems.some(function (c) { return c.status === "needs_input"; }));
    renderFooter();
    renderPresence();
    var newer = state.revision > PAGE_REV;
    ui.banner.hidden = !newer;
    if (newer && ui.banner.dataset.rev !== String(state.revision)) {
      ui.banner.dataset.rev = state.revision;
      ui.banner.replaceChildren(h("b", {}, t("newVersion", { n: state.revision })),
        h("a", { href: "/diff/" + encodeURIComponent(FILE) + "?from=" + PAGE_REV + "&to=" + state.revision }, t("diff")),
        h("button", { type: "button", className: "primary", onclick: function () { location.reload(); } }, t("reload")));
    }
  }

  /* ── Live state ─────────────────────────────────────────────── */

  function apply(next) { online = true; state = next; render(); }
  function refresh() { return api("GET", STATE_URL).then(apply, function () { /* poll() reports it */ }); }

  function poll() {
    if (document.hidden) {           /* browsers allow only ~6 connections per host */
      document.addEventListener("visibilitychange", poll, { once: true });
      return;
    }
    var abort = new AbortController();
    function onHide() { if (document.hidden) abort.abort(); }
    document.addEventListener("visibilitychange", onHide);
    fetch(STATE_URL + "?wait=25&since=" + encodeURIComponent(state.token || ""), { signal: abort.signal })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (next) {
        if (next.token !== state.token || !online) apply(next);
        return 0;
      })
      .catch(function () {
        if (abort.signal.aborted) return 0;
        online = false;
        renderPresence();
        return 3000;
      })
      .then(function (delay) {
        document.removeEventListener("visibilitychange", onHide);
        setTimeout(poll, delay);
      });
  }

  /* ── Setup ──────────────────────────────────────────────────── */

  var PAGE_CSS =
    "mark.rv-mark{color:inherit;background:rgba(245,180,0,.28);border-bottom:2px solid #d99a00;cursor:pointer;padding:0}" +
    "mark.rv-draft{background:rgba(120,120,140,.18);border-bottom-style:dashed;border-color:#8a8a99}" +
    "mark.rv-in_progress{background:rgba(37,99,235,.18);border-color:#2563eb}" +
    "mark.rv-needs_input{background:rgba(192,38,211,.18);border-color:#c026d3}" +
    "mark.rv-mark.rv-active{background:rgba(245,180,0,.6)}" +
    ".rv-active:not(mark){outline:3px solid #2563eb;outline-offset:3px}" +
    "@media (min-width:1100px){html.rv-open{margin-right:380px}}";

  function init() {
    document.head.append(h("style", {}, PAGE_CSS));
    ui.host = h("div", { id: "rv-comments" });
    ui.root = ui.host.attachShadow({ mode: "open" });
    var theme = document.documentElement.dataset.theme ||
      (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
    ui.float = h("button", {
      type: "button", className: "float primary", hidden: true,
      onmousedown: function (e) { e.preventDefault(); },   /* keep the selection */
      onclick: function () { if (pending) { var a = pending; getSelection().removeAllRanges(); compose(a); } }
    }, "💬 " + t("comment"));
    ui.badge = h("span", { className: "badge" });
    ui.toggle = h("button", {
      type: "button", className: "toggle", title: t("comments"), "aria-label": t("comments"),
      onclick: function () { openPanel(); ui.close.focus(); }
    }, "💬", ui.badge);
    ui.close = h("button", { type: "button", className: "quiet close", "aria-label": t("close"), onclick: closePanel }, "✕");
    ui.presence = h("div", { className: "presence", role: "status" });
    ui.banner = h("div", { className: "banner", role: "status", hidden: true });
    ui.list = h("div", { className: "list" });
    ui.composer = h("div", { className: "composer", hidden: true });
    ui.footer = h("footer", {});
    ui.toast = h("div", { className: "toast", role: "status", hidden: true });
    ui.panel = h("aside", { className: "panel", hidden: true, "aria-label": t("comments") },
      h("header", {}, h("h2", {}, t("comments")), ui.close),
      ui.presence, ui.banner, ui.list, ui.composer, ui.footer);
    var box = h("div", { className: "rv", lang: LANG, hidden: true }, ui.float, ui.toggle, ui.panel, ui.toast);
    box.dataset.theme = theme;
    var css = h("link", { rel: "stylesheet", href: "/static/css/comments.css" });
    css.addEventListener("load", function () { box.hidden = false; });
    ui.root.append(css, box);
    /* Page shortcuts (Reveal, Excalidraw) must not see typing in the sidebar. */
    ["keydown", "keyup", "keypress", "copy", "cut", "paste"].forEach(function (type) {
      ui.host.addEventListener(type, function (e) {
        if (type === "keydown" && e.key === "Escape" && isOpen()) closePanel();
        e.stopPropagation();
      });
    });
    document.body.append(ui.host);

    if (!FRAME) {
      document.addEventListener("click", onPageClick);
      var timer;
      document.addEventListener("selectionchange", function () {
        clearTimeout(timer);
        timer = setTimeout(onSelect, 250);
      });
      addEventListener("scroll", function () { if (pending && !pending.quote) hideFloat(); else if (pending) onSelect(); },
        { passive: true, capture: true });
    }
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") hideFloat(); });
    addEventListener("pagehide", function () { if (flushDelete) flushDelete(); });
    if (store.get("sessionStorage", "rv-open", false)) openPanel();
    render();
    poll();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
