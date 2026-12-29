"""ACP v1 stdio bridge: adds model selection and session management to `freehand acp`.

Extends the real Freehand ACP process with model configOptions, session listing,
closing, deletion, forking, resume, titles, options, status, archiving, provider
and quota queries. Model switches are written to Freehand's own session
config.json (the same file its /model command writes). Freehand loads that file
once when it opens a session, so before the next prompt the bridge restarts the
ACP child and reloads the already-open sessions; replay notifications from that
reload are suppressed.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_BYTES = 16 * 1024 * 1024
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
PAGE_SIZE = 100
DEFAULT_MODELS = [
    "workbuddy/hy4.1-flash",
    "workbuddy/hy4std",
    "workbuddy/fast-model",
    "workbuddy/balanced-model",
    "workbuddy/deep-model",
]


def rpc_error(code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "error": {"code": code, "message": message}}


def rpc_result(rid: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def rpc_success(rid: Any) -> dict[str, Any]:
    return rpc_result(rid, {})


def rpc_reply(rid: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Attach the request id to a bare result or an `rpc_error()` payload."""
    if "error" in payload:
        return {**payload, "jsonrpc": "2.0", "id": rid}
    return rpc_result(rid, payload)


def home() -> Path:
    return Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand"))


def atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".acp-{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, path)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def session_dir(sid: str) -> Path | None:
    if not SESSION_ID.fullmatch(sid):
        return None
    path = home() / "sessions" / sid
    if path.is_symlink() or not path.is_dir():
        return None
    return path


