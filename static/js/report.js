/* Renders formulas and Mermaid diagrams (local libraries).
 * Runs on Markdown reports and, through rvRender, on the editor preview. */
(function () {
  "use strict";

  function formulas(root) {
    if (typeof katex === "undefined") return;
    root.querySelectorAll(".katex-inline[data-tex], .katex-block[data-tex]").forEach(function (el) {
      if (el.closest("pre, code")) return;
      katex.render(el.dataset.tex, el, {
        displayMode: el.classList.contains("katex-block"), throwOnError: false
      });
    });
  }

  function setup(startOnLoad) {
    if (typeof mermaid === "undefined") return;
    mermaid.initialize({ startOnLoad: startOnLoad, theme: "neutral", securityLevel: "strict" });
  }

  /* Diagrams already drawn for the preview, by source, so typing does not redraw them. */
  var drawn = {};
  window.rvRender = function (root) {
    formulas(root);
    if (typeof mermaid === "undefined") return;
    root.querySelectorAll(".mermaid").forEach(function (el) {
      var source = el.textContent;
      if (drawn[source]) {
        el.innerHTML = drawn[source];
        return;
      }
      mermaid.run({ nodes: [el] }).then(function () { drawn[source] = el.innerHTML; }, function () {
        el.textContent = source;            /* unfinished diagram: show its source */
        el.classList.add("mermaid-error");
      });
    });
  };

  document.addEventListener("DOMContentLoaded", function () {
    var editor = document.body.classList.contains("editor");
    setup(!editor);
    if (!editor) formulas(document);
  });
})();
