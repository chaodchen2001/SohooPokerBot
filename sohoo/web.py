"""Lightweight local web console for the Sohoo SQLite data.

Uses only the Python standard library (``http.server`` + ``sqlite3``).  The
frontend is a single static HTML page with vendored Alpine.js/Chart.js files,
so there is no Node build step and no extra runtime dependency.
"""
from __future__ import annotations

import glob
import json
import mimetypes
import os
import time
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, unquote, urlparse

from .config import DEFAULT_PROMPT_PATH, mask_api_key
from .db import SohoDB, default_db_path
from .providers import PROVIDERS, fetch_models

WEB_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webui")


def _json_default(value: Any) -> Any:
    return str(value)


class SohooHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, *, db_path: str, logs_dir: str, prompt_path: str):
        super().__init__(address, handler)
        self.db_path = db_path
        self.logs_dir = logs_dir
        self.prompt_path = prompt_path


class SohooHandler(BaseHTTPRequestHandler):
    server: SohooHTTPServer

    # --------------------------------------------------------------- responses
    def _send_bytes(self, status: int, content: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False, default=_json_default).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _read_json(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > 4 * 1024 * 1024:
            raise ValueError("request body too large")
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError(f"invalid JSON body: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError("JSON body must be an object")
        return value

    # ------------------------------------------------------------------ GET
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path.startswith("/api/"):
                self._api_get(path, query)
                return
            self._serve_static(path)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))

    def _api_get(self, path: str, query: Dict[str, Any]) -> None:
        with SohoDB(self.server.db_path) as db:
            if path == "/api/bot/status":
                status = db.get_bot_status()
                status["label"] = "运行中" if status.get("running") else "已停止"
                self._send_json(200, status)
                return
            if path == "/api/overview":
                data = db.overview()
                data["meta"] = {
                    "db_path": self.server.db_path,
                    "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "pricing_note": "费用按内置价格表估算，仅供参考；单位 CNY。",
                    "ev_note": "行动 EV 暂未接入 solver/equity 计算，显示 N/A。",
                }
                self._send_json(200, data)
                return
            if path == "/api/hands":
                page = int((query.get("page") or ["1"])[0] or 1)
                page_size = int((query.get("page_size") or ["20"])[0] or 20)
                self._send_json(
                    200,
                    db.list_hands(
                        page=page,
                        page_size=page_size,
                        result=(query.get("result") or [None])[0] or None,
                        position=(query.get("position") or [None])[0] or None,
                        date_from=(query.get("date_from") or [None])[0] or None,
                        date_to=(query.get("date_to") or [None])[0] or None,
                        query=(query.get("q") or [None])[0] or None,
                        session=(query.get("session") or [None])[0] or None,
                    ),
                )
                return
            if path.startswith("/api/hands/"):
                try:
                    hand_id = int(path.rsplit("/", 1)[1])
                except ValueError:
                    self._error(400, "invalid hand id")
                    return
                hand = db.get_hand(hand_id)
                if hand is None:
                    self._error(404, "hand not found")
                    return
                self._send_json(200, hand)
                return
            if path == "/api/logs/tail":
                try:
                    max_bytes = int((query.get("max_bytes") or ["1048576"])[0] or 1048576)
                except ValueError:
                    max_bytes = 1024 * 1024
                self._send_json(200, _read_log_tail(self.server.logs_dir, max_bytes))
                return
            if path == "/api/settings":
                self._send_json(200, self._settings_payload(db))
                return
            if path == "/api/prompt":
                self._send_json(200, self._prompt_payload())
                return
            if path == "/api/providers":
                self._send_json(
                    200,
                    [
                        {
                            "id": pid,
                            "label": spec.label,
                            "base_url": spec.base_url,
                            "default_model": spec.default_model,
                            "env_var": spec.env_var,
                            "fallback_models": list(spec.fallback_models),
                        }
                        for pid, spec in PROVIDERS.items()
                    ],
                )
                return
        # Unknown API route.  (Kept outside the DB block's if chain.)
        self._error(404, "unknown API endpoint")

    def _serve_static(self, path: str) -> None:
        if path in ("", "/"):
            filename = "index.html"
        else:
            filename = unquote(path.lstrip("/"))
        # Only serve committed files directly inside webui (or vendor/).
        if not filename or filename.startswith(".") or ".." in filename.split("/"):
            self._error(404, "not found")
            return
        if filename.startswith("api/") or filename == "favicon.ico":
            self._error(404, "not found")
            return
        full = os.path.realpath(os.path.join(WEB_ROOT, filename))
        root = os.path.realpath(WEB_ROOT)
        if not (full == root or full.startswith(root + os.sep)):
            self._error(403, "forbidden")
            return
        if not os.path.isfile(full):
            self._error(404, "not found")
            return
        with open(full, "rb") as fh:
            content = fh.read()
        content_type = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
            content_type += "; charset=utf-8"
        self._send_bytes(200, content, content_type)

    # ------------------------------------------------------------------ PUT/POST
    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        try:
            body = self._read_json()
            if parsed.path == "/api/settings":
                with SohoDB(self.server.db_path) as db:
                    self._send_json(200, self._save_settings(db, body))
                return
            if parsed.path == "/api/prompt":
                self._send_json(200, self._save_prompt(body))
                return
            self._error(404, "unknown API endpoint")
        except ValueError as exc:
            self._error(400, str(exc))
        except Exception as exc:
            self._error(500, str(exc))

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            body = self._read_json()
            if parsed.path == "/api/models":
                provider = str(body.get("provider") or "").strip().lower()
                if provider not in PROVIDERS:
                    self._error(400, f"unsupported provider: {provider!r}")
                    return
                api_key = str(body.get("api_key") or "").strip()
                if not api_key:
                    with SohoDB(self.server.db_path) as db:
                        settings = db.get_ai_settings()
                        api_key = settings["api_keys"].get(provider) or os.environ.get(
                            PROVIDERS[provider].env_var, ""
                        )
                if not api_key:
                    self._error(400, "API key is required to fetch the model list")
                    return
                self._send_json(200, fetch_models(provider, api_key, timeout=8.0))
                return
            self._error(404, "unknown API endpoint")
        except ValueError as exc:
            self._error(400, str(exc))
        except Exception as exc:
            self._error(500, str(exc))

    # ------------------------------------------------------------------ settings
    def _settings_payload(self, db: SohoDB) -> Dict[str, Any]:
        settings = db.get_ai_settings()
        return {
            "provider": settings["provider"],
            "models": settings["models"],
            "api_keys": {k: mask_api_key(v) for k, v in settings["api_keys"].items()},
            "has_api_key": {k: bool(v) for k, v in settings["api_keys"].items()},
            "timeout": settings["timeout"],
            "max_tokens": settings["max_tokens"],
            "thinking": settings["thinking"],
            "providers": [
                {
                    "id": pid,
                    "label": spec.label,
                    "base_url": spec.base_url,
                    "default_model": spec.default_model,
                    "env_var": spec.env_var,
                    "fallback_models": list(spec.fallback_models),
                }
                for pid, spec in PROVIDERS.items()
            ],
            "prompt_path": self.server.prompt_path,
            "settings_apply": "next_bot_start",
        }

    def _save_settings(self, db: SohoDB, body: Dict[str, Any]) -> Dict[str, Any]:
        settings = db.get_ai_settings()
        provider = str(body.get("provider") or settings["provider"]).strip().lower()
        if provider not in PROVIDERS:
            raise ValueError(f"unsupported provider: {provider!r}")
        if "timeout" in body:
            timeout = float(body["timeout"])
            if timeout <= 0:
                raise ValueError("timeout must be positive")
            db.set_setting("timeout", timeout)
        if "max_tokens" in body:
            max_tokens = int(body["max_tokens"])
            if max_tokens <= 0:
                raise ValueError("max_tokens must be positive")
            db.set_setting("max_tokens", max_tokens)
        if "thinking" in body:
            db.set_setting("thinking", "1" if bool(body["thinking"]) else "0")
        if "model" in body:
            model = str(body.get("model") or "").strip()
            if model:
                db.set_setting(f"model_{provider}", model)
        if "api_key" in body:
            api_key = str(body.get("api_key") or "").strip()
            if api_key:
                db.set_setting(f"api_key_{provider}", api_key)
        if body.get("clear_api_key"):
            db.set_setting(f"api_key_{provider}", "")
        db.set_setting("provider", provider)
        return self._settings_payload(db)

    # -------------------------------------------------------------------- prompt
    def _prompt_payload(self) -> Dict[str, Any]:
        path = self.server.prompt_path
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            mtime = os.path.getmtime(path)
        except OSError:
            text = ""
            mtime = None
        return {"text": text, "path": path, "mtime": mtime}

    def _save_prompt(self, body: Dict[str, Any]) -> Dict[str, Any]:
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("prompt text must be a non-empty string")
        path = self.server.prompt_path
        directory = os.path.dirname(path)
        os.makedirs(directory, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text.rstrip() + "\n")
        os.replace(tmp, path)
        return self._prompt_payload()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        # Keep the web server quiet; errors are still visible in the terminal.
        if self.server is not None and os.environ.get("SOHOO_WEB_VERBOSE"):
            super().log_message(format, *args)


