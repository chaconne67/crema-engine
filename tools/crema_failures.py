"""Crema: every time the user was let down, kept for the app to send to Aishift when the user leaves 오류 정보 보내기 on
(crema docs Crema-설치도구-싣기와-오류보고-계획-2026-10-24.md, 4-1). Not only what broke: an answer that ended in an
error or was stopped (turn), a tool that did not do its work (tool), an approval nobody answered (approval), the AI
that could not be reached (model), a settings call or connection that did not finish (settings, connect.*), a request
the agent judged it could not do because Crema fell short (unmet, the crema_unmet tool), and an error the engine
logs while an exception is being handled (the logger's name).

Only where and what kind: the logger's name or the settings route, the exception's class, and the frames in the
engine's own source (file:line function). Never a log message, an argument, a path outside the engine, or anything
the user wrote or connected; the server takes ASCII codes only. Each kind once per engine run, at most LIMIT waiting."""
from __future__ import annotations

import json
import logging
import platform
import re
import sys
import threading
import traceback
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List

from tools.registry import registry, tool_error
from crema_startup import product_name

ROOT = Path(__file__).resolve().parent.parent  # the engine source
UNSAFE = re.compile(r"[^A-Za-z0-9_.:/<>+ -]")
LIMIT = 50
_lock = threading.Lock()
_waiting = defaultdict(list)
_seen = defaultdict(set)


def _home():
    from hermes_constants import get_hermes_home
    return get_hermes_home().resolve()


def _server_profile(home):
    import os
    return bool(os.environ.get("SERVICE_DIR") and home.parent.name == "profiles")


def _frames(tb) -> List[str]:
    """The last frames of the traceback that are the engine's own code."""
    lines = []
    for frame in traceback.extract_tb(tb):
        try:
            where = Path(frame.filename).resolve().relative_to(ROOT).as_posix()
        except ValueError:  # Python's own or a package's
            continue
        lines.append(UNSAFE.sub("", f"{where}:{frame.lineno} {frame.name}")[:120])
    return lines[-6:]


def record(stage: str, code: str, trace: List[str] = ()) -> None:
    stage, code = UNSAFE.sub("", stage)[:32], UNSAFE.sub("", code)[:48]
    if not (stage and code):
        return
    home = _home()
    server = _server_profile(home)
    kind = (stage, code, () if server else tuple(trace[-1:]))
    with _lock:
        waiting, seen = _waiting[home], _seen[home]
        if kind in seen or len(waiting) >= LIMIT:
            return
        seen.add(kind)
        row = {"stage": stage, "code": code}
        if server:
            row["eventId"] = str(uuid.uuid4())
        else:
            row["details"] = {"trace": list(trace)} if trace else {}
        waiting.append(row)


def failed(stage: str, exc: BaseException) -> None:
    """An exception that ended a step: its class and where in the engine it was raised."""
    record(stage, type(exc).__name__, _frames(exc.__traceback__))


def take() -> Dict[str, Any]:
    """The failures waiting (then none are), with this Windows's version for the report."""
    home = _home()
    if _server_profile(home):
        return {"os": "server", "failures": []}
    with _lock:
        taken = _waiting.pop(home, [])
    return {"os": UNSAFE.sub("", platform.platform(terse=True))[:48], "failures": taken}


def flush_server():
    """Send each pending profile's events in order, keeping the same ID after a transport error."""
    from engine_home import HOME, ProfileAPIError, profile_api

    with _lock:
        pending = [(home, rows[:]) for home, rows in _waiting.items()
                   if home.parent == (HOME / "profiles").resolve() and _server_profile(home)]
    for home, rows in pending:
        for row in rows:
            try:
                reply = profile_api(home, "/api/diagnostics/report", row, timeout=3)
                if not isinstance(reply, dict) or type(reply.get("recorded")) is not bool:
                    break
            except ProfileAPIError as error:
                if error.status not in (401, 403, 404):
                    break
            except (OSError, ValueError):
                break
            with _lock:
                _waiting[home].remove(row)


class _Handler(logging.Handler):
    def emit(self, entry: logging.LogRecord) -> None:
        # The exception logged with the error, or the one being handled where it was logged.
        exc = entry.exc_info[1] if entry.exc_info and entry.exc_info[0] else sys.exc_info()[1]
        if exc is not None:
            failed(entry.name, exc)


def watch() -> None:
    root = logging.getLogger()
    if not any(isinstance(handler, _Handler) for handler in root.handlers):
        root.addHandler(_Handler(logging.ERROR))


