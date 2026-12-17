#!/usr/bin/env python3
"""Cognimates Offline: local Play / Rest text classifier server.

Python stdlib HTTP server + local all-MiniLM-L6-v2 sentence embeddings
(torch + transformers). Binds 127.0.0.1 only and never contacts the network.

"Training" is nearest-labelled-example matching: every request embeds the
submitted examples and the phrase in one batch and returns the label of the
single most similar example (cosine similarity). No weights are updated and
nothing is stored.
"""
from __future__ import annotations

import os

# Must be set before transformers / huggingface_hub are imported.
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"

import argparse
import json
import socketserver
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import torch
import torch.nn.functional as F
from transformers import AutoModel, AutoTokenizer

MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"
MODEL_NAME = "all-MiniLM-L6-v2"
NUM_THREADS = 4
MAX_SEQ_LENGTH = 256

BIND_HOST = "127.0.0.1"
PORT = 8787
LABELS = ("Play", "Rest")
MAX_EXAMPLES_PER_LABEL = 16
MAX_CHARS = 160
# 33 strings x 160 chars, worst case JSON-escaped (12 bytes/char for astral
# characters written as surrogate-pair escapes), plus structure.
MAX_BODY_BYTES = 64 * 1024
REQUEST_TIMEOUT_S = 15

STATIC_DIR = Path(__file__).resolve().parent / "static"
# Exact allowlist: URL path -> (file name inside the static dir, Content-Type).
# Request paths are never joined onto the filesystem.
STATIC_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/brand.svg": ("brand.svg", "image/svg+xml"),
}
API_HEALTH = "/api/health"
API_PREDICT = "/api/predict"

