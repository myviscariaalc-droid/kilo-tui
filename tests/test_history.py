import stat

import pytest

from kilo_tui.history import History, Turn, conversation


def test_restores_complete_turns_and_exports_without_replacing_files(tmp_path):
    history = History(tmp_path)
    history.add(Turn("Hello", "Hi.", "test/free", "trace", True, "stop", 3))
    restored = History(tmp_path).load()
    assert restored == [Turn("Hello", "Hi.", "test/free", "trace", True, "stop", 3)]
    messages = conversation(restored, "Again")
    assert [message["content"] for message in messages] == ["Hello", "Hi.", "Again"]

    path = history.export(restored)
    assert "Hi." in path.read_text()
    assert "trace" not in path.read_text()
    if hasattr(stat, "S_IRWXG"):
        assert not path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO)
    with pytest.raises(FileExistsError):
        history.export(restored, path)
    history.clear()
    assert History(tmp_path).load() == []
