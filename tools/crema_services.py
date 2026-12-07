"""Crema: the services the agent works in through their MCP server — the ones Settings → 부가 기능 연동 lists and
any other the user gives the address of in a chat (기타 서비스). One way in for both (start): the server is added,
its sign-in, when it asks for one, opens in the user's browser and is followed until done, and the engine attaches
it (sync_services); a sign-in that fails or is cancelled takes it off again. Settings follows the job through the
settings API (crema_engine.py); the agent's crema_services tool asks the user once, then waits for it.
"""
from __future__ import annotations

import ipaddress
import json
import os
import socket
from urllib.parse import urlsplit
import re
import threading
import time
import uuid
import webbrowser
from typing import Any, Dict

import httpx

from tools.registry import registry, tool_error
from crema_startup import product_name

# The engine's settings API, which runs the sign-in (the MCP router's flow and the address the sign-in page comes
# back to): {"port", "token"}, set by crema_engine.py once it listens.
SETTINGS: Dict[str, Any] = {}
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
WAIT_S = 360  # a sign-in left open runs out in the engine after 300s

_jobs: Dict[str, dict] = {}
_lock = threading.Lock()


def sync_services() -> None:
    """The live services in step with the config list (mcp_servers), as the gateway's reconcile keeps them: one
    added is connected and its tools offered, one removed or turned off is cut off, and the sign-in (mcp-tokens/)
    of one removed is forgotten, so removing leaves nothing behind. Run at start and after each change, so a failed
    earlier try does not make it wait out a retry delay. No sign-in window opens from here: start() leads it."""
    from hermes_cli.mcp_config import _get_mcp_servers
    from hermes_constants import get_hermes_home
    from tools.mcp_oauth import suppress_interactive_oauth
    from tools.mcp_oauth_manager import get_manager
    from tools.mcp_tool_common import _core
    from tools.mcp_tool_discovery import reconcile_mcp_servers_with_config
    from tools.mcp_tool_lifecycle import _clear_connect_cooldowns

    with _core._lock:
        _clear_connect_cooldowns()
    with suppress_interactive_oauth():
        reconcile_mcp_servers_with_config()
    signed_in = {path.name.split(".")[0] for path in (get_hermes_home() / "mcp-tokens").glob("*.json")}
    for name in signed_in - set(_get_mcp_servers()):
        get_manager().remove(name)


def listing() -> list:
    """Every connected service: its engine name, the name shown (title), its address and whether it is on."""
    from hermes_cli.mcp_config import _get_mcp_servers
    from tools.mcp_tool_common import mcp_server_enabled

    return [{"name": name, "title": cfg.get("title") or name, "url": cfg.get("url", ""), "enabled": mcp_server_enabled(cfg)}
            for name, cfg in sorted(_get_mcp_servers().items())]


def _api(method: str, path: str) -> dict:
    if SETTINGS.get("request"):
        return SETTINGS["request"](method, path)
    response = httpx.request(method, f"http://127.0.0.1:{SETTINGS['port']}{path}",
                             headers={"X-Hermes-Session-Token": SETTINGS["token"]}, timeout=60)
    response.raise_for_status()
    return response.json()


def _asks_sign_in(url: str) -> bool:
    """Whether the server turns away an MCP hello without a sign-in (401, as the MCP spec has a server that wants
    OAuth answer; any refusal counts, so a server that refuses otherwise is asked to sign in, not left dead)."""
    hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": product_name(), "version": "1"}}}
    response = httpx.post(url, json=hello, headers={"Accept": "application/json, text/event-stream"}, timeout=20)
    return not response.is_success


def snapshot(job: dict) -> dict:
    keys = ("id", "name", "status", "error")
    if job.get("profile_connection"):
        keys += ("authorization_url",)
    return {key: job[key] for key in keys}


def _home() -> str:
    from hermes_constants import get_hermes_home
    return str(get_hermes_home().resolve())