def _latest_log(logs_dir: str) -> Optional[str]:
    files = glob.glob(os.path.join(logs_dir, "sohoo_*.log"))
    if not files:
        return None
    return max(files, key=lambda p: os.path.getmtime(p))


def _read_log_tail(logs_dir: str, max_bytes: int = 1024 * 1024) -> Dict[str, Any]:
    max_bytes = max(1024, min(1024 * 1024, int(max_bytes)))
    path = _latest_log(logs_dir)
    if not path:
        return {"text": "", "path": None, "truncated": False, "mtime": None}
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        if size > max_bytes:
            fh.seek(size - max_bytes)
        raw = fh.read(max_bytes)
    return {
        "text": raw.decode("utf-8", errors="replace"),
        "path": path,
        "truncated": size > max_bytes,
        "size": size,
        "mtime": os.path.getmtime(path),
    }


def run_web(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    db_path: Optional[str] = None,
    logs_dir: Optional[str] = None,
    prompt_path: Optional[str] = None,
) -> int:
    """Start the local web console and block until interrupted."""
    database = os.path.abspath(db_path or default_db_path())
    log_path = os.path.abspath(logs_dir or os.path.join(os.getcwd(), "logs"))
    prompt = os.path.abspath(prompt_path or DEFAULT_PROMPT_PATH)
    with SohoDB(database):
        pass
    server = SohooHTTPServer(
        (host, int(port)),
        SohooHandler,
        db_path=database,
        logs_dir=log_path,
        prompt_path=prompt,
    )
    url = f"http://{host}:{int(port)}/"
    print(f"Sohoo web console: {url}")
    print(f"database: {database}")
    print("Press Ctrl-C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping web console")
    finally:
        server.server_close()
    return 0
