"""Handing files to the WaddleMail that is already running."""
from __future__ import annotations

import threading
import time

import pytest

pytest.importorskip("PySide6.QtNetwork")
from waddlemail import instance  # noqa: E402


@pytest.fixture
def listeners(qapp, monkeypatch, tmp_path):
    """Makes Listeners on a name of this test's own, and shuts them down afterwards."""
    monkeypatch.setattr(instance, "_name", lambda: f"waddlemail-test-{tmp_path.name}")
    made = []

    def make():
        made.append(instance.Listener())
        return made[-1]
    yield make
    for listener in made:
        listener._server.close()
        listener.deleteLater()
    qapp.processEvents()


def pump(app, seconds=1.0, until=lambda: False):
    end = time.time() + seconds
    while time.time() < end and not until():
        app.processEvents()
        time.sleep(0.01)


def test_nobody_listening(listeners):
    assert instance.send_to_running(["/x.eml"]) is False


def test_paths_reach_the_running_one(listeners, qapp):
    got = []
    listener = listeners()
    listener.pathsReceived.connect(got.append)
    assert listener.listening
    result = []  # (the sender waits for the connection while this side keeps listening)
    t = threading.Thread(target=lambda: result.append(
        instance.send_to_running(["/a/b c.eml", "/d.msg"])))
    t.start()
    pump(qapp, 3, until=lambda: bool(got))
    t.join()
    assert got == [["/a/b c.eml", "/d.msg"]] and result == [True]


def test_a_second_listener_leaves_the_first_alone(listeners):
    first = listeners()
    second = listeners()
    assert first.listening and not second.listening


def test_command_line_paths():
    out = instance.to_paths(["--x", "a.eml", "file:///tmp/b%20c.msg", ""])
    assert out[1:] == ["/tmp/b c.msg"] and out[0].endswith("/a.eml")
