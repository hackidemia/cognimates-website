"""Tests for Cognimates Offline (real local model, no network).

Run:  .venv/bin/python -m unittest -v test_server

The HTTP tests serve dummy files from a temporary static dir, so they do not
depend on (or read) the real frontend.
"""
from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

import torch

import server

EMBEDDER: server.Embedder | None = None

PLAY = [
    "let's play fetch with the ball",
    "I want to run and jump around",
    "throw the frisbee for me",
]
REST = [
    "I am tired and sleepy",
    "time to take a nap",
    "let's lie down and relax on the couch",
]


def setUpModule():
    global EMBEDDER
    EMBEDDER = server.Embedder()


def make_payload(play=PLAY, rest=REST, phrase="can we go outside and chase the ball"):
    return {"examples": {"Play": list(play), "Rest": list(rest)}, "phrase": phrase}


# --------------------------------------------------------------------------
# Unit tests (no HTTP)
# --------------------------------------------------------------------------
class ValidationTests(unittest.TestCase):
    def test_valid_payload(self):
        examples, phrase = server.validate_predict(make_payload())
        self.assertEqual(examples["Play"], PLAY)
        self.assertEqual(examples["Rest"], REST)
        self.assertEqual(phrase, "can we go outside and chase the ball")

    def test_limits(self):
        ok = ["x" * server.MAX_CHARS] * server.MAX_EXAMPLES_PER_LABEL
        server.validate_predict(make_payload(play=ok, rest=ok, phrase="y" * server.MAX_CHARS))
        bad_cases = [
            make_payload(play=ok + ["x"]),
            make_payload(rest=["x" * (server.MAX_CHARS + 1)]),
            make_payload(phrase="y" * (server.MAX_CHARS + 1)),
            make_payload(play=[]),
            make_payload(phrase="   "),
            make_payload(phrase="\ud800"),
        ]
        for payload in bad_cases:
            with self.assertRaises(server.ValidationError):
                server.validate_predict(payload)

    def test_parse_json_rejects_constants_and_duplicates(self):
        for raw in (b'{"a": NaN}', b'{"a": Infinity}', b'{"a": 1, "a": 2}', b"\xff\xfe", b"{"):
            with self.assertRaises(server.ValidationError):
                server.parse_json(raw)

    def test_error_messages_do_not_echo_input(self):
        secret = "my-private-phrase-123"
        payload = make_payload(phrase=secret + "x" * server.MAX_CHARS)
        with self.assertRaises(server.ValidationError) as ctx:
            server.validate_predict(payload)
        self.assertNotIn(secret, str(ctx.exception))


class EmbedderTests(unittest.TestCase):
    def test_offline_env_and_threads(self):
        self.assertEqual(os.environ.get("HF_HUB_OFFLINE"), "1")
        self.assertEqual(os.environ.get("TRANSFORMERS_OFFLINE"), "1")
        self.assertEqual(torch.get_num_threads(), server.NUM_THREADS)

    def test_embeddings_are_unit_length(self):
        vecs = EMBEDDER.embed(["hello", "a longer sentence about dogs playing outside"])
        self.assertEqual(tuple(vecs.shape), (2, 384))
        for norm in vecs.norm(dim=1).tolist():
            self.assertAlmostEqual(norm, 1.0, places=4)

    def test_predict_shape(self):
        result = EMBEDDER.predict({"Play": PLAY, "Rest": REST}, "fetch the ball")
        self.assertEqual(set(result), {"label", "nearest", "score", "scores"})
        self.assertIn(result["label"], server.LABELS)
        self.assertIn(result["nearest"], PLAY + REST)
        self.assertEqual(result["score"], result["scores"][result["label"]])
        self.assertEqual(result["score"], max(result["scores"].values()))


# --------------------------------------------------------------------------
# HTTP integration tests
# --------------------------------------------------------------------------
_DEFAULT = object()

STATIC_FILES = {
    "index.html": b"<!doctype html><title>test index</title>",
    "style.css": b"body{margin:0}",
    "app.js": b"// test app",
    "brand.svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>",
}


def start_server(static_dir: Path):
    httpd = server.AppServer(EMBEDDER, port=0, static_dir=static_dir)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


def stop_server(httpd, thread):
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


class HttpTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        static = root / "static"
        static.mkdir()
        for name, data in STATIC_FILES.items():
            (static / name).write_bytes(data)
        (root / "secret.txt").write_text("top secret")
        cls.httpd, cls.thread = start_server(static)
        cls.port = cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        stop_server(cls.httpd, cls.thread)
        cls._tmp.cleanup()

    def request(self, method, path, body=None, headers=None, host=_DEFAULT, content_length=_DEFAULT):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            if host is _DEFAULT:
                host = f"127.0.0.1:{self.port}"
            if host is not None:
                conn.putheader("Host", host)
            for name, value in (headers or {}).items():
                conn.putheader(name, value)
            if content_length is _DEFAULT and body is not None:
                content_length = str(len(body))
            if content_length not in (_DEFAULT, None):
                conn.putheader("Content-Length", content_length)
            conn.endheaders(body)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, resp.headers, data
        finally:
            conn.close()

    def post_json(self, obj, headers=None, **kw):
        hdrs = {"Content-Type": "application/json"}
        hdrs.update(headers or {})
        return self.request("POST", "/api/predict", json.dumps(obj).encode("utf-8"), hdrs, **kw)

    def assertSecurityHeaders(self, headers):
        self.assertEqual(headers.get("Content-Security-Policy"), server.CSP)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        self.assertNotIn("Python", headers.get("Server", ""))


class HealthAndStaticTests(HttpTestBase):
    def test_health(self):
        status, headers, body = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ready": True, "model": "all-MiniLM-L6-v2"})
        self.assertTrue(headers.get("Content-Type").startswith("application/json"))
        self.assertSecurityHeaders(headers)

    def test_allowlisted_static_files(self):
        routes = {
            "/": ("index.html", "text/html"),
            "/static/style.css": ("style.css", "text/css"),
            "/static/app.js": ("app.js", "text/javascript"),
            "/static/brand.svg": ("brand.svg", "image/svg+xml"),
        }
        for path, (name, ctype) in routes.items():
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertEqual(body, STATIC_FILES[name])
                self.assertTrue(headers.get("Content-Type").startswith(ctype))
                self.assertSecurityHeaders(headers)

    def test_no_traversal_or_unlisted_paths(self):
        paths = [
            "/static/../secret.txt",
            "/../secret.txt",
            "/static/%2e%2e/secret.txt",
            "/static/..%2fsecret.txt",
            "/static/%2e%2e%2f%2e%2e%2fserver.py",
            "/static/../server.py",
            "/../../etc/passwd",
            "//etc/passwd",
            "/secret.txt",
            "/server.py",
            "/index.html",
            "/static/index.html",
            "/static/",
            "/static",
            "/static/x.js",
            "/static/APP.JS",
            "/static/app.js/..",
            "/.venv/bin/python",
            "/api",
            "/api/health/../predict",
        ]
        for path in paths:
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(status, 404)
                self.assertNotIn(b"top secret", body)
                self.assertSecurityHeaders(headers)

    def test_missing_static_file_is_404(self):
        with tempfile.TemporaryDirectory() as empty:
            httpd, thread = start_server(Path(empty))
            try:
                conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=30)
                conn.request("GET", "/")
                resp = conn.getresponse()
                resp.read()
                conn.close()
                self.assertEqual(resp.status, 404)
            finally:
                stop_server(httpd, thread)

    def test_methods(self):
        self.assertEqual(self.request("GET", "/api/predict")[0], 405)
        self.assertEqual(self.request("POST", "/api/health", b"{}", {"Content-Type": "application/json"})[0], 405)
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"):
            with self.subTest(method=method):
                status, headers, _ = self.request(method, "/api/predict")
                self.assertEqual(status, 405)
                self.assertEqual(headers.get("Allow"), "POST")
                self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        status, headers, body = self.request("BREW", "/")
        self.assertEqual(status, 501)
        self.assertNotIn(b"BREW", body)
        self.assertSecurityHeaders(headers)


