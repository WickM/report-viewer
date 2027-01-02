/* Renders formulas and Mermaid diagrams in Markdown reports (local libraries). */
document.addEventListener("DOMContentLoaded", function () {
  if (typeof katex !== "undefined") {
    document.querySelectorAll(".katex-inline[data-tex], .katex-block[data-tex]").forEach(function (el) {
      if (el.closest("pre, code")) return;
      katex.render(el.dataset.tex, el, {
        displayMode: el.classList.contains("katex-block"), throwOnError: false
      });
    });
  }
  if (typeof mermaid !== "undefined") {
    mermaid.initialize({ startOnLoad: true, theme: "neutral", securityLevel: "strict" });
  }
});
