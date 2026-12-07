"""What the Krema chat screen shows for a question, kept with that question in the engine's record.

The screen sends ``krema_display`` with ``POST /v1/runs``: the text the user typed (the model may get it with
an added note), the attachments by id, name and kind, and where the message came from (``origin``, another
chat in ``from``, collaboration ``work``). Admission commits it with the turn, and the user row the turn
stores carries it in ``display_metadata`` beside the question id, so a screen that reads the engine's record
draws the question as it was sent. The model never reads it.
"""
import json

LIMIT = 16384
_KEYS = {"text", "attachments", "origin", "from", "work"}
_ATTACHMENT_KEYS = {"id", "name", "kind"}


def admit_krema_display(value):
    """``krema_display`` as sent -> the object stored with the question. ValueError names what is wrong."""
    if not isinstance(value, dict) or not value or set(value) - _KEYS:
        raise ValueError(f"'krema_display' must be an object with only {sorted(_KEYS)}")
    if not isinstance(value.get("text", ""), str) or not isinstance(value.get("origin", ""), str):
        raise ValueError("'krema_display.text' and 'krema_display.origin' must be text")
    for key in ("from", "work"):
        if key in value and not isinstance(value[key], dict):
            raise ValueError(f"'krema_display.{key}' must be an object")
    attachments = value.get("attachments", [])
    if not isinstance(attachments, list) or any(
            not isinstance(item, dict) or not item.keys() <= _ATTACHMENT_KEYS
            or not all(isinstance(item.get(key), str) for key in ("name", "kind"))
            or not isinstance(item.get("id", ""), str) for item in attachments):
        raise ValueError("'krema_display.attachments' items must be {id, name, kind}; previews stay in media storage")
    if len(json.dumps(value, ensure_ascii=False)) > LIMIT:
        raise ValueError(f"'krema_display' must be at most {LIMIT} characters")
    return value
