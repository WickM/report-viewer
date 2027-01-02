/* Browser test. Needs playwright-core and Chromium:
 *   PYTHON=<venv python> PLAYWRIGHT=<path to playwright-core> CHROMIUM=<binary> node tests/e2e.cjs */
const { spawn, execFile } = require("child_process");
const fs = require("fs"), os = require("os"), path = require("path"), assert = require("assert");
const engine = process.env.BROWSER || "chromium";       /* or firefox, webkit */
const browserType = require(process.env.PLAYWRIGHT || "playwright-core")[engine];
const root = path.join(__dirname, ".."), port = 8798, base = `http://localhost:${port}`;
const dir = fs.mkdtempSync(path.join(os.tmpdir(), "rv-e2e-")), shots = process.env.SHOTS;
const env = { ...process.env, REPORT_VIEWER_DATA_DIR: dir, REPORT_VIEWER_RESULTS_DIR: dir + "/results",
  REPORT_VIEWER_PORT: port, REPORT_VIEWER_HOST: "127.0.0.1", PYTHONDONTWRITEBYTECODE: "1" };
const call = async (method, url, body) => {
  const r = await fetch(base + url, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
  return r.json();
};
const publish = (filename, content, format = "md", extra) => call("POST", "/api/publish", { title: "Demo", filename, content, format, ...extra });
const wait = (file, cursor = 0, max = 15) => new Promise((ok) => execFile(root + "/scripts/wait-feedback.sh",
  [file, String(cursor), String(max)], { env }, (err, out) => ok({ code: err ? err.code : 0, data: out && JSON.parse(out) })));
const MD = "# Quartal\n\nDer Umsatz stieg um **12 %** im [letzten](http://x.y) Quartal. Formel $x^2$ hier.\n\nGleicher Satz.\n\nMitte.\n\nGleicher Satz.\n\n```mermaid\ngraph TD; A-->B\n```\n";

(async () => {
  if (await call("GET", "/api/health").catch(() => null)) throw new Error(`port ${port} is in use, stop the old test server`);
  const server = spawn(process.env.PYTHON || "python3", [root + "/app.py"], { env, stdio: "ignore" });
  let browser, failed = 0;
  try {
    for (let i = 0; i < 40; i++) { try { await call("GET", "/api/health"); break; } catch { await new Promise((r) => setTimeout(r, 250)); } }
    browser = await browserType.launch(engine === "chromium" ? { executablePath: process.env.CHROMIUM, args: ["--no-sandbox"] } : {});
    const errors = [];
    const open = async (file, opts = {}) => {
      const ctx = await browser.newContext({ viewport: { width: 1360, height: 850 }, ...opts });
      const page = await ctx.newPage();
      page.on("pageerror", (e) => errors.push(file + ": " + e.message));
      await page.goto(`${base}/view/${file}`);
      await page.locator("#rv-comments .toggle").waitFor();
      return page;
    };
    const select = (page, from, to, nth = 0) => page.evaluate(([from, to, nth]) => {
      const find = (s, n) => { const w = document.createTreeWalker(document.body, 4); let x; while ((x = w.nextNode())) { const i = x.nodeValue.indexOf(s); if (i >= 0 && !n--) return [x, i]; } };
      const a = find(from, nth), b = find(to, nth), r = document.createRange();
      r.setStart(a[0], a[1]); r.setEnd(b[0], b[1] + to.length);
      getSelection().removeAllRanges(); getSelection().addRange(r);
    }, [from, to, nth]);
    const write = async (page, text) => { await page.locator(".float").click(); await page.locator(".composer textarea").fill(text); await page.getByRole("button", { name: "Add" }).click(); };
    const shot = (page, name) => shots && page.screenshot({ path: `${shots}/${name}.png` });
    const only = process.env.ONLY && new RegExp(process.env.ONLY);
    const test = async (name, fn) => { if (only && !only.test(name)) return; try { await fn(); console.log("ok   " + name); } catch (e) { failed++; console.log("FAIL " + name + "\n     " + String(e.message).split("\n").slice(0, 6).join("\n     ")); }
      for (const c of browser.contexts()) if (c !== page.context()) await c.close(); };   /* saves memory */

    await publish("a.html", MD);
    const page = await open("a.html");
    await test("formulas and mermaid render", async () => {
      await page.locator(".katex-inline .katex").waitFor();
      await page.locator(".mermaid svg").waitFor();
    });
    await test("mark across bold text and link", async () => {
      await select(page, "Umsatz", "letzten");
      await write(page, "Woher kommt die Zahl?");
      assert.equal(await page.evaluate(() => [...document.querySelectorAll("mark")].map((m) => m.textContent).join("")), "Umsatz stieg um 12 % im letzten");
    });
    await test("second of two equal sentences is marked", async () => {
      await select(page, "Gleicher Satz", "Gleicher Satz", 1);
      await write(page, "Kürzen");
      assert.equal(await page.evaluate(() => [...document.querySelectorAll("p")].findIndex((p) => p.querySelector("mark.rv-draft") && p.textContent === "Gleicher Satz.")), 3);
    });
    await test("diagram can be commented", async () => {
      await page.locator(".mermaid").click();
      await write(page, "Mehr Farbe");
      await page.getByText("Element: Mermaid").first().waitFor();
    });
    await test("drafts survive reload, delete has undo", async () => {
      await page.reload();
      await page.getByText("Drafts · 3").waitFor();
      await page.locator(".card", { hasText: "Mehr Farbe" }).getByText("Delete").click();
      await page.getByText("Drafts · 2").waitFor();
      await page.getByText("Undo").click();
      await page.getByText("Drafts · 3").waitFor();
      await page.locator(".card", { hasText: "Mehr Farbe" }).getByText("Delete").click();
    });
    let got;
    await test("waiting agent receives the batch", async () => {
      const waiting = wait("a.html");
      await page.getByText("Agent is waiting for your feedback").waitFor();
      await shot(page, "1-drafts");
      await page.getByText("Send 2 comments to agent").click();
      got = await waiting;
      assert.equal(got.code, 0);
      assert.equal(got.data.comments.length, 2);
      assert.equal(got.data.comments[0].quote, "Umsatz stieg um 12 % im letzten");
    });
    await test("agent answer appears live, typed reply survives updates", async () => {
      const [q, c] = got.data.comments;
      await call("PATCH", `/api/comments/${c.id}`, { status: "in_progress" });
      await page.locator(".card .status", { hasText: "In progress" }).waitFor();
      await call("POST", `/api/comments/${q.id}/replies`, { text: "Aus Quelle X. Verlinken?", status: "needs_input" });
      const card = page.locator(".card", { hasText: "Aus Quelle X" });
      await card.getByText("Needs input").waitFor();
      await card.getByText("Reply").click();
      await page.keyboard.type("Ja ");
      await call("POST", `/api/comments/${c.id}/replies`, { text: "Mache ich", role: "agent" });
      await page.getByText("Mache ich").waitFor();
      await page.keyboard.type("bitte");
      await shot(page, "2-thread");
      const waiting = wait("a.html", got.data.cursor);
      await page.getByText("Send reply").click();
      const next = await waiting;
      assert.equal(next.data.comments.length, 1);
      assert.equal(next.data.comments[0].replies[1].text, "Ja bitte");
    });
    await test("new version: banner, diff, resolved and lost comments", async () => {
      const [q, c] = got.data.comments;
      await publish("a.html", MD.replace("stieg um **12 %**", "wuchs um **13 %**"), "md", { resolve: [c.id] });
      await page.getByText("New version 2").waitFor();
      await shot(page, "3-new-version");
      await page.getByRole("button", { name: "Reload" }).click();
      await page.getByText("Passage no longer found · 1").waitFor();
      await page.getByText("Done · 1").waitFor();
      await page.goto(`${base}/diff/a.html`);
      assert.match(await page.locator(".d-body").innerText(), /13/);
      await shot(page, "4-diff");
      await call("PATCH", `/api/comments/${q.id}`, { status: "done" });
    });
    await test("approval reaches the agent, close button works", async () => {
      await page.goto(`${base}/view/a.html`);
      
      await page.getByRole("button", { name: "Approve" }).click();
      await page.getByText("Version 2 approved").waitFor();
      assert.equal((await wait("a.html", got.data.cursor)).data.approved, true);
      await page.getByRole("button", { name: "Close" }).click();
      assert.equal(await page.locator(".panel").isVisible(), false);
    });
    await test("wait script times out with exit code 2", async () => {
      await publish("t.html", "x");
      assert.equal((await wait("t.html", 0, 2)).code, 2);
    });
    await test("scripted HTML report: sandboxed, commented as a whole", async () => {
      await publish("s.html", "<html><body><h1>Dash</h1><script>document.title='x'</script></body></html>", "html");
      const p = await open("s.html");
      await p.locator(".toggle").click();
      await p.getByText("+ On the whole report").click();
      await p.locator(".composer textarea").fill("Gut");
      await p.getByText("Send 1 comment to agent").click();
      await p.getByText("Open · 1").waitFor();
      await p.getByText("Let your agent know").waitFor();
      await shot(p, "5-sandbox");
    });
    await test("approval with an open comment asks first", async () => {
      const p = await open("s.html");
      await p.locator(".toggle").click();
      await p.getByText("Open · 1").waitFor();
      await p.getByRole("button", { name: "Approve" }).click();
      await p.getByText("1 comment is still open.").waitFor();
      await shot(p, "13-approve");
      assert.equal((await call("GET", "/api/reports/s.html/state")).approved, null);
      await p.getByText("Approve anyway").click();
      await p.getByText("Version 1 approved").waitFor();
    });
    await test("agent question: dashboard link and sidebar opens", async () => {
      await publish("g.html", "Some text $x$");
      await call("POST", "/api/comments", { filename: "g.html", role: "agent", author: "Bot", status: "needs_input", quote: "Some text", text: "Really?" });
      const p = await open("t.html");
      const missing = [];
      p.on("response", (r) => r.status() >= 400 && missing.push(r.url()));
      await p.goto(base + "/");
      await p.locator('.card[data-filename="g.html"] .card-open-badge').click();
      await p.waitForURL("**/view/g.html#comments");
      await p.getByText("Really?").waitFor();
      await p.waitForTimeout(500);
      assert.deepEqual(missing.filter((u) => !u.endsWith("favicon.ico")), []);
      const q = await (await browser.newContext({ viewport: { width: 1360, height: 850 } })).newPage();
      await q.goto(base + "/view/g.html");
      await q.getByText("Really?").waitFor();
      await q.getByRole("button", { name: "Close" }).click();
      await q.reload();
      await q.waitForTimeout(700);
      assert.equal(await q.locator(".panel").isVisible(), false);
    });
    await test("links in a sandboxed report leave the sandbox", async () => {
      const p = await open("s.html");
      await publish("l.html", "<html><body><a href='/'>Home</a><a id='j' href='#x'>Jump</a><p id='x'>x</p><script>1</script></body></html>", "html");
      await p.goto(base + "/view/l.html");
      const frame = p.frameLocator("iframe.report-frame");
      await frame.getByText("Jump").click();
      assert.equal(p.url(), base + "/view/l.html");
      await frame.getByText("Home").click();
      await p.waitForURL(base + "/");
      await p.locator('.card[data-filename="g.html"] .card-open-badge').click();
      await p.getByText("Really?").waitFor();
      await p.goto(base + "/view/l.html");
      await frame.locator("body").evaluate(() => parent.postMessage({ rvOpen: "http://example.org/" }, "*"));
      await p.waitForTimeout(300);
      assert.equal(p.url(), base + "/view/l.html");
    });
    await test("reveal: typing does not change slides", async () => {
      await publish("v.html", "Eins\n\n---\n\nZwei Wort\n\n---\n\nDrei", "revealjs");
      const p = await open("v.html");
      await p.waitForFunction(() => window.Reveal && Reveal.isReady());
      await p.locator(".toggle").click();
      await p.getByText("+ On the whole report").click();
      await p.keyboard.type("n n ? ");
      assert.equal(await p.evaluate(() => Reveal.getIndices().h), 0);
    });
    await test("excalidraw: object picker", async () => {
      await publish("e.html", JSON.stringify({ elements: [{ id: "t1", type: "text", text: "Kasten", x: 10, y: 10, width: 80, height: 25, angle: 0, strokeColor: "#000", backgroundColor: "transparent", fillStyle: "solid", strokeWidth: 1, strokeStyle: "solid", roughness: 0, opacity: 100, groupIds: [], frameId: null, roundness: null, seed: 1, version: 1, versionNonce: 1, isDeleted: false, boundElements: null, updated: 1, link: null, locked: false, fontSize: 20, fontFamily: 1, textAlign: "left", verticalAlign: "top", baseline: 18, containerId: null, originalText: "Kasten", lineHeight: 1.25 }] }), "excalidraw");
      const p = await open("e.html");
      await p.waitForFunction(() => (window.__EXCAL_OBJECTS__ || []).length === 1);
      await p.locator(".toggle").click();
      await p.getByText("+ On the whole report").click();
      await p.locator(".composer select").selectOption("t1");
      await p.locator(".composer textarea").fill("Größer");
      await p.getByRole("button", { name: "Add" }).click();
      await p.getByText("Text: Kasten").waitFor();
      await shot(p, "6-excalidraw");
    });
    await test("edit mode: preview, formatting, restore, save", async () => {
      await publish("m.html", "# Title\n\nText $x$\n");
      const p = await open("m.html");
      await p.getByText("✎ Edit").click();
      await p.locator("#preview .katex").waitFor();
      await p.locator("#source").fill("# Title\n\nword\n\n```mermaid\ngraph TD; A-->B\n```\n");
      await p.locator("#preview .mermaid svg").waitFor();
      await p.evaluate(() => document.getElementById("source").setSelectionRange(9, 13));
      await p.locator("#source").press("Control+b");
      await p.locator("#preview strong", { hasText: "word" }).waitFor();
      await shot(p, "8-editor");
      p.once("dialog", (d) => d.accept());
      await p.reload();
      await p.getByText("Your unsaved changes were restored.").waitFor();
      await p.locator("#source").press("Control+s");
      await p.waitForURL("**/view/m.html");
      await p.locator(".report-content strong", { hasText: "word" }).waitFor();
      await p.locator(".report-content .mermaid svg").waitFor();
    });
    await test("edit mode: conflict with a newer version", async () => {
      const p = await open("m.html");
      await p.getByText("✎ Edit").click();
      await p.locator("#source").fill("Mine");
      await publish("m.html", "Agent", "md", { base_revision: 2 });
      await p.getByRole("button", { name: "Save" }).click();
      await p.getByText("Version 3 was published").waitFor();
      await shot(p, "9-conflict");
      await p.getByText("Save mine as a new version").click();
      await p.waitForURL("**/view/m.html");
      await p.locator(".report-content", { hasText: "Mine" }).waitFor();
    });
    await test("edit mode on a phone", async () => {
      const p = await open("m.html", { viewport: { width: 390, height: 800 }, hasTouch: true, isMobile: true });
      await p.getByText("✎ Edit").tap();
      await p.locator("#source").waitFor();
      assert.equal(await p.locator("#preview").isVisible(), false);
      await shot(p, "10-editor-phone");
      await p.locator("#tab").tap();
      await p.locator("#preview", { hasText: "Mine" }).waitFor();
    });
    await test("quiz template in English, several accepted answers", async () => {
      await publish("q.html", fs.readFileSync(root + "/references/quiz-template.html", "utf8").replaceAll("[TITLE]", "Quiz"), "html");
      const p = await open("q.html");
      const quiz = p.frameLocator("iframe");
      await quiz.getByText("25 May 2018", { exact: true }).click();
      await quiz.getByText("False").click();
      await quiz.locator("input").nth(0).fill("four");
      await quiz.getByText("Check").nth(0).click();
      await quiz.locator("input").nth(1).fill("Data protection impact assessment");
      await quiz.getByText("Check").nth(1).click();
      await quiz.getByText("Result: 4 / 4").waitFor();
      await quiz.getByText("Result saved").waitFor();
      await shot(p, "11-quiz");
      await p.goto(base + "/quiz-results");
      await p.getByText("total 4/4").waitFor();
      await shot(p, "12-results");
    });
    await test("phone: bottom sheet, dark", async () => {
      await publish("h.html", "<html><head><meta name='viewport' content='width=device-width'><style>body{background:#222;color:#eee}</style></head><body><p>Plain page with text</p></body></html>", "html");
      const p = await open("h.html", { viewport: { width: 390, height: 800 }, hasTouch: true, isMobile: true, colorScheme: "dark" });
      await select(p, "Plain", "page");
      await p.locator(".float").tap();
      await p.locator(".composer textarea").fill("Shorter");
      await p.getByText("Send 1 comment to agent").waitFor();
      assert.ok(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      assert.equal((await p.locator(".panel").boundingBox()).width, 390);
      await shot(p, "7-phone");
    });
    await test("no script errors", async () => assert.deepEqual(errors, []));
  } finally {
    if (browser) await browser.close();
    server.kill();
    fs.rmSync(dir, { recursive: true, force: true });
  }
  process.exit(failed ? 1 : 0);
})();