def validate_public_url(url: str) -> None:
    """Connections supplied by users cannot target this server's private network."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError("a public https address without credentials is required")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    except (OSError, ValueError):
        raise ValueError("service address could not be resolved") from None
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("private service addresses are not allowed")


def start(name: str, url: str, title: str = "") -> dict:
    """Connect the service at `url` as `name` in the background: {id, name, status: "signing_in", error}; follow
    it with job_state(). Raises ValueError for a name or address it cannot take."""
    from hermes_cli.mcp_config import _get_mcp_servers
    from crema_startup import connection_policy

    policy = connection_policy()
    if not policy.get("mcp", True):
        raise ValueError("service connections are disabled")
    profile_connection = policy.get("source", "profile" if os.environ.get("SERVICE_DIR") else "local") == "profile"
    name, url, title = name.strip().lower(), url.strip(), title.strip()
    if not NAME.match(name):
        raise ValueError("name: lowercase letters, digits and '-', up to 40")
    if not url.startswith("https://"):
        raise ValueError("the address must start with https://")
    if profile_connection:
        validate_public_url(url)
    if name in _get_mcp_servers():
        raise ValueError(f"'{name}' is connected already")
    with _lock:
        if any(other["home"] == _home() and other["name"] == name and other["status"] == "signing_in" for other in _jobs.values()):
            raise ValueError(f"'{name}' is being connected already")
        job = {"id": uuid.uuid4().hex, "name": name, "status": "signing_in", "error": "", "flow": None,
               "cancelled": False, "home": _home(), "authorization_url": "", "profile_connection": profile_connection}
        _jobs[job["id"]] = job
    from agent.memory_provider import spawn_context_thread
    spawn_context_thread(target=_connect, args=(job, url, title), name=f"krema-service-{name}").start()
    return snapshot(job)


def _connect(job: dict, url: str, title: str) -> None:
    from hermes_cli.mcp_config import _remove_mcp_server, _save_mcp_server

    name = job["name"]
    profile_connection = job.get("profile_connection", bool(os.environ.get("SERVICE_DIR")))
    try:
        sign_in = _asks_sign_in(url)
        config = {"url": url, **({"auth": "oauth"} if sign_in else {}), **({"title": title} if title else {})}
        if sign_in and profile_connection:
            origin = os.environ.get("PUBLIC_ORIGIN", "").rstrip("/")
            if not origin.startswith("https://"):
                raise ValueError("service_public_origin_required")
            config["oauth"] = {"redirect_uri": origin + "/engine/api/mcp/oauth/callback/" + name}
        if not _save_mcp_server(name, config):
            raise RuntimeError("the engine refused this address")
        if sign_in:
            flow = _api("POST", f"/api/mcp/servers/{name}/auth")
            job["flow"] = flow.get("flow_id")
            opened = False
            while flow.get("status") != "approved":
                if flow.get("status") == "error" or job["cancelled"]:
                    raise RuntimeError(flow.get("error") or "not signed in")
                if flow.get("authorization_url") and not opened:
                    opened = True
                    job["authorization_url"] = flow["authorization_url"]
                    if not profile_connection:
                        webbrowser.open(flow["authorization_url"])
                time.sleep(1)
                flow = _api("GET", f"/api/mcp/oauth/flows/{job['flow']}")
        if job["cancelled"]:
            raise RuntimeError("cancelled")
        sync_services()
        if profile_connection:
            from tools.mcp_tool_discovery import get_mcp_status
            live = next((item for item in get_mcp_status() if item["name"] == name), {})
            if live.get("status") != "connected":
                raise RuntimeError("service did not connect")
        job["status"] = "done"
    except Exception as exc:
        # A sign-in left waiting would hold the service in the engine ("already in progress") for minutes.
        if job["flow"]:
            try:
                _api("DELETE", f"/api/mcp/oauth/flows/{job['flow']}")
            except Exception:
                pass
        try:
            _remove_mcp_server(name)
            sync_services()
        finally:
            job["error"] = "connection_failed" if profile_connection else str(exc)
            job["status"] = "cancelled" if job["cancelled"] else "failed"
        if not job["cancelled"]:
            from tools import crema_failures

            crema_failures.failed("connect.service", exc)


def job_state(job_id: str) -> dict | None:
    found = _jobs.get(job_id)
    return snapshot(found) if found and found["home"] == _home() else None


def cancel(job_id: str) -> None:
    """_connect sees it on its next look at the sign-in and takes the service off."""
    if job_state(job_id) is not None:
        _jobs[job_id]["cancelled"] = True


def remove(name: str) -> bool:
    """Take the service off and forget its sign-in on this PC; False when there is none by that name."""
    from hermes_cli.mcp_config import _remove_mcp_server

    removed = _remove_mcp_server(name)
    sync_services()
    return removed


def set_enabled(name: str, on: bool) -> bool:
    """Turn a service on or off; off, the agent no longer has its tools, and its sign-in stays for turning it on."""
    from hermes_cli.config import load_config, save_config

    config = load_config()
    servers = config.get("mcp_servers") or {}
    if name not in servers:
        return False
    servers[name]["enabled"] = bool(on)
    save_config(config)
    sync_services()
    return True


# Crema (stage5 2026-12-02): what to do next, on the error itself instead of in the description.
ADDRESS_NEXT = "Ask the user for the service's public https MCP address."
START_NEXT = {
    "service connections are disabled": "This account cannot connect services; tell the user.",
    "the address must start with https://": ADDRESS_NEXT,
    "a public https address without credentials is required": ADDRESS_NEXT,
    "service address could not be resolved": ADDRESS_NEXT,
    "private service addresses are not allowed": ADDRESS_NEXT,
}


def _start_next(message: str) -> str:
    if message.endswith("is connected already"):
        return "list shows it; remove it first only if the user wants it connected again."
    return START_NEXT.get(message, "")


def crema_services(args: Dict[str, Any], **_: Any) -> str:
    from tools.approval_prompt import ask_once

    action = args.get("action")
    if action == "status":
        state = job_state(str(args.get("job") or ""))
        return json.dumps(state) if state else tool_error("no such connection",
                                                          next="Use the id connect returned in this chat.")
    if action == "list":
        return json.dumps({"services": listing()}, ensure_ascii=False)
    name = str(args.get("name") or "").strip().lower()
    if action == "remove":
        if not name:
            return tool_error("remove needs the service's name")
        return json.dumps({"removed": True}) if remove(name) else tool_error(
            f"No service '{name}'.", next="list shows the connected ones.")
    if action != "connect":
        return tool_error("action must be list, connect, remove or status")
    url, title = str(args.get("url") or "").strip(), str(args.get("title") or "").strip()
    # The approval card shows "<description> — <command>" to the user (the app's renderApproval).
    why = ask_once(url, f"{title or name} 연결", "crema_service_connect")
    if why is not None:
        return tool_error(f"BLOCKED: connecting {url} {why} Do NOT retry it unless the user asks again.")
    try:
        started = start(name, url, title)
    except ValueError as exc:
        hint = _start_next(str(exc))
        return tool_error(str(exc), **({"next": hint} if hint else {}))
    deadline = time.monotonic() + WAIT_S
    while (state := job_state(started["id"]))["status"] == "signing_in" and time.monotonic() < deadline:
        if state.get("authorization_url"):
            return json.dumps(state)
        time.sleep(1)
    if state["status"] != "done":
        cancel(started["id"])
        return tool_error(f"not connected: {state['error'] or 'the sign-in was not finished in time'}",
                          next="The sign-in was not finished or the server refused; a server that needs an API key "
                               "cannot be connected. Ask the user whether to try again.")
    from tools.mcp_tool_discovery import get_mcp_status

    live = next((entry for entry in get_mcp_status() if entry["name"] == state["name"]), {})
    return json.dumps({"connected": state["name"], "status": live.get("status"), "tools": live.get("tools", 0)})


# Crema (stage5 2026-12-02): on Krema and Jabis (a profile connection) no browser opens on the server: connect gives
# the sign-in link back; Krema Local opens the sign-in in the user's browser and waits.
LEAD = "Connect an MCP service from an address the user gives, or list or remove one. "
CONNECT = "connect: when the user gives an https MCP address and asks to connect it; the user approves it on a card"
PROFILE_SIGN_IN = ("If the service needs a sign-in, the result is a signing_in job with authorization_url: give the "
                   "user that link, and after they sign in check the job with status. ")
LOCAL_SIGN_IN = (", then signs in on the page that opens in their browser if the service asks; this call returns once "
                 "connected or failed. ")
REST = ("Its tools are offered from the next message, not in this reply. list: connected services and whether each is "
        "on. remove: take one off.")
PROFILE_DESCRIPTION = LEAD + CONNECT + ". " + PROFILE_SIGN_IN + REST
LOCAL_DESCRIPTION = LEAD + CONNECT + LOCAL_SIGN_IN + REST


def _profile_connection() -> bool:
    from crema_startup import connection_policy
    return connection_policy().get("source", "profile" if os.environ.get("SERVICE_DIR") else "local") == "profile"


def _schema_overrides() -> Dict[str, Any]:
    return {"description": PROFILE_DESCRIPTION} if _profile_connection() else {}


registry.register(
    name="crema_services", toolset="crema_services", emoji="🔌",
    schema={"name": "crema_services",
            "description": LOCAL_DESCRIPTION,
            "parameters": {"type": "object", "properties": {
                "action": {"type": "string", "enum": ["list", "connect", "remove", "status"]},
                "job": {"type": "string", "description": "status: the job id connect returned."},
                "name": {"type": "string", "description": "connect, remove: short name in lowercase letters, digits "
                                                          "and '-'."},
                "title": {"type": "string", "description": "connect: the name shown to the user, in their language."},
                "url": {"type": "string", "description": "connect: the https address the user gave."},
            }, "required": ["action"]}},
    handler=crema_services,
    dynamic_schema_overrides=_schema_overrides,
)
