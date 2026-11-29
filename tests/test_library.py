"""The community library client: sign-in (the fake one tests use, and the
Google one's loopback page), sharing, voting, and a session the library no
longer knows. A small HTTP server stands in for the library."""
import json, os, tempfile, threading, unittest, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from vstenv import library, recipes


class FakeLibrary(BaseHTTPRequestHandler):
    calls = []
    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data)))
        self.end_headers(); self.wfile.write(data)
    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")
    def do_POST(self):
        body = self._body(); FakeLibrary.calls.append(("POST", self.path, body, self.headers.get("Authorization")))
        if self.path == "/v1/session":
            if "googleIdToken" in body:
                who = json.loads(body["googleIdToken"]); return self._send(200, {"token": "tok-" + who["sub"], "uid": who["sub"], "name": who["name"], "admin": False, "banned": False})
            if body.get("googleCode") == "good" and body.get("client") == "vstenv" and body.get("redirectUri", "").startswith("http://127.0.0.1:"):
                return self._send(200, {"token": "tok-g", "uid": "g-1", "name": "Gee P.", "admin": False, "banned": False})
            if "emailRequest" in body:
                if (body["emailRequest"], body.get("emailCode")) == ("req-1", "123456"):
                    return self._send(200, {"token": "tok-e", "uid": "eABC", "name": "Pat J.", "admin": False, "banned": False})
                return self._send(401, {"error": "That is not the code in the mail: check it and try again"})
            return self._send(401, {"error": "Google would not finish the sign-in"})
        if self.path == "/v1/session/email":
            if "@" not in body.get("email", ""): return self._send(400, {"error": "That does not look like an email address"})
            return self._send(202, {"request": "req-1", "minutes": 15})
        if self.path == "/v1/recipes":
            if self.headers.get("Authorization") == "Bearer expired": return self._send(401, {"error": "Sign in"})
            if not self.headers.get("Authorization"): return self._send(401, {"error": "Sign in to share"})
            same = body.get("settings") == {"rendering": "wine"}
            return self._send(200 if same else 201, {"id": "r1", "same": same, "helped": 2 if same else 1, "failed": 0})
        self._send(404, {"error": "no"})
    def do_PUT(self):
        body = self._body(); FakeLibrary.calls.append(("PUT", self.path, body, self.headers.get("Authorization")))
        self._send(200, {"helped": 3, "failed": 1})
    def do_GET(self):
        FakeLibrary.calls.append(("GET", self.path, None, self.headers.get("Authorization")))
        if self.path == "/v1/recipes/table": return self._send(200, {"version": 1, "programs": {"X.exe": {"rendering": "wine", "id": "r1", "helped": 2, "failed": 0, "by": "Al B.", "why": "blank"}}, "plugins": {}, "installs": {}})
        if self.path == "/v1/signin" and FakeLibrary.mails: return self._send(200, {"google": True, "email": True})
        self._send(404, {"error": "no"})
    mails = True
    def log_message(self, *a): pass


class LibraryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), FakeLibrary)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}/v1"
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._patches = [mock.patch.object(library, "BASE", self.base), mock.patch.object(library, "SESSION", Path(self.tmp.name) / "s.json")]
        for p in self._patches: p.start()
        FakeLibrary.calls.clear()
    def tearDown(self):
        for p in self._patches: p.stop()
        self.tmp.cleanup()

    def test_fake_sign_in_share_and_vote(self):
        self.assertFalse(library.signed_in())
        with mock.patch.dict(os.environ, {library.FAKE_UID: "test-player", "VSTENV_LIBRARY_FAKE_NAME": "Test Player"}):
            who = library.sign_in()
        self.assertEqual((who["uid"], library.signed_in_name()), ("test-player", "Test Player"))
        self.assertTrue(library.signed_in())
        r = library.share("programs", "X.exe", {"rendering": "gdi", "wm_away": "auto"}, "controls vanish", "1.2", {"gpu": "AMD", "home": "/home/x"})
        self.assertEqual((r["id"], r["same"]), ("r1", False))
        _, path, body, auth = FakeLibrary.calls[-1]
        self.assertEqual((path, auth), ("/v1/recipes", "Bearer tok-test-player"))
        self.assertEqual(body["settings"], {"rendering": "gdi"})                       # auto is not a setting
        self.assertEqual((body["why"], body["version"], body["env"]), ("controls vanish", "1.2", {"gpu": "AMD"}))   # only the facts a recipe needs
        self.assertTrue(library.share("programs", "X.exe", {"rendering": "wine"}, "blank")["same"])
        self.assertEqual(library.vote("r1", False, {"gpu": "NV"}), {"helped": 3, "failed": 1})
        self.assertEqual(FakeLibrary.calls[-1][1:3], ("/v1/recipes/r1/vote", {"helped": False, "env": {"gpu": "NV"}}))
        library.sign_out(); self.assertFalse(library.signed_in())

    def test_a_session_the_library_no_longer_knows_is_dropped(self):
        library._save({"token": "expired", "uid": "u", "name": "U"})
        with self.assertRaises(library.LibraryError): library.share("programs", "X.exe", {"rendering": "gdi"}, "x")
        self.assertFalse(library.signed_in())
        with self.assertRaises(library.LibraryError): library.share("programs", "X.exe", {"rendering": "gdi"}, "x")   # signed out: the library's sentence

    def test_google_sign_in_round_trip_through_the_loopback_page(self):
        def browser(url):
            q = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))
            self.assertEqual((q["client_id"], q["code_challenge_method"], q["response_type"]), (library.GOOGLE_CLIENT_ID, "S256", "code"))
            redirect = urllib.parse.unquote(q["redirect_uri"])
            # Google sends the browser back with the code and the state, as on a real sign-in
            def come_back():
                page = urllib.request.urlopen(f"{redirect}/?state={q['state']}&code=good&scope=openid", timeout=5).read().decode()
                self.assertIn("Signed in", page)
            threading.Thread(target=come_back, daemon=True).start()
        import urllib.parse
        who = library.sign_in(open_url=browser, timeout=10)
        self.assertEqual((who["uid"], library.signed_in_name()), ("g-1", "Gee P."))
        self.assertEqual(FakeLibrary.calls[-1][2]["client"], "vstenv")

    def test_a_wrong_state_is_refused(self):
        def browser(url):
            redirect = urllib.parse.unquote(dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))["redirect_uri"])
            threading.Thread(target=lambda: urllib.request.urlopen(f"{redirect}/?state=nope&code=good", timeout=5).read(), daemon=True).start()
        import urllib.parse
        with self.assertRaises(library.LibraryError): library.sign_in(open_url=browser, timeout=10)
        self.assertFalse(library.signed_in())

    def test_a_code_by_email_signs_in_without_google(self):
        self.assertEqual(library.sign_in_ways(), {"google": True, "email": True})
        with self.assertRaises(library.LibraryError): library.email_start("not an address")
        r = library.email_start("  Pat@Example.org ", " Pat Jones ")
        self.assertEqual(FakeLibrary.calls[-1][2], {"email": "Pat@Example.org", "name": "Pat Jones"})
        with self.assertRaises(library.LibraryError) as bad: library.email_finish(r["request"], "000000")
        self.assertIn("not the code", str(bad.exception)); self.assertFalse(library.signed_in())
        who = library.email_finish(r["request"], " 123 456 ")                       # as people type it
        self.assertEqual((who["uid"], library.signed_in_name()), ("eABC", "Pat J."))
        self.assertNotIn("example.org", library.SESSION.read_text().lower())       # the address is not kept here either
        self.assertEqual(library.share("programs", "X.exe", {"rendering": "gdi"}, "x")["id"], "r1")
        self.assertEqual(FakeLibrary.calls[-1][3], "Bearer tok-e")

    def test_a_library_that_does_not_say_offers_google_only(self):
        with mock.patch.object(FakeLibrary, "mails", False):
            self.assertEqual(library.sign_in_ways(), {"google": True, "email": False})
        with mock.patch.object(library, "BASE", "http://127.0.0.1:9/v1"):
            self.assertEqual(library.sign_in_ways(), {"google": True, "email": False})

    def test_the_table_comes_from_the_library_and_is_cleaned(self):
        f = Path(self.tmp.name) / "fetched.json"
        with mock.patch.object(recipes, "FETCHED", f):
            self.assertTrue(recipes.update())
            self.assertEqual(recipes.offered()["programs"]["X.exe"], {"rendering": "wine", "id": "r1", "helped": 2, "failed": 0, "by": "Al B.", "why": "blank"})