class HostOriginTests(HttpTestBase):
    def test_bad_host_rejected(self):
        for host in ("evil.example", "evil.example:%d" % self.port, "127.0.0.1:1", "127.0.0.1", "0.0.0.0:%d" % self.port, None):
            with self.subTest(host=host):
                self.assertEqual(self.request("GET", "/api/health", host=host)[0], 403)
                self.assertEqual(self.post_json(make_payload(), host=host)[0], 403)
                self.assertEqual(self.request("GET", "/", host=host)[0], 403)

    def test_localhost_host_allowed(self):
        self.assertEqual(self.request("GET", "/api/health", host=f"localhost:{self.port}")[0], 200)

    def test_origin_checks(self):
        good = [f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"]
        bad = ["http://evil.example", "null", f"http://127.0.0.1:{self.port + 1 if self.port < 65535 else 1}", f"https://127.0.0.1:{self.port}"]
        for origin in good:
            with self.subTest(origin=origin):
                status, headers, _ = self.post_json(make_payload(), headers={"Origin": origin})
                self.assertEqual(status, 200)
                self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        for origin in bad:
            with self.subTest(origin=origin):
                status, headers, _ = self.post_json(make_payload(), headers={"Origin": origin})
                self.assertEqual(status, 403)
                self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
                self.assertEqual(self.request("GET", "/api/health", headers={"Origin": origin})[0], 403)
                self.assertEqual(self.request("OPTIONS", "/api/predict", headers={"Origin": origin})[0], 403)

    def test_fetch_metadata(self):
        for site, expected in (("same-origin", 200), ("none", 200), ("same-site", 403), ("cross-site", 403)):
            with self.subTest(site=site):
                status, _, _ = self.post_json(make_payload(), headers={"Sec-Fetch-Site": site})
                self.assertEqual(status, expected)

    def test_cross_site_navigation_only_allowed_for_index(self):
        nav = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
        status, headers, body = self.request("GET", "/", headers=nav)
        self.assertEqual(status, 200)
        self.assertEqual(body, STATIC_FILES["index.html"])
        self.assertSecurityHeaders(headers)
        for path in ("/static/app.js", "/api/health", "/?x=1"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path, headers=nav)[0], 403)
        self.assertEqual(self.request("GET", "/", headers={**nav, "Sec-Fetch-Mode": "cors"})[0], 403)
        self.assertEqual(self.request("GET", "/", headers={**nav, "Sec-Fetch-Dest": "iframe"})[0], 403)
        self.assertEqual(self.request("GET", "/", headers={**nav, "Origin": "http://evil.example"})[0], 403)


