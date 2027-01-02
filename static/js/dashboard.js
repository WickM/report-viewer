/* Report-Viewer dashboard: click opens a report, long press or right-click opens its menu */
(function () {
  "use strict";


  var ctx = null;
  var pressTimer = null;
  var longPressed = false;
  var startX = 0, startY = 0;

  function buildContext() {
    var menu = document.createElement("div");
    menu.id = "ctx-menu";
    menu.className = "ctx-menu";
    menu.hidden = true;
    menu.innerHTML =
      '<button data-act="view">📄 View</button>' +
      '<button data-act="edit">✎ Edit</button>' +
      '<button data-act="toggle-comments">💬 Comments on/off</button>' +
      '<button data-act="download">⬇️ Download</button>' +
      '<button data-act="delete" class="danger">🗑️ Delete</button>';
    document.body.appendChild(menu);
    return menu;
  }

  function showContext(x, y, filename) {
    if (!ctx) ctx = buildContext();
    ctx.dataset.filename = filename;
    var card = document.querySelector('.card[data-filename="' + CSS.escape(filename) + '"]');
    ctx.querySelector('[data-act="edit"]').hidden = !card || card.dataset.editable !== "1";
    ctx.hidden = false;
    var w = ctx.offsetWidth, h = ctx.offsetHeight;
    ctx.style.left = Math.min(x, window.innerWidth - w - 8) + "px";
    ctx.style.top = Math.min(y, window.innerHeight - h - 8) + "px";
  }

  function hideContext() {
    if (ctx) ctx.hidden = true;
  }

  function onContextAction(act, filename) {
    hideContext();
    if (act === "view") {
      window.location.href = "/view/" + encodeURIComponent(filename);
    } else if (act === "edit") {
      window.location.href = "/edit/" + encodeURIComponent(filename);
    } else if (act === "toggle-comments") {
      fetch("/api/reports/" + encodeURIComponent(filename))
        .then(function (r) { return r.json(); })
        .then(function (meta) {
          var current = meta.comments_enabled !== false;
          var enabled = !current;
          return fetch("/api/reports/" + encodeURIComponent(filename) + "/comments", {
            method: "PUT",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({ enabled: enabled })
          });
        }).then(function () {
          location.replace("/");
        }).catch(function (err) {
          alert("Error: " + err);
        });
    } else if (act === "download") {
      var a = document.createElement("a");
      a.href = "/raw/" + encodeURIComponent(filename);
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
    } else if (act === "delete") {
      if (!confirm("Delete report: " + filename + "?")) return;
      fetch("/api/reports/" + encodeURIComponent(filename), { method: "DELETE" })
        .then(function () { location.reload(); });
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    /* Context menu */
    ctx = buildContext();
    ctx.addEventListener("click", function (e) {
      var btn = e.target.closest("button[data-act]");
      if (!btn) return;
      onContextAction(btn.dataset.act, ctx.dataset.filename);
    });

    /* Cards */
    document.querySelectorAll(".card[data-filename]").forEach(function (card) {
      var filename = card.dataset.filename;

      /* Click opens the report */
      card.addEventListener("click", function (e) {
        /* Not from the menu */
        if (e.target.closest("#ctx-menu, .card-open-badge")) return;
        /* Ignore the click that ends a long press */
        if (longPressed) { longPressed = false; return; }
        window.location.href = "/view/" + encodeURIComponent(filename);
      });

      /* Right-click */
      card.addEventListener("contextmenu", function (e) {
        e.preventDefault();
        showContext(e.clientX, e.clientY, filename);
      });

      /* Long press, mouse */
      card.addEventListener("mousedown", function (e) {
        if (e.button !== 0) return;
        if (e.target.closest("#ctx-menu")) return;
        longPressed = false;
        pressTimer = setTimeout(function () {
          longPressed = true;
          showContext(e.clientX, e.clientY, filename);
        }, 500);
      });
      card.addEventListener("mouseup", function () { clearTimeout(pressTimer); });
      card.addEventListener("mouseleave", function () { clearTimeout(pressTimer); });

      /* Long press, touch */
      card.addEventListener("touchstart", function (e) {
        if (e.touches.length !== 1) return;
        var t = e.touches[0];
        startX = t.clientX; startY = t.clientY;
        longPressed = false;
        pressTimer = setTimeout(function () {
          longPressed = true;
          showContext(startX, startY, filename);
        }, 500);
      }, { passive: true });

      card.addEventListener("touchend", function () { clearTimeout(pressTimer); });
      card.addEventListener("touchmove", function (e) {
        if (e.touches.length !== 1) return;
        var t = e.touches[0];
        if (Math.abs(t.clientX - startX) > 10 || Math.abs(t.clientY - startY) > 10) {
          clearTimeout(pressTimer);
        }
      }, { passive: true });
      card.addEventListener("touchcancel", function () { clearTimeout(pressTimer); });

      /* ⋮ button */
      var actBtn = card.querySelector(".card-actions");
      if (actBtn) actBtn.addEventListener("click", function (e) {
        e.stopPropagation();
        var r = actBtn.getBoundingClientRect();
        showContext(r.left, r.bottom + 4, filename);
      });
    });

    /* Relative times, refreshed every minute */
    function relTime(ts) {
      var t = new Date(ts).getTime();
      if (isNaN(t)) return "";
      var s = Math.floor((Date.now() - t) / 1000);
      if (s < 60) return "just now";
      var m = Math.floor(s / 60);
      if (m < 60) return m + " min ago";
      var h = Math.floor(m / 60);
      if (h < 24) return h + " h ago";
      var d = Math.floor(h / 24);
      return d + " d ago";
    }
    function refreshTimes() {
      document.querySelectorAll(".card-when[data-mtime]").forEach(function (el) {
        el.textContent = relTime(el.dataset.mtime) || el.textContent;
        el.title = el.dataset.mtime;
      });
    }
    refreshTimes();
    setInterval(refreshTimes, 60000);

    /* Search, filter, sort */
    var grid = document.querySelector(".reports-grid");
    var searchEl = document.getElementById("tb-search");
    var filterEl = document.getElementById("tb-filter");
    var sortEl = document.getElementById("tb-sort");
    function applyToolbar() {
      if (!grid) return;
      var q = (searchEl && searchEl.value || "").toLowerCase();
      var fmt = filterEl ? filterEl.value : "alle";
      var sort = sortEl ? sortEl.value : "neueste";
      var cards = Array.prototype.slice.call(grid.querySelectorAll(".card[data-filename]"));
      cards.forEach(function (c) {
        var okFmt = fmt === "alle" || c.dataset.format === fmt;
        var okQ = !q || (c.dataset.title || "").toLowerCase().indexOf(q) !== -1
                     || (c.dataset.filename || "").toLowerCase().indexOf(q) !== -1;
        c.style.display = (okFmt && okQ) ? "" : "none";
      });
      cards.sort(function (a, b) {
        if (sort === "name") return (a.dataset.title || "").localeCompare(b.dataset.title || "");
        return (b.dataset.mtime || "").localeCompare(a.dataset.mtime || "");
      });
      cards.forEach(function (c) { grid.appendChild(c); });
    }
    if (searchEl) searchEl.addEventListener("input", applyToolbar);
    if (filterEl) filterEl.addEventListener("change", applyToolbar);
    if (sortEl) sortEl.addEventListener("change", applyToolbar);
    applyToolbar();

    /* Click outside closes the menu */
    document.addEventListener("click", function (e) {
      if (ctx && !ctx.hidden && !ctx.contains(e.target)) hideContext();
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") hideContext();
    });
  });
})();
