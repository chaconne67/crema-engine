"""Crema's backup tool: "백업해 줘" in the chat makes the keyless backup Settings used to make."""
import json

import tools.crema_backup_tool as cb
from toolsets import resolve_toolset


def test_backs_up_without_secrets_into_the_named_folder(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr("hermes_cli.backup.run_backup", lambda args: seen.update(vars(args)) or True)
    out = json.loads(cb.crema_backup({"folder": str(tmp_path / "백업")}))
    assert out["complete"] is True
    assert out["path"].startswith(str(tmp_path / "백업")) and out["path"].endswith(".zip")
    assert (seen["output"], seen["no_secrets"], seen["keep"]) == (out["path"], True, 0)


def test_goes_to_documents_krema_backup_when_no_folder_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "documents_folder", lambda: tmp_path)
    monkeypatch.setattr("hermes_cli.backup.run_backup", lambda args: False)
    out = json.loads(cb.crema_backup({}))
    assert out["path"].startswith(str(tmp_path / "Crema 백업"))
    assert out["complete"] is False  # some files unreadable: the zip holds the rest


def test_a_backup_that_cannot_run_is_a_tool_error(tmp_path, monkeypatch):
    def busy(args):
        raise SystemExit(2)
    monkeypatch.setattr("hermes_cli.backup.run_backup", busy)
    assert "error" in json.loads(cb.crema_backup({"folder": str(tmp_path)}))


def test_krema_offers_it():
    assert "crema_backup" in resolve_toolset("hermes-api-server")


def test_the_server_schema_takes_no_folder_and_gives_a_link(monkeypatch):
    """Krema and Jabis refuse any argument and answer with download_url (stage5 2026-12-02)."""
    from tools.registry import registry
    overrides = registry.get_entry("crema_backup").dynamic_schema_overrides
    monkeypatch.delenv("SERVICE_DIR", raising=False)
    assert overrides() == {}
    assert "folder" in registry.get_schema("crema_backup")["parameters"]["properties"]
    monkeypatch.setenv("SERVICE_DIR", "/srv/service")
    server = overrides()
    assert server["parameters"] == {"type": "object", "properties": {}}
    assert "download_url" in server["description"] and "this computer" not in server["description"]