CSP = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self'; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)
SECURITY_HEADERS = (
    ("Content-Security-Policy", CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
    ("Cache-Control", "no-store"),
)


# --------------------------------------------------------------------------
# Input validation
# --------------------------------------------------------------------------
class ValidationError(ValueError):
    """Client input error. Messages are fixed strings and never echo input."""


def _reject_constant(_name: str):
    raise ValidationError("invalid JSON")


def _no_duplicate_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValidationError("duplicate JSON key")
        obj[key] = value
    return obj


def parse_json(body: bytes):
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ValidationError("body must be UTF-8") from None
    try:
        return json.loads(
            text,
            parse_constant=_reject_constant,
            object_pairs_hook=_no_duplicate_keys,
        )
    except (json.JSONDecodeError, RecursionError):
        raise ValidationError("invalid JSON") from None


def _check_text(value, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    if not value.strip():
        raise ValidationError(f"{field} must not be empty")
    if len(value) > MAX_CHARS:
        raise ValidationError(f"{field} must be at most {MAX_CHARS} characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError(f"{field} must be valid text") from None
    return value


def validate_predict(payload) -> tuple[dict[str, list[str]], str]:
    """Validate {"examples": {"Play": [...], "Rest": [...]}, "phrase": "..."}."""
    if not isinstance(payload, dict) or set(payload) != {"examples", "phrase"}:
        raise ValidationError("body must be an object with exactly 'examples' and 'phrase'")
    examples = payload["examples"]
    if not isinstance(examples, dict) or set(examples) != set(LABELS):
        raise ValidationError("examples must be an object with exactly 'Play' and 'Rest'")
    clean: dict[str, list[str]] = {}
    for label in LABELS:
        items = examples[label]
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_EXAMPLES_PER_LABEL:
            raise ValidationError(
                f"examples.{label} must be a list of 1-{MAX_EXAMPLES_PER_LABEL} strings"
            )
        clean[label] = [_check_text(item, f"examples.{label}[{i}]") for i, item in enumerate(items)]
    phrase = _check_text(payload["phrase"], "phrase")
    return clean, phrase


# --------------------------------------------------------------------------
# Model
# --------------------------------------------------------------------------
class Embedder:
    """all-MiniLM-L6-v2 loaded once from the local Hugging Face cache (safetensors only)."""

    def __init__(self, model_id: str = MODEL_ID, revision: str = MODEL_REVISION):
        torch.set_num_threads(NUM_THREADS)
        self.tokenizer = AutoTokenizer.from_pretrained(
            model_id, revision=revision, local_files_only=True
        )
        self.model = AutoModel.from_pretrained(
            model_id, revision=revision, local_files_only=True, use_safetensors=True
        )
        self.model.eval()
        self._lock = threading.Lock()

    def embed(self, texts: list[str]) -> torch.Tensor:
        """Mean-pooled, L2-normalised embeddings for all texts in one batch."""
        with self._lock, torch.inference_mode():
            batch = self.tokenizer(
                texts,
                padding=True,
                truncation=True,
                max_length=MAX_SEQ_LENGTH,
                return_tensors="pt",
            )
            hidden = self.model(**batch).last_hidden_state
            mask = batch["attention_mask"].unsqueeze(-1).to(hidden.dtype)
            summed = (hidden * mask).sum(dim=1)
            counts = mask.sum(dim=1).clamp(min=1e-9)
            return F.normalize(summed / counts, p=2, dim=1)

    def predict(self, examples: dict[str, list[str]], phrase: str) -> dict:
        texts: list[str] = []
        owners: list[str] = []
        for label in LABELS:
            for text in examples[label]:
                texts.append(text)
                owners.append(label)
        vectors = self.embed(texts + [phrase])
        sims = (vectors[:-1] @ vectors[-1]).tolist()  # cosine: vectors are unit length
        best = max(range(len(sims)), key=sims.__getitem__)
        scores = {
            label: round(max(s for s, o in zip(sims, owners) if o == label), 4)
            for label in LABELS
        }
        return {
            "label": owners[best],
            "nearest": texts[best],
            "score": round(sims[best], 4),
            "scores": scores,
        }


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "CognimatesOffline"
    sys_version = ""
    timeout = REQUEST_TIMEOUT_S

    # Never log requests: phrases and examples may be personal.
    def log_message(self, format, *args):  # noqa: A002
        return

    def send_error(self, code, message=None, explain=None):
        # Replaces the stdlib HTML error page (which echoes request data).
        self.close_connection = True
        try:
            phrase = HTTPStatus(code).phrase
        except ValueError:
            phrase = "Error"
        self._send_json(code, {"error": phrase})

    # -- response helpers --------------------------------------------------
    def _drain_body(self):
        """Read (and discard) a small declared body before an early error reply.

        Closing a socket with unread request bytes makes the kernel send a TCP
        RST, which can destroy the error response before the client reads it.
        """
        if getattr(self, "_body_consumed", False):
            return
        self._body_consumed = True
        headers = getattr(self, "headers", None)
        if headers is None or headers.get("Transfer-Encoding") is not None:
            return
        lengths = headers.get_all("Content-Length") or []
        if len(lengths) != 1:
            return
        raw = lengths[0].strip()
        if not (raw.isascii() and raw.isdigit()):
            return
        length = int(raw)
        if not 0 < length <= MAX_BODY_BYTES:
            return
        try:
            self.rfile.read(length)
        except OSError:
            pass

    def _send_body(self, code: int, body: bytes, content_type: str, extra=()):
        if code >= 400:
            self.close_connection = True
            self._drain_body()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(body)

    def _send_json(self, code: int, obj, extra=()):
        body = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self._send_body(code, body, "application/json; charset=utf-8", extra)

    def _method_not_allowed(self, allow: str):
        self._send_json(405, {"error": "method not allowed"}, extra=(("Allow", allow),))

    # -- request checks ----------------------------------------------------
    def _guard(self) -> bool:
        """Host (DNS-rebinding) and Origin / Fetch-Metadata (cross-site) checks."""
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or hosts[0].strip().lower() not in self.server.allowed_hosts:
            self._send_json(403, {"error": "forbidden host"})
            return False
        origins = self.headers.get_all("Origin") or []
        if len(origins) > 1 or (
            origins and origins[0].strip().lower() not in self.server.allowed_origins
        ):
            self._send_json(403, {"error": "forbidden origin"})
            return False
        site = self.headers.get("Sec-Fetch-Site")
        if site is not None and site.strip().lower() not in ("same-origin", "none"):
            # Only exception: a top-level page navigation to "/" (e.g. clicking a
            # link to http://127.0.0.1:8787/). It has no side effects, and
            # frame-ancestors 'none' still forbids embedding.
            if not self._is_top_level_index_navigation():
                self._send_json(403, {"error": "forbidden origin"})
                return False
        return True

    def _is_top_level_index_navigation(self) -> bool:
        return (
            self.command == "GET"
            and self.path == "/"
            and (self.headers.get("Sec-Fetch-Mode") or "").strip().lower() == "navigate"
            and (self.headers.get("Sec-Fetch-Dest") or "").strip().lower() == "document"
        )

    def _request_path(self):
        raw = self.path
        if not raw.startswith("/") or raw.startswith("//"):
            return None
        return raw.split("?", 1)[0]

    # -- methods -----------------------------------------------------------
    def do_GET(self):
        if not self._guard():
            return
        path = self._request_path()
        if path == API_HEALTH:
            self._send_json(200, {"ready": True, "model": MODEL_NAME})
            return
        if path == API_PREDICT:
            self._method_not_allowed("POST")
            return
        route = STATIC_ROUTES.get(path) if path is not None else None
        if route is None:
            self._send_json(404, {"error": "not found"})
            return
        filename, content_type = route
        try:
            body = (self.server.static_dir / filename).read_bytes()
        except OSError:
            self._send_json(404, {"error": "not found"})
            return
        self._send_body(200, body, content_type)

    def do_POST(self):
        if not self._guard():
            return
        path = self._request_path()
        if path != API_PREDICT:
            if path == API_HEALTH or path in STATIC_ROUTES:
                self._method_not_allowed("GET")
            else:
                self._send_json(404, {"error": "not found"})
            return

        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self._send_json(415, {"error": "Content-Type must be application/json"})
            return
        if self.headers.get("Transfer-Encoding") is not None:
            self._send_json(400, {"error": "Transfer-Encoding is not supported"})
            return
        lengths = self.headers.get_all("Content-Length") or []
        if not lengths:
            self._send_json(411, {"error": "Content-Length required"})
            return
        raw_length = lengths[0].strip()
        if len(lengths) != 1 or not (raw_length.isascii() and raw_length.isdigit()):
            self._send_json(400, {"error": "invalid Content-Length"})
            return
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            self._send_json(413, {"error": "body too large"})
            return
        if length == 0:
            self._send_json(400, {"error": "empty body"})
            return
        self._body_consumed = True
        try:
            body = self.rfile.read(length)
        except OSError:
            self.close_connection = True
            return
        if len(body) != length:
            self._send_json(400, {"error": "incomplete body"})
            return

        try:
            examples, phrase = validate_predict(parse_json(body))
        except ValidationError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        try:
            result = self.server.embedder.predict(examples, phrase)
        except Exception:  # never echo or log inputs
            self._send_json(500, {"error": "prediction failed"})
            return
        self._send_json(200, result)

    def _not_allowed(self):
        if not self._guard():
            return
        path = self._request_path()
        if path == API_PREDICT:
            self._method_not_allowed("POST")
        elif path == API_HEALTH or path in STATIC_ROUTES:
            self._method_not_allowed("GET")
        else:
            self._send_json(404, {"error": "not found"})

    do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _not_allowed


class AppServer(ThreadingHTTPServer):
    """HTTP server bound to 127.0.0.1 only. port=0 picks a free port (tests)."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, embedder: Embedder, port: int = PORT, static_dir: Path | str = STATIC_DIR):
        self.embedder = embedder
        self.static_dir = Path(static_dir).resolve()
        super().__init__((BIND_HOST, port), Handler)
        bound = self.server_address[1]
        hosts = {f"127.0.0.1:{bound}", f"localhost:{bound}"}
        self.allowed_hosts = frozenset(hosts)
        self.allowed_origins = frozenset(f"http://{h}" for h in hosts)

    def server_bind(self):
        # Skip HTTPServer's getfqdn() lookup; no name resolution is needed.
        socketserver.TCPServer.server_bind(self)
        self.server_name = BIND_HOST
        self.server_port = self.server_address[1]

    def handle_error(self, request, client_address):
        # Do not print tracebacks or client details.
        return


def self_check(embedder: Embedder) -> int:
    probe = "let's play fetch with the ball"
    result = embedder.predict({"Play": [probe], "Rest": ["time for a long nap"]}, probe)
    if result["label"] != "Play" or result["nearest"] != probe or result["score"] < 0.99:
        print("self-check FAILED", file=sys.stderr)
        return 1
    print(f"self-check ok: {MODEL_NAME} @ {MODEL_REVISION} loaded from local cache")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Cognimates Offline local server")
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="load the local model, run one fixed prediction, and exit",
    )
    args = parser.parse_args(argv)

    embedder = Embedder()  # eager, once; fails loudly if the model is not cached
    if args.self_check:
        return self_check(embedder)

    httpd = AppServer(embedder)
    print(
        f"Cognimates Offline ready ({MODEL_NAME}): http://{BIND_HOST}:{httpd.server_address[1]}/"
        "  (Ctrl+C to stop)",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
