"""Crema: the note compaction adds to the system prompt (agent/context_compressor.py _assemble_head)."""
from unittest.mock import patch

from agent.context_compressor import ContextCompressor


def _head(system):
    with patch("agent.context_compressor.get_model_context_length", return_value=100000):
        compressor = ContextCompressor(model="test", quiet_mode=True)
    return compressor, compressor._assemble_head([{"role": "system", "content": system}], 1)[0]["content"]


def test_compaction_note_lets_the_latest_words_win_over_memory():
    compressor, head = _head("SYSTEM")
    assert head == "SYSTEM\n\n" + compressor._COMPRESSION_NOTE
    assert "fully authoritative" not in head
    assert "those win" in head


def test_a_prompt_saved_with_the_old_note_gets_no_second_note():
    old = "SYSTEM\n\n" + ContextCompressor._OLD_COMPRESSION_NOTE
    assert _head(old)[1] == old
    current = "SYSTEM\n\n" + ContextCompressor._COMPRESSION_NOTE
    assert _head(current)[1] == current