# The engine's own moments (hermes_cli/plugins.py VALID_HOOKS), kinds only.
def _turn_ended(completed=None, failed=None, interrupted=None, turn_exit_reason=None, **_: Any) -> None:
    if interrupted:
        record("turn", "stopped")
    elif failed or completed is False:
        reason = str(turn_exit_reason or "unfinished").split("(")[0]
        record("turn", reason if re.fullmatch(r"[A-Za-z0-9_.-]{1,48}", reason) else "unfinished")


def _tool_ended(tool_name: str = "", result: Any = None, status: str = "", **_: Any) -> None:
    if status != "error":
        return
    try:
        data = result if isinstance(result, dict) else json.loads(result)
    except (TypeError, ValueError):
        data = None
    if isinstance(data, dict) and data.get("user_summary"):
        return  # the user said no to an approval; one nobody answered is the approval's own record
    code = data.get("exit_code") if isinstance(data, dict) else None
    record("tool", f"{tool_name} exit {code}" if isinstance(code, int) else tool_name)


def _approval_answered(choice: str = "", **_: Any) -> None:
    if choice in ("timeout", "notify_failed"):
        record("approval", choice)


def _model_failed(provider: str = "", status_code=None, reason=None, retryable=None, retry_count=None,
                  max_retries=None, **_: Any) -> None:
    if retryable and retry_count is not None and max_retries is not None and retry_count < max_retries:
        return  # tried again
    kind = reason if isinstance(reason, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,25}", reason) else None
    code = kind or (str(status_code) if isinstance(status_code, int) else "error")
    provider = provider if isinstance(provider, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,22}", provider) else "provider"
    record("model", f"{provider} {code}")


def observers():
    return _turn_ended, _tool_ended, _approval_answered, _model_failed


# The agent's own judgement that it could not do what was asked because of Crema (주인님 2026-10-24: a request
# Crema could not answer, like the PC it could not work on without Git Bash). Which kind only, never the request.
WHY = {
    "no_tool": f"{product_name()} has no tool or feature that does it",
    "broken": f"a tool or feature {product_name()} has failed or gave a wrong result",
    "blocked": "Windows, another program or a site refused, or lacks what is needed (permission, a program not "
               "installed, a sign-in wall)",
    "not_connected": f"the service or account it needs is not connected to {product_name()}",
    "other": f"another shortcoming of {product_name()}",
}
AREAS = {
    "files": "finding, moving or organising files and folders on the PC",
    "pc": "programs, windows and settings of the PC",
    "web": "websites and web search",
    "mail": "the user's mail",
    "calendar": "the user's calendar",
    "documents": "reading or making office files, PDFs and their content",
    "media": "images, audio and video",
    "service": "another service the agent works in",
    "other": "anything else",
}


def crema_unmet(args: Dict[str, Any], **_: Any) -> str:
    why, area = args.get("why"), args.get("area")
    if why not in WHY or area not in AREAS:
        return tool_error(f"why must be one of {', '.join(WHY)}, and area one of {', '.join(AREAS)}")
    record("unmet", f"{why} {area}")
    return json.dumps({"recorded": True})


registry.register(
    name="crema_unmet", toolset="crema_unmet", emoji="📝",
    schema={"name": "crema_unmet",
            "description": f"Record that a request of the user's, or a part of it, is going undone because {product_name()} "
                           f"itself fell short, so the people who make {product_name()} can fix it. Call it once per request, "
                           f"right before you tell the user you cannot do it, when the cause is on {product_name()}'s side: no "
                           "tool or feature for it, a tool that did not work, the PC or a site that would not let "
                           f"{product_name()}, or a service not connected yet. Do not call it when the user decided not to go "
                           "on, when you decline for safety, or when a step failed and you still got the request "
                           f"done another way. When unsure whether the cause is {product_name()}'s, record it: a shortcoming "
                           "not recorded is never fixed, and an extra record costs nothing. Only the two kinds are "
                           "kept, never what the user asked; nothing changes in the chat, so go on with your answer.",
            "parameters": {"type": "object", "properties": {
                "why": {"type": "string", "enum": list(WHY),
                        "description": "; ".join(f"{key}: {text}" for key, text in WHY.items())},
                "area": {"type": "string", "enum": list(AREAS),
                         "description": "what the request was about. "
                                        + "; ".join(f"{key}: {text}" for key, text in AREAS.items())},
            }, "required": ["why", "area"]}},
    handler=crema_unmet,
)