class PredictTests(HttpTestBase):
    def predict(self, payload):
        status, headers, body = self.post_json(payload)
        self.assertEqual(status, 200, body)
        self.assertSecurityHeaders(headers)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        return json.loads(body)

    def test_response_contract(self):
        result = self.predict(make_payload())
        self.assertEqual(set(result), {"label", "nearest", "score", "scores"})
        self.assertIn(result["label"], ("Play", "Rest"))
        self.assertEqual(set(result["scores"]), {"Play", "Rest"})
        self.assertIsInstance(result["score"], float)
        for value in result["scores"].values():
            self.assertIsInstance(value, float)
            self.assertGreaterEqual(value, -1.0001)
            self.assertLessEqual(value, 1.0001)
        self.assertEqual(result["score"], max(result["scores"].values()))
        self.assertEqual(result["score"], result["scores"][result["label"]])
        owner = PLAY if result["label"] == "Play" else REST
        self.assertIn(result["nearest"], owner)

    def test_semantic_sanity(self):
        self.assertEqual(self.predict(make_payload(phrase="fetch the ball and play with me"))["label"], "Play")
        self.assertEqual(self.predict(make_payload(phrase="I feel sleepy, I need a nap"))["label"], "Rest")

    def test_swapping_examples_flips_label(self):
        phrase = "can we go outside and chase the ball"
        first = self.predict(make_payload(PLAY, REST, phrase))
        swapped = self.predict(make_payload(REST, PLAY, phrase))
        self.assertNotEqual(first["label"], swapped["label"])
        self.assertEqual(first["nearest"], swapped["nearest"])
        self.assertAlmostEqual(first["scores"]["Play"], swapped["scores"]["Rest"], places=3)
        self.assertAlmostEqual(first["scores"]["Rest"], swapped["scores"]["Play"], places=3)

    def test_adding_example_changes_label(self):
        phrase = "I love eating crunchy carrots"
        base_play, base_rest = ["let's play fetch"], ["time for a nap"]
        as_play = self.predict(make_payload(base_play + [phrase], base_rest, phrase))
        as_rest = self.predict(make_payload(base_play, base_rest + [phrase], phrase))
        self.assertEqual(as_play["label"], "Play")
        self.assertEqual(as_rest["label"], "Rest")
        for result in (as_play, as_rest):
            self.assertEqual(result["nearest"], phrase)
            self.assertAlmostEqual(result["score"], 1.0, places=3)

    def test_boundaries(self):
        full = [f"{i:02d} " + "a" * (server.MAX_CHARS - 3) for i in range(server.MAX_EXAMPLES_PER_LABEL)]
        self.assertTrue(all(len(s) == server.MAX_CHARS for s in full))
        self.predict(make_payload(full, full, "p" * server.MAX_CHARS))
        self.assertEqual(self.post_json(make_payload(full + ["extra"], REST))[0], 400)
        self.assertEqual(self.post_json(make_payload(PLAY, REST, "p" * (server.MAX_CHARS + 1)))[0], 400)
        self.assertEqual(self.post_json(make_payload(PLAY, ["r" * (server.MAX_CHARS + 1)]))[0], 400)

    def test_malformed_json_bodies(self):
        good = make_payload()
        cases = {
            "not json": b"not json",
            "truncated": b'{"examples": {',
            "top-level list": b"[]",
            "top-level string": b'"hello"',
            "NaN": b'{"examples": {"Play": ["a"], "Rest": ["b"]}, "phrase": NaN}',
            "duplicate key": b'{"examples": {"Play": ["a"], "Rest": ["b"]}, "phrase": "x", "phrase": "y"}',
            "invalid utf-8": b'{"phrase": "\xff"}',
            "lone surrogate": b'{"examples": {"Play": ["a"], "Rest": ["b"]}, "phrase": "\\ud800"}',
            "deep nesting": b"[" * 20000 + b"]" * 20000,
        }
        objects = {
            "missing phrase": {"examples": good["examples"]},
            "missing examples": {"phrase": "x"},
            "extra key": {**good, "extra": 1},
            "extra label": {"examples": {**good["examples"], "Sleep": ["z"]}, "phrase": "x"},
            "missing label": {"examples": {"Play": PLAY}, "phrase": "x"},
            "examples not object": {"examples": [PLAY, REST], "phrase": "x"},
            "class not list": {"examples": {"Play": "a", "Rest": REST}, "phrase": "x"},
            "empty class": {"examples": {"Play": [], "Rest": REST}, "phrase": "x"},
            "non-string example": {"examples": {"Play": [1], "Rest": REST}, "phrase": "x"},
            "null example": {"examples": {"Play": [None], "Rest": REST}, "phrase": "x"},
            "empty example": {"examples": {"Play": [""], "Rest": REST}, "phrase": "x"},
            "phrase not string": {"examples": good["examples"], "phrase": 5},
            "phrase empty": {"examples": good["examples"], "phrase": ""},
            "phrase whitespace": {"examples": good["examples"], "phrase": "  \n "},
        }
        for name, obj in objects.items():
            cases[name] = json.dumps(obj).encode("utf-8")
        for name, body in cases.items():
            with self.subTest(case=name):
                status, headers, resp = self.request(
                    "POST", "/api/predict", body, {"Content-Type": "application/json"}
                )
                self.assertEqual(status, 400, resp[:200])
                self.assertIn("error", json.loads(resp))
                self.assertSecurityHeaders(headers)

    def test_transport_errors(self):
        body = json.dumps(make_payload()).encode()
        self.assertEqual(self.request("POST", "/api/predict", body, {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.request("POST", "/api/predict", body, {})[0], 415)
        self.assertEqual(
            self.request("POST", "/api/predict", None, {"Content-Type": "application/json"})[0], 411
        )
        self.assertEqual(
            self.request(
                "POST", "/api/predict", None, {"Content-Type": "application/json"},
                content_length=str(server.MAX_BODY_BYTES + 1),
            )[0],
            413,
        )
        for bad_length in ("abc", "5_0", "-1", "+5"):
            with self.subTest(length=bad_length):
                self.assertEqual(
                    self.request(
                        "POST", "/api/predict", None, {"Content-Type": "application/json"},
                        content_length=bad_length,
                    )[0],
                    400,
                )
        self.assertEqual(
            self.request(
                "POST", "/api/predict", None,
                {"Content-Type": "application/json", "Transfer-Encoding": "chunked"},
            )[0],
            400,
        )
        self.assertEqual(
            self.request("POST", "/api/predict", b"", {"Content-Type": "application/json"})[0], 400
        )
        # charset parameter is accepted
        self.assertEqual(
            self.request("POST", "/api/predict", body, {"Content-Type": "application/json; charset=utf-8"})[0],
            200,
        )

    def test_inputs_are_not_logged(self):
        marker = "zebra-marker-7f3a91"
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.post_json(make_payload(phrase=marker))
            self.post_json({"phrase": marker})
            self.request("GET", "/missing-" + marker)
        captured = out.getvalue() + err.getvalue()
        self.assertNotIn(marker, captured)
        self.assertNotIn("/api/predict", captured)

    def test_error_body_does_not_echo_input(self):
        marker = "private-text-55aa"
        status, _, body = self.post_json(make_payload(phrase=marker + "x" * server.MAX_CHARS))
        self.assertEqual(status, 400)
        self.assertNotIn(marker.encode(), body)


if __name__ == "__main__":
    unittest.main(verbosity=2)