def session_info(path: Path) -> dict[str, Any] | None:
    cfg = read_json(path / "config.json")
    if not isinstance(cfg, dict):
        return None
    workdir = str(cfg.get("workdir") or "")
    if not workdir:
        return None
    info = read_json(path / "session.json") or {}
    if not isinstance(info, dict):
        info = {}
    timestamp = 0.0
    for candidate in (path / ".state" / "meta.json", path / "messages.json", path / "session.json"):
        try:
            timestamp = max(timestamp, candidate.stat().st_mtime)
        except OSError:
            pass
    if timestamp <= 0:
        try:
            timestamp = path.stat().st_mtime
        except OSError:
            timestamp = 0.0
    title = info.get("title")
    if not isinstance(title, str) or not title.strip():
        title = None
    return {
        "sessionId": path.name,
        "cwd": workdir,
        "title": title,
        "updatedAt": datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def session_archived(path: Path) -> bool:
    return (path / ".archived").exists()


def set_archived(path: Path, archived: bool) -> None:
    marker = path / ".archived"
    if archived:
        marker.touch()
    else:
        try:
            marker.unlink()
        except FileNotFoundError:
            pass


def list_sessions(cwd_filter: str | None = None, cursor: str | None = None,
                  archived: str | None = None) -> dict[str, Any]:
    if archived not in (None, "exclude", "include", "only"):
        return rpc_error(-32602, "Unsupported archived filter.")
    root = home() / "sessions"
    try:
        entries = list(root.iterdir())
    except OSError:
        return {"sessions": []}
    wanted = str(Path(cwd_filter).resolve()) if cwd_filter else None
    items: list[dict[str, Any]] = []
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir() or not SESSION_ID.fullmatch(entry.name):
            continue
        if (entry / ".trashed-at").exists() or (entry / "trash.json").exists():
            continue
        is_archived = session_archived(entry)
        if archived == "only" and not is_archived:
            continue
        if archived in ("exclude", "include") and archived == "exclude" and is_archived:
            continue
        info = session_info(entry)
        if info is None:
            continue
        if wanted and str(Path(info["cwd"]).resolve()) != wanted:
            continue
        if is_archived:
            info["archived"] = True
        items.append(info)
    items.sort(key=lambda item: (item["updatedAt"], item["sessionId"]), reverse=True)
    try:
        offset = max(0, int(cursor or 0))
    except ValueError:
        return rpc_error(-32602, "Invalid cursor.")
    page = items[offset:offset + PAGE_SIZE]
    next_cursor = str(offset + PAGE_SIZE) if offset + PAGE_SIZE < len(items) else None
    return {"sessions": page, **({"nextCursor": next_cursor} if next_cursor else {})}


def set_session_title(sid: str, title: str) -> dict[str, Any]:
    directory = session_dir(sid)
    if directory is None:
        return rpc_error(-32002, "Session not found.")
    if not isinstance(title, str) or not title.strip() or "\x00" in title:
        return rpc_error(-32602, "title must be a nonempty string.")
    path = directory / "session.json"
    data = read_json(path)
    if not isinstance(data, dict):
        data = {"id": sid}
    data["title"] = title.strip()
    atomic_write(path, data)
    return {"title": data["title"]}


def discover_models() -> tuple[list[dict[str, str]], dict[str, int]]:
    """Return {modelId, name} choices from Freehand's active gateway connection."""
    try:
        cfg = json.loads((home() / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    gw = cfg.get("gateway") if isinstance(cfg.get("gateway"), dict) else {}
    api_base = str(gw.get("api_base") or "").rstrip("/")
    env_name = str(gw.get("api_key_env") or "")
    token = os.environ.get(env_name, "") if env_name else ""
    choices: list[dict[str, str]] = []
    context_windows: dict[str, int] = {}
    if api_base:
        try:
            req = urllib.request.Request(api_base + "/models")
            if token:
                req.add_header("Authorization", "Bearer " + token)
            with urllib.request.urlopen(req, timeout=3) as response:
                data = json.loads(response.read().decode("utf-8"))
            for item in data.get("data") or data.get("models") or []:
                if not isinstance(item, dict):
                    continue
                mid = item.get("id") or item.get("slug")
                if not isinstance(mid, str) or not mid:
                    continue
                name = item.get("display_name") or item.get("name") or mid
                window = item.get("context_length") or item.get("max_input_tokens")
                extra = ({"window": int(window), "contextWindow": int(window)}
                         if isinstance(window, int) and window > 0 else {})
                choices.append({"value": mid, "name": str(name), **extra})
                window = item.get("context_window") or item.get("context_length")
                if isinstance(window, int) and window > 0:
                    context_windows[mid] = window
        except (OSError, ValueError, urllib.error.URLError):
            pass
    if not choices:
        current = cfg.get("model")
        if isinstance(current, str) and current:
            choices.append({"value": current, "name": current})
        for mid in DEFAULT_MODELS:
            if all(c["value"] != mid for c in choices):
                choices.append({"value": mid, "name": mid})
    return choices, context_windows


def gateway_provider() -> dict[str, Any]:
    """The active gateway's provider info for `providers/list`."""
    try:
        cfg = json.loads((home() / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    gw = cfg.get("gateway") if isinstance(cfg.get("gateway"), dict) else {}
    api_base = str(gw.get("api_base") or cfg.get("api_base") or "")
    provider = str(cfg.get("provider") or "openai-responses")
    protocol = "anthropic" if provider == "anthropic" else ("openai" if provider in ("openai-chat", "openai-responses") else "openai")
    current = {"apiType": protocol, "baseUrl": api_base.rstrip("/")} if api_base else None
    return {
        "providerId": str(gw.get("id") or cfg.get("connection_id") or "gateway"),
        "supported": [protocol],
        "required": False,
        "current": current,
    }


def _journal_calls(sid: str, since: float = 0.0) -> list[dict[str, Any]]:
    """Read completed `model_call` rows from Freehand's own journal for session `sid`."""
    if not SESSION_ID.fullmatch(sid):
        return []
    path = home() / "sessions" / sid / "log" / "journal.jsonl"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    calls: list[dict[str, Any]] = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get("kind") == "model_call"
                and row.get("status") == "completed"):
            ts = row.get("ts")
            if isinstance(ts, (int, float)) and ts >= since:
                calls.append(row)
    return calls


def _int(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and value > 0 else 0


def usage_from_calls(calls: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Aggregate Freehand's model_call rows into ACP usage fields."""
    if not calls:
        return None
    inp = cache_read = cache_write = out = thought = 0
    cost = 0.0
    has_cost = True
    for row in calls:
        inp += _int(row.get("input_tokens"))
        cache_read += _int(row.get("cached_tokens"))
        cache_write += _int(row.get("cache_write_tokens"))
        out += _int(row.get("output_tokens"))
        thought += _int(row.get("reasoning_tokens"))
        c = row.get("cost_usd")
        if isinstance(c, (int, float)):
            cost += float(c)
        else:
            has_cost = False
    total = inp + cache_read + cache_write + out + thought
    if total <= 0:
        return None
    context = 0
    for row in reversed(calls):
        context = _int(row.get("input_tokens"))
        if context > 0:
            break
    return {
        "totalTokens": total,
        "inputTokens": inp + cache_read + cache_write,
        "outputTokens": out,
        "thoughtTokens": thought,
        "cachedReadTokens": cache_read,
        "cachedWriteTokens": cache_write,
        "contextTokens": context,
        "cost": cost if has_cost else None,
    }


class Bridge:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.pending: dict[Any, dict[str, Any]] = {}
        self.rpc_seq = -1
        self.generation = 0
        self.init_params: dict[str, Any] = {}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.dirty: set[str] = set()
        self.internal = False
        self.reader_thread: threading.Thread | None = None
        self.choices, self.context_windows = discover_models()
        self.default_model = self.choices[0]["value"]
        self.models: dict[str, str] = {}
        self.prompt_usage: dict[Any, dict[str, Any]] = {}
        self.active_prompts: dict[str, list[Any]] = {}
        self.spawn_child()

    def spawn_child(self) -> None:
        freehand = os.environ.get("FREEHAND_ACP_COMMAND", "freehand")
        popen_kwargs: dict[str, Any] = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        elif os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            creationflags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
            popen_kwargs["creationflags"] = creationflags
        self.child = subprocess.Popen([freehand, "acp"], **popen_kwargs)
        with self.lock:
            self.generation += 1
            generation = self.generation
        self.reader_thread = threading.Thread(
            target=self.child_reader, args=(self.child, generation),
            name="freehand-acp-reader", daemon=True,
        )
        self.reader_thread.start()

    def internal_request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.rpc_seq -= 1
            rid = self.rpc_seq
        return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}

    def child_reader(self, child: subprocess.Popen[bytes], generation: int) -> None:
        assert child.stdout is not None
        buffer = b""

        def dispatch(raw: bytes) -> None:
            if not raw.strip():
                return
            try:
                msg = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return
            with self.lock:
                rid = msg.get("id") if isinstance(msg, dict) else None
                waiter = self.pending.pop(rid, None) if rid is not None else None
                suppress = self.internal
                prompt = self.prompt_usage.pop(rid, None) if rid is not None else None

            if waiter is not None:
                waiter["reply"] = msg
                waiter["event"].set()
            if waiter is None and prompt is not None and isinstance(msg, dict) and isinstance(msg.get("result"), dict):
                sid = str(prompt.get("sid") or "")
                usage = self.collect_prompt_usage(sid, prompt)
                if usage is not None:
                    cost = usage.pop("cost", None)
                    context = usage.pop("contextTokens", 0)
                    # Kettu times output speed from the usage on the prompt response;
                    # a separate usage_update alone carries no stream timing.
                    msg["result"]["usage"] = usage
                    if not suppress:
                        self.send(msg)
                    self.emit_usage_update(sid, context, cost)
                    return
            if waiter is None and not suppress:
                self.send(msg)
            if prompt is not None:
                threading.Timer(0.08, self.emit_prompt_usage,
                                args=(str(prompt.get("sid") or ""), prompt)).start()

        try:
            while not self.stopped.is_set():
                chunk = child.stdout.read(1)
                if not chunk:
                    break
                if chunk == b"\n":
                    dispatch(buffer)
                    buffer = b""
                else:
                    buffer += chunk
            if buffer:
                dispatch(buffer)
        except (OSError, ValueError):
            pass
        finally:
            if generation != self.generation:
                return
            self.stopped.set()
            with self.lock:
                for waiter in self.pending.values():
                    waiter["reply"] = rpc_error(-32000, "Freehand ACP process exited.")
                    waiter["event"].set()
                self.pending.clear()
            try:
                sys.stdout.flush()
            except OSError:
                pass
            os._exit(0)

    def send(self, msg: dict[str, Any]) -> None:
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()

    def to_child(self, msg: dict[str, Any]) -> None:
        child = self.child
        assert child.stdin is not None
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        with self.lock:
            if self.stopped.is_set():
                raise OSError("closed")
            child.stdin.write(data)
            child.stdin.flush()

    def call_child(self, msg: dict[str, Any], timeout: float = 30) -> dict[str, Any]:
        rid = msg["id"]
        waiter: dict[str, Any] = {"event": threading.Event(), "reply": None}
        with self.lock:
            self.pending[rid] = waiter
        try:
            self.to_child(msg)
        except OSError:
            with self.lock:
                self.pending.pop(rid, None)
            raise
        if not waiter["event"].wait(timeout):
            with self.lock:
                self.pending.pop(rid, None)
            raise TimeoutError("Freehand ACP timed out")
        reply = waiter["reply"]
        return reply if isinstance(reply, dict) else rpc_error(-32603, "Invalid reply")

    def recycle_child(self) -> dict[str, Any] | None:
        """Restart `freehand acp` and reload open sessions so Freehand reads the new model."""
        if not self.init_params or not self.sessions:
            return None
        with self.lock:
            self.internal = True
            self.generation += 1
        old_reader = self.reader_thread
        try:
            self.kill_child()
            if old_reader is not None and old_reader.is_alive():
                old_reader.join(timeout=3)
            with self.lock:
                self.pending.clear()
            self.spawn_child()
            reply = self.call_child(self.internal_request("initialize", self.init_params), timeout=30)
            if "error" in reply:
                return reply
            with self.lock:
                open_sessions = list(self.sessions.items())
            for sid, params in open_sessions:
                load_params = {"sessionId": sid, **params}
                resp = self.call_child(self.internal_request("session/load", load_params), timeout=30)
                if "error" in resp:
                    return resp
            with self.lock:
                self.dirty.clear()
            return None
        finally:
            with self.lock:
                self.internal = False

    def model_option(self, current: str) -> dict[str, Any]:
        choices = [{k: v for k, v in c.items() if k != "window"} for c in self.choices]
        if not any(c["value"] == current for c in choices):
            choices.insert(0, {"value": current, "name": current})
        return {
            "type": "select",
            "id": "model",
            "configId": "model",
            "name": "Model",
            "description": "Model used by Freehand for this session",
            "category": "model",
            "currentValue": current,
            "options": choices,
        }

    def current_model(self, sid: str) -> str:
        return self.models.get(sid, self.default_model)

    def with_model(self, response: dict[str, Any], current: str) -> dict[str, Any]:
        if not isinstance(response, dict) or "error" in response:
            return response
        result = response.get("result")
        if not isinstance(result, dict):
            return response
        result["configOptions"] = [self.model_option(current)]
        return response

    def model_window(self, model: str) -> int | None:
        """The context window the gateway advertises for `model`, so a switch never
        keeps the old model's window (the "context no longer fits" error came from that)."""
        for choice in self.choices:
            window = choice.get("window")
            if window and choice.get("value") == model:
                return int(window)
        return None

    def window_for(self, sid: str, model: str) -> int | None:
        window = self.context_windows.get(model) or self.model_window(model)
        if window:
            return int(window)
        try:
            cfg = json.loads((home() / "sessions" / sid / "config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if cfg.get("model") != model:
            return None
        value = cfg.get("context_window")
        return int(value) if isinstance(value, int) and value > 0 else None

    def send_model_window(self, sid: str) -> None:
        """Let Kettu know the selected model's context window right away, before the first prompt."""
        if not SESSION_ID.fullmatch(sid):
            return
        window = self.window_for(sid, self.current_model(sid))
        if not window:
            return
        update = {
            "sessionUpdate": "usage_update",
            "used": 0,
            "size": window,
            "_meta": {"sh.kettu/omittedUsed": True},
        }
        self.send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": sid, "update": update,
        }})

    def cancel_session(self, sid: str) -> None:
        """Cancel any in-flight prompt in this session, then release bridge-side state."""
        rids = list(self.active_prompts.get(sid, ()))
        with self.lock:
            prompt_ids = [rid for rid in rids if rid in self.prompt_usage]
            self.prompt_usage = {
                rid: info for rid, info in self.prompt_usage.items() if info.get("sid") != sid
            }
            self.active_prompts.pop(sid, None)
            self.sessions.pop(sid, None)
            self.models.pop(sid, None)
            self.dirty.discard(sid)
        for rid in prompt_ids:
            try:
                self.to_child({"jsonrpc": "2.0", "method": "session/cancel",
                               "params": {"sessionId": sid}})
            except OSError:
                break

    def close_session(self, sid: str) -> dict[str, Any]:
        if not session_dir(sid) and sid not in self.sessions:
            return rpc_error(-32002, "Session not found.")
        self.cancel_session(sid)
        self.call_child(self.internal_request("session/cancel", {"sessionId": sid}), timeout=5)
        return {}

    def delete_session(self, sid: str) -> dict[str, Any]:
        directory = session_dir(sid)
        if directory is None:
            return rpc_error(-32002, "Session not found.")
        self.cancel_session(sid)
        try:
            shutil.rmtree(directory)
        except OSError as exc:
            return rpc_error(-32000, f"Could not delete session: {exc.strerror or exc}")
        return {}

    def duplicate_session(self, sid: str) -> tuple[Path | None, dict[str, Any] | None]:
        src = session_dir(sid)
        if src is None:
            return None, rpc_error(-32002, "Session not found.")
        new_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        dst = home() / "sessions" / new_id
        try:
            shutil.copytree(src, dst, symlinks=True)
        except OSError as exc:
            return None, rpc_error(-32000, f"Could not fork session: {exc.strerror or exc}")
        info = read_json(dst / "session.json")
        if isinstance(info, dict):
            info["id"] = new_id
            info["title"] = f"{info.get('title') or 'Untitled'} (branch)"
            atomic_write(dst / "session.json", info)
        return dst, None

    def set_model(self, sid: str, model: str) -> dict[str, Any]:
        if not isinstance(model, str) or not model or "\x00" in model:
            return rpc_error(-32602, "modelId must be a nonempty string.")
        if not SESSION_ID.fullmatch(sid):
            return rpc_error(-32602, "Invalid sessionId.")
        path = home() / "sessions" / sid / "config.json"
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(cfg, dict):
                raise ValueError("bad config")
        except (OSError, ValueError):
            return rpc_error(-32602, "Unknown sessionId; create or load the session first.")
        gw = cfg.get("gateway")
        # A provider name written by an older bridge (e.g. "responses") makes Freehand's
        # providers.get() raise ValueError -> "Invalid session or MCP configuration." on load.
        # Normalize it on every model switch and when loading a session's config.
        if cfg.get("provider") not in ("openai-responses", "openai-chat", "anthropic", "copilot"):
            cfg["provider"] = "openai-responses"
            changed = True
        else:
            changed = False
        if model != cfg.get("model"):
            cfg["model"] = model
            changed = True
            window = self.context_windows.get(model)
            if window:
                cfg["context_window"] = window
            else:
                cfg.pop("context_window", None)
                defaults = cfg.get("model_defaults")
                if isinstance(defaults, dict):
                    defaults.pop("context_window", None)
            if isinstance(gw, dict) and gw.get("api_base"):
                base = str(gw["api_base"]).rstrip("/")
                if "claude-" in model:
                    cfg["provider"] = "anthropic"
                    cfg["api_base"] = gw.get("anthropic_api_base") or (base[:-3] if base.endswith("/v1") else base)
                    cfg["auth"] = "api_key"
                elif "gemini-" in model:
                    cfg["provider"] = "openai-chat"
                    cfg["api_base"] = base
                    cfg["auth"] = "api_key"
                else:
                    cfg["provider"] = "openai-responses"
                    cfg["api_base"] = base
                    cfg["auth"] = "api_key"
        # A running session keeps its context_window; a smaller new window must not
        # make the next request fail as "context no longer fits the model's window".
        window = self.model_window(model)
        if window and model == cfg.get("model"):
            cfg["context_window"] = window
            defaults = cfg.get("model_defaults")
            if isinstance(defaults, dict) and defaults.get("context_window"):
                defaults["context_window"] = window

        if changed:
            atomic_write(path, cfg)
        self.models[sid] = model
        self.dirty.add(sid)
        return {"result": {"configOptions": [self.model_option(model)]}}

    def initialize(self, rid: Any, params: dict[str, Any]) -> None:
        self.init_params = dict(params)
        reply = self.call_child({"jsonrpc": "2.0", "id": rid, "method": "initialize", "params": params})
        result = reply.get("result")
        if isinstance(result, dict):
            caps = result.get("agentCapabilities")
            if isinstance(caps, dict):
                session_caps = caps.get("sessionCapabilities")
                if not isinstance(session_caps, dict):
                    session_caps = {}
                for name in ("list", "delete", "close", "fork", "resume", "title", "options", "status", "archive"):
                    session_caps.setdefault(name, {})
                caps["sessionCapabilities"] = session_caps
                caps.setdefault("auth", {}).setdefault("status", {})
                caps.setdefault("quota", {})
                caps.setdefault("providers", {})
        self.send({**reply, "jsonrpc": "2.0", "id": rid})

    def handle(self, msg: dict[str, Any]) -> bool:
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if method == "initialize" and rid is not None:
            self.initialize(rid, params)
            return True
        if method == "session/list" and rid is not None:
            self.send(rpc_reply(rid, list_sessions(
                params.get("cwd") if isinstance(params.get("cwd"), str) else None,
                params.get("cursor") if isinstance(params.get("cursor"), str) else None,
                params.get("archived"),
            )))
            return True
        if method == "session/set_title" and rid is not None:
            reply = set_session_title(str(params.get("sessionId") or ""),
                                      str(params.get("title") or ""))
            self.send(rpc_reply(rid, reply))
            return True
        if method == "auth/status" and rid is not None:
            self.send(rpc_result(rid, {"state": "not_required", "accounts": []}))
            return True
        if method == "logout" and rid is not None:
            self.send(rpc_success(rid))
            return True
        if method == "quota/status" and rid is not None:
            self.send(rpc_result(rid, {"pools": []}))
            return True
        if method == "providers/list" and rid is not None:
            self.send(rpc_result(rid, {"providers": [gateway_provider()]}))
            return True
        if method == "providers/set" and rid is not None:
            self.send(rpc_success(rid))
            return True
        if method == "providers/disable" and rid is not None:
            self.send(rpc_success(rid))
            return True
        if method == "session/options" and rid is not None:
            current = self.default_model
            if isinstance(params.get("sessionId"), str) and params["sessionId"] in self.models:
                current = self.models[params["sessionId"]]
            self.send(rpc_result(rid, {"configOptions": [self.model_option(current)]}))
            return True
        if method == "session/status" and rid is not None:
            sid = str(params.get("sessionId") or "")
            if sid in self.sessions:
                self.send(rpc_result(rid, {"status": "open"}))
            elif session_dir(sid):
                self.send(rpc_result(rid, {"status": "saved"}))
            else:
                self.send(rpc_reply(rid, rpc_error(-32002, f"Session not found: {sid}.")))
            return True
        if method == "session/archive" and rid is not None:
            directory = session_dir(str(params.get("sessionId") or ""))
            if directory is None:
                self.send(rpc_reply(rid, rpc_error(-32002, "Session not found.")))
                return True
            self.cancel_session(str(params.get("sessionId") or ""))
            set_archived(directory, True)
            self.send(rpc_success(rid))
            return True
        if method == "session/unarchive" and rid is not None:
            directory = session_dir(str(params.get("sessionId") or ""))
            if directory is None:
                self.send(rpc_reply(rid, rpc_error(-32002, "Session not found.")))
                return True
            set_archived(directory, False)
            self.send(rpc_success(rid))
            return True
        if method == "session/close" and rid is not None:
            self.send(rpc_reply(rid, self.close_session(str(params.get("sessionId") or ""))))
            return True
        if method == "session/delete" and rid is not None:
            self.send(rpc_reply(rid, self.delete_session(str(params.get("sessionId") or ""))))
            return True
        if method == "session/fork" and rid is not None:
            src = str(params.get("sessionId") or "")
            dst, error = self.duplicate_session(src)
            if error is not None:
                self.send(rpc_reply(rid, error))
                return True
            assert dst is not None
            new_id = dst.name
            cwd = str(params.get("cwd") or "")
            load_params = {"sessionId": new_id,
                           **({k: v for k, v in self.sessions.get(src, {}).items() if k != "sessionId"})}
            if "additionalDirectories" not in load_params:
                load_params["additionalDirectories"] = []
            if "mcpServers" not in load_params:
                load_params["mcpServers"] = []
            if cwd:
                load_params["cwd"] = cwd
            resp = self.call_child(self.internal_request("session/load", load_params))
            if "error" in resp:
                self.send(rpc_reply(rid, resp))
                return True
            result = resp.get("result")
            if isinstance(result, dict) and isinstance(result.get("sessionId"), str):
                new_id = result["sessionId"]
            self.sessions[new_id] = {k: v for k, v in load_params.items() if k != "sessionId"}
            self.dirty.discard(new_id)
            try:
                cfg = json.loads((home() / "sessions" / new_id / "config.json").read_text(encoding="utf-8"))
                current = str(cfg.get("model") or self.default_model)
            except (OSError, ValueError):
                current = self.default_model
            self.models[new_id] = current
            self.send(rpc_result(rid, {"sessionId": new_id,
                                       "configOptions": [self.model_option(current)]}))
            return True
        if method in ("session/new", "session/load", "session/resume") and rid is not None:
            self.handle_load(rid, {**params, "_method": method})
            return True
        if method == "session/set_config_option" and rid is not None:
            if params.get("configId") == "model":
                sid = str(params.get("sessionId") or "")
                reply = rpc_reply(rid, self.set_model(sid, str(params.get("value") or "")))
                self.send(reply)
                if "error" not in reply:
                    self.send_model_window(sid)
                return True
            self.to_child(msg)
            return True
        if method == "session/set_model" and rid is not None:
            sid = str(params.get("sessionId") or "")
            reply = rpc_reply(rid, self.set_model(sid, str(params.get("modelId") or "")))
            self.send(reply)
            if "error" not in reply:
                self.send_model_window(sid)
            return True
        if method == "session/prompt" and rid is not None:
            sid = str(params.get("sessionId") or "")
            if sid in self.dirty:
                error = self.recycle_child()
                if error is not None:
                    self.send(rpc_reply(rid, error))
                    return True
            with self.lock:
                self.prompt_usage[rid] = {"sid": sid, "since": time.time() - 0.1, "rid": rid}
                self.active_prompts.setdefault(sid, []).append(rid)
        self.to_child(msg)
        return True

    def handle_load(self, rid: Any, params: dict[str, Any]) -> None:
        method = params.get("_method", "session/load")
        child_method = "session/load" if method == "session/resume" else method
        msg = {"jsonrpc": "2.0", "id": rid, "method": child_method,
               "params": {k: v for k, v in params.items() if k != "_method"}}
        msg["params"].setdefault("mcpServers", [])
        msg["params"].setdefault("additionalDirectories", [])
        if method == "session/load":
            sid = str(params.get("sessionId") or "")
            if SESSION_ID.fullmatch(sid):
                cfg_path = home() / "sessions" / sid / "config.json"
                cfg = read_json(cfg_path)
                if isinstance(cfg, dict) and cfg.get("provider") not in ("openai-responses", "openai-chat", "anthropic", "copilot"):
                    cfg["provider"] = "openai-responses"
                    atomic_write(cfg_path, cfg)
        resp = self.call_child(msg)
        # Freehand's ACP child may still have the old provider cached from an earlier
        # failed load in the same process. Retry once after the config has been normalized.
        if (child_method == "session/load" and isinstance(resp.get("error"), dict)
                and resp["error"].get("message") == "Invalid session or MCP configuration."):
            resp = self.call_child(msg)
        result = resp.get("result")
        if isinstance(result, dict) and isinstance(result.get("sessionId"), str):
            sid = result["sessionId"]
        elif method in ("session/load", "session/resume"):
            sid = str(params.get("sessionId") or "")
        else:
            sid = ""
        if sid:
            if "error" not in resp:
                open_params = {k: v for k, v in params.items() if k != "sessionId"}
                self.sessions[sid] = open_params
                self.dirty.discard(sid)
            cfg = read_json(home() / "sessions" / sid / "config.json")
            current = str(cfg.get("model") or self.default_model) if isinstance(cfg, dict) else self.default_model
            self.models[sid] = current
            self.send(self.with_model(resp, current))
            if "error" not in resp:
                self.send_model_window(sid)
        else:
            self.send(resp)

    def collect_prompt_usage(self, sid: str, info: dict[str, Any]) -> dict[str, Any] | None:
        """Read Freehand's journal for this turn's completed model calls."""
        since = float(info.get("since", 0))
        for _ in range(25):
            usage = usage_from_calls(_journal_calls(sid, since))
            if usage is not None:
                return usage
            time.sleep(0.08)
        return None

    def emit_usage_update(self, sid: str, context: int, cost: float | None) -> None:
        window = self.window_for(sid, self.current_model(sid))
        used = context
        if used <= 0:
            return
        if window and used > window:
            used = window
        update: dict[str, Any] = {
            "sessionUpdate": "usage_update",
            "used": used,
        }
        if window:
            update["size"] = window
        if cost is not None:
            update["cost"] = {"amount": cost, "currency": "USD"}
        self.send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": sid, "update": update,
        }})

    def emit_prompt_usage(self, sid: str, info: dict[str, Any]) -> None:
        usage = self.collect_prompt_usage(sid, info)
        if usage is None:
            return
        cost = usage.pop("cost", None)
        self.emit_usage_update(sid, usage.pop("contextTokens", 0), cost)

    def kill_child(self) -> None:
        if os.name == "posix":
            try:
                os.killpg(self.child.pid, signal.SIGTERM)
                self.child.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self.child.pid, signal.SIGKILL)
                except OSError:
                    pass
        else:
            try:
                self.child.terminate()
                self.child.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    self.child.kill()
                except OSError:
                    pass

    def consume(self, raw: bytes) -> None:
        if len(raw) > MAX_BYTES:
            self.send(rpc_error(-32600, "ACP message exceeds 16 MiB."))
            return
        if not raw.strip():
            return
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self.send(rpc_error(-32700, "Parse error"))
            return
        if isinstance(msg, dict):
            self.handle(msg)

    def run(self) -> int:
        fd = sys.stdin.fileno()
        buffer = b""

        def stdin_reader() -> None:
            nonlocal buffer
            try:
                while not self.stopped.is_set():
                    chunk = os.read(fd, 1)
                    if not chunk:
                        break
                    if chunk == b"\n":
                        self.consume(buffer)
                        buffer = b""
                    else:
                        buffer += chunk
                if buffer:
                    self.consume(buffer)
            except (OSError, ValueError):
                pass
            finally:
                self.stopped.set()
                self.kill_child()

        threading.Thread(target=stdin_reader, name="freehand-acp-stdin", daemon=True).start()
        try:
            while not self.stopped.is_set():
                self.stopped.wait(0.2)
        except (KeyboardInterrupt, BrokenPipeError, OSError):
            pass
        finally:
            self.stopped.set()
            self.kill_child()
        return 0


def main() -> int:
    previous = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
    try:
        return Bridge().run()
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
