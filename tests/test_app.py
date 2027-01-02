"""Run: python -m unittest discover tests   (needs the runtime packages only)"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

TMP = tempfile.TemporaryDirectory()
for key in [k for k in os.environ if k.startswith("REPORT_VIEWER_")]:
    del os.environ[key]
os.environ["REPORT_VIEWER_DATA_DIR"] = TMP.name
os.environ["REPORT_VIEWER_RESULTS_DIR"] = TMP.name + "/results"
OLD = Path(TMP.name) / "comments"
OLD.mkdir()
(OLD / "old.html.json").write_text(json.dumps([
    {"id": 1, "filename": "old.html", "author": "A", "text": "x", "quote": "", "created": "", "resolved": True},
    {"id": 2, "filename": "old.html", "author": "A", "text": "y", "quote": "q", "created": ""}]))
sys.path.insert(0, str(Path(__file__).parent.parent))

import app as viewer  # noqa: E402
from rv_store import diff_lines  # noqa: E402

BROWSER = {"Origin": "http://localhost"}


class ViewerTest(unittest.TestCase):
    n = 0

    def setUp(self):
        self.c = viewer.app.test_client()
        ViewerTest.n += 1
        self.f = f"r{self.n}.html"
        self.publish("# One")

    def publish(self, content, fmt="md", **extra):
        r = self.c.post("/api/publish", json={"title": "T", "format": fmt, "content": content,
                                              "filename": self.f, **extra})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json

    def comment(self, text="hi", **extra):
        return self.c.post("/api/comments", json={"filename": self.f, "text": text, **extra}).json

    def feedback(self, after=0, wait=0):
        return self.c.get(f"/api/feedback?filename={self.f}&after={after}&wait={wait}").json

    def test_parallel_comments_are_all_stored(self):
        def post():
            viewer.app.test_client().post("/api/comments", json={"filename": self.f, "text": "x"})
        threads = [threading.Thread(target=post) for _ in range(50)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        items = self.c.get(f"/api/comments?filename={self.f}").json
        self.assertEqual((len(items), len({c["id"] for c in items})), (50, 50))

    def test_old_comment_files_are_upgraded(self):
        items = self.c.get("/api/comments?filename=old.html").json
        self.assertEqual([c["status"] for c in items], ["done", "open"])

    def test_damaged_file_is_kept(self):
        path = viewer.store.comments_dir / (self.f + ".json")
        path.write_text("[{broken")
        self.comment()
        self.assertEqual(len(viewer.store.comments(self.f)), 1)
        self.assertEqual(len(list(path.parent.glob(f"{self.f}.json.corrupt-*"))), 1)

    def test_waiting_agent_gets_whole_batch(self):
        got = {}
        t = threading.Thread(target=lambda: got.update(
            viewer.app.test_client().get(f"/api/feedback?filename={self.f}&wait=10").json))
        t.start()
        time.sleep(0.3)
        self.assertTrue(self.c.get(f"/api/reports/{self.f}/state").json["agent_waiting"])
        start = time.time()
        self.c.post("/api/feedback", json={"filename": self.f, "comments": [
            {"text": "a"}, {"text": "b", "kind": "question"}]})
        t.join()
        self.assertLess(time.time() - start, 2)
        self.assertEqual([c["kind"] for c in got["comments"]], ["change", "question"])
        self.assertFalse(self.c.get(f"/api/reports/{self.f}/state").json["agent_waiting"])
        self.assertFalse(self.feedback(got["cursor"])["has_feedback"])

    def test_thread_and_status(self):
        cid = self.comment()["id"]
        cursor = self.feedback()["cursor"]
        c = self.c.post(f"/api/comments/{cid}/replies", json={"text": "which?", "status": "needs_input"}).json
        self.assertEqual((c["status"], c["replies"][0]["role"]), ("needs_input", "agent"))
        self.assertFalse(self.feedback(cursor)["has_feedback"])
        c = self.c.post(f"/api/comments/{cid}/replies", json={"text": "this", "role": "agent"},
                        headers=BROWSER).json
        self.assertEqual((c["status"], c["replies"][1]["role"]), ("open", "user"))
        self.assertEqual(self.feedback(cursor)["comments"][0]["id"], cid)
        self.c.post(f"/api/comments/{cid}/resolve")
        self.assertFalse(self.feedback()["has_feedback"])
        self.c.patch(f"/api/comments/{cid}", json={"status": "open"}, headers=BROWSER)
        self.assertTrue(self.feedback(cursor)["has_feedback"])

    def test_agent_comment(self):
        c = self.comment("why?", role="agent", status="needs_input")
        self.assertEqual((c["role"], c["status"]), ("agent", "needs_input"))
        self.assertFalse(self.feedback()["has_feedback"])
        self.assertIn("error", self.comment("x", status="done"))

    def test_bad_input(self):
        cid = self.comment()["id"]
        for method, url, body in [
                ("patch", f"/api/comments/{cid}", {"status": "x"}), ("patch", f"/api/comments/{cid}", {"text": " "}),
                ("patch", f"/api/comments/{cid}", []), ("post", "/api/comments", {"filename": self.f, "text": 5}),
                ("post", "/api/feedback", {"filename": self.f, "comments": [{}]}),
                ("post", "/api/publish", {"content": 5})]:
            self.assertEqual(getattr(self.c, method)(url, json=body).status_code, 400, (url, body))
        self.assertEqual(self.c.patch("/api/comments/5", json={"status": "done"}).status_code, 404)
        self.assertEqual(self.c.get("/api/feedback?filename=none.html").status_code, 404)
        r = self.c.patch(f"/api/comments/{cid}", json={"status": "done"}, headers={"Origin": "http://evil"})
        self.assertEqual(r.status_code, 403)

    def test_approval_belongs_to_a_revision(self):
        url = f"/api/reports/{self.f}/approve"
        self.assertEqual(self.c.post(url, json={"revision": 9}).status_code, 409)
        self.c.post(url, json={"revision": 1})
        self.assertTrue(self.feedback()["approved"])
        self.publish("# Two")
        self.assertFalse(self.feedback()["approved"])

    def test_publish_keeps_settings_and_resolves(self):
        self.c.put(f"/api/reports/{self.f}/comments", json={"enabled": False})
        cid = self.comment()["id"]
        r = self.publish("# Two", resolve=[cid, 1])
        self.assertEqual((r["revision"], r["resolved"], r["created"]), (2, [cid], False))
        self.assertFalse(self.c.get(f"/api/reports/{self.f}").json["comments_enabled"])
        self.assertEqual(self.publish("# Two")["revision"], 2)

    def test_excalidraw_autosave_does_not_hide_new_version(self):
        self.publish('{"elements":[]}', "excalidraw")
        url = f"/api/reports/{self.f}/excalidraw"
        self.c.post(url + "?rev=2", json=[{"id": "old"}])
        self.assertTrue(self.publish('{"elements":[{"id":"n"}]}', "excalidraw")["autosave_replaced"])
        self.assertFalse(self.c.get(url).json["saved"])
        self.assertEqual(self.c.post(url + "?rev=2", json=[]).status_code, 409)

    def test_revisions_diff_and_cleanup(self):
        self.publish("# One\n\nnew <b>x</b>")
        page = self.c.get(f"/diff/{self.f}").text
        self.assertIn("&lt;", page)
        self.assertNotIn("<b>x</b>", page)
        self.assertIn("One", self.c.get(f"/raw/{self.f}?rev=1").text)
        self.assertEqual(self.c.get(f"/raw/{self.f}?rev=7").status_code, 404)
        self.c.delete(f"/api/reports/{self.f}")
        self.assertEqual(viewer.store.revisions(self.f), [])
        self.assertEqual(diff_lines("a b", "a c")[0], ["-", [[False, "a "], [True, "b"]]])

    def test_old_revisions_are_pruned(self):
        for i in range(25):
            self.publish(f"v{i}")
        self.assertEqual(viewer.store.revisions(self.f), list(range(7, 27)))

    def test_dashboard_keeps_published_format(self):
        self.publish("a\n\n---\n\nb", "revealjs")
        page = self.c.get("/").text
        self.assertIn("Newest first", page)
        self.assertEqual(viewer._load_meta()[self.f]["format"], "revealjs")

    def edit(self, source, base):
        return self.c.put(f"/api/reports/{self.f}/source", headers=BROWSER,
                          json={"source": source, "base_revision": base, "author": "M"})

    def test_edit_in_browser(self):
        self.assertIn(f'href="/edit/{self.f}"', self.c.get(f"/view/{self.f}").text)
        self.assertEqual(self.edit("# Mine", 1).json["revision"], 2)
        self.assertEqual(self.edit("# Late", 1).status_code, 409)
        self.assertEqual(self.edit(" ", 2).status_code, 400)
        r = self.c.get(f"/api/reports/{self.f}/source").json
        self.assertEqual((r["source"], r["edited"]["author"]), ("# Mine", "M"))
        self.assertEqual(self.feedback()["edited"]["revision"], 2)
        self.assertFalse(self.feedback()["has_feedback"])

    def test_agent_cannot_overwrite_an_edit_by_accident(self):
        self.edit("# Mine", 1)
        body = {"title": "T", "format": "md", "content": "# Agent", "filename": self.f}
        r = self.c.post("/api/publish", json=body)
        self.assertEqual((r.status_code, r.json["revision"]), (409, 2))
        self.assertEqual(self.publish("# Merged", base_revision=2)["revision"], 3)
        self.assertEqual(self.publish("# Next")["revision"], 4)

    def test_what_cannot_be_edited(self):
        self.publish("<p>x</p>", "html")
        self.assertEqual(self.edit("x", 2).status_code, 404)
        self.assertEqual(self.c.get(f"/edit/{self.f}").status_code, 404)
        (viewer.REPORTS_DIR / "pre18.html").write_text("<p>old</p>")
        self.assertEqual(self.c.get("/edit/pre18.html").status_code, 404)

    def test_editor_escapes_source(self):
        source = "\n</textarea><script>alert(1)</script>"
        self.publish(source)
        page = self.c.get(f"/edit/{self.f}").text
        self.assertNotIn("<script>alert", page)
        self.assertIn('spellcheck="true">\n\n&lt;/textarea', page)
        self.assertNotIn("<script>", self.c.post("/api/preview", json={"source": source}).json["html"])

    def test_forwarded_requests_need_the_token(self):
        viewer.TOKEN = "secret"
        try:
            self.assertEqual(self.c.get("/api/reports").status_code, 200)
            proxied = {"X-Forwarded-For": "203.0.113.9"}
            self.assertEqual(self.c.get("/api/reports", headers=proxied).status_code, 401)
            self.assertEqual(self.c.get("/api/reports", environ_base={"REMOTE_ADDR": "10.0.0.5"}).status_code, 401)
            proxied["Authorization"] = "Bearer secret"
            self.assertEqual(self.c.get("/api/reports", headers=proxied).status_code, 200)
        finally:
            viewer.TOKEN = ""

    def test_source_path_is_local_only(self):
        body = {"title": "x", "format": "md", "source_path": str(viewer.BASE_DIR / "README.md")}
        self.assertEqual(self.c.post("/api/publish", json=body).status_code, 200)
        self.assertEqual(self.c.post("/api/publish", json=body, headers=BROWSER).status_code, 403)
        self.assertEqual(self.c.post("/api/publish", json=body,
                                     environ_base={"REMOTE_ADDR": "10.0.0.5"}).status_code, 403)
        body["source_path"] = "/etc/passwd"
        self.assertEqual(self.c.post("/api/publish", json=body).status_code, 400)

    def test_internal_files_are_not_reports(self):
        for name in ("_meta.json", "..", "r1.html.excalidraw.json", "a" * 300 + ".html"):
            self.assertEqual(self.c.get(f"/view/{name}").status_code, 404, name)
            self.assertEqual(self.c.get(f"/raw/{name}").status_code, 404, name)
            self.assertEqual(self.c.delete(f"/api/reports/{name}").status_code, 404, name)
        self.assertTrue(viewer.META_PATH.exists())
        for name in ("ghost.html", "a" * 300, "../x.html"):
            r = self.c.post("/api/comments", json={"filename": name, "text": "x"})
            self.assertIn(r.status_code, (400, 404), name)
        self.assertEqual(self.c.post("/api/reports/ghost.html/excalidraw", json=[]).status_code, 404)

    def test_old_filenames_still_work(self):
        name = "Mein Bericht für Q1.html"
        (viewer.REPORTS_DIR / name).write_text("<p>old</p>")
        self.assertEqual(self.c.get(f"/view/{name}").status_code, 200)
        self.assertEqual(self.c.post("/api/comments", json={"filename": name, "text": "x"}).status_code, 201)
        self.assertEqual(self.c.get("/api/feedback", query_string={"filename": name}).json["has_feedback"], True)
        body = {"title": "x", "format": "md", "content": "new", "filename": name}
        self.assertEqual(self.c.post("/api/publish", json=body).json["revision"], 2)
        body["filename"] = "Neuer Bericht.html"
        self.assertEqual(self.c.post("/api/publish", json=body).status_code, 400)
        self.assertEqual(self.c.delete(f"/api/reports/{name}").status_code, 200)

    def test_active_html_is_sandboxed(self):
        for html in ("<script>1</script>", "<svg/onload=alert(1)>", "<iframe srcdoc='x'></iframe>",
                     "<meta http-equiv=refresh content='0'>", "<a href='java&#115;cript:x'>x</a>",
                     "<form action=/x>", "<base href=//evil>"):
            self.publish(html, "html")
            self.assertIn("sandbox=", self.c.get(f"/view/{self.f}").text, html)
            self.assertIn("sandbox", self.c.get(f"/raw/{self.f}").headers["Content-Security-Policy"])
        self.publish("<p>it&#39;s plain</p>", "html")
        self.assertNotIn("sandbox=", self.c.get(f"/view/{self.f}").text)

    def test_quiz_result_limits(self):
        big = {"filename": "q", "answers": ["x" * 300_000]}
        self.assertEqual(self.c.post("/api/quiz/result", json=big).status_code, 413)

    def test_waiting_requests_are_limited(self):
        viewer.store._open, before = 100, viewer.store._open
        try:
            self.assertEqual(self.c.get(f"/api/feedback?filename={self.f}&wait=5").status_code, 503)
            self.assertEqual(self.c.get(f"/api/feedback?filename={self.f}").status_code, 200)
        finally:
            viewer.store._open = before

    def test_token_is_not_logged_and_files_are_private(self):
        record = viewer.logging.LogRecord("werkzeug", 20, "", 0, "GET %s", ("/?token=abc HTTP/1.1",), None)
        viewer._RedactToken().filter(record)
        self.assertEqual(record.getMessage(), "GET /?token=*** HTTP/1.1")
        self.assertEqual((viewer.REPORTS_DIR / self.f).stat().st_mode & 0o077, 0)
        self.assertEqual(self.c.get("/").headers["X-Frame-Options"], "SAMEORIGIN")

    def test_math(self):
        html = viewer.render_markdown(r"$a<b$ and $$\begin{x}1\\2\end{x}$$, costs $5 and $10, \$x, `echo $A $B`")
        self.assertEqual(html.count("data-tex="), 2)
        self.assertIn('data-tex="a&lt;b"', html)
        self.assertIn(r"1\\2", html)
        self.assertIn("$5 and $10", html)
        self.assertIn("<code>echo $A $B</code>", html)


if __name__ == "__main__":
    unittest.main()
