"""One WaddleMail at a time, for opening files: `waddlemail message.eml` (or double-clicking
one in the file manager) hands the files to the WaddleMail already running instead of
starting a second one. A plain start never hands over: it just becomes the one to listen."""
from __future__ import annotations

import getpass
import json
import os
from urllib.parse import unquote, urlparse

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

TIMEOUT_MS = 1500


def _name() -> str:
    try:
        user = getpass.getuser()
    except Exception:
        user = str(os.getuid()) if hasattr(os, "getuid") else "user"
    return f"waddlemail-{user}"


def to_paths(args: list[str]) -> list[str]:
    """Files named on the command line (or file:// links, as a file manager passes them), as
    absolute paths."""
    out = []
    for arg in args:
        if arg.startswith("file:"):
            arg = unquote(urlparse(arg).path)
        if arg and not arg.startswith("-"):
            out.append(os.path.abspath(arg))
    return out


def send_to_running(paths: list[str]) -> bool:
    """Give `paths` to a running WaddleMail; False if there is none (or it didn't answer)."""
    sock = QLocalSocket()
    sock.connectToServer(_name())
    if not sock.waitForConnected(TIMEOUT_MS):
        return False
    sock.write(json.dumps(paths).encode("utf-8") + b"\n")
    ok = sock.waitForBytesWritten(TIMEOUT_MS)
    sock.disconnectFromServer()
    return ok


class Listener(QObject):
    """Receives paths from later starts: pathsReceived(list of paths). A start that only
    looks whether anyone is listening (and sends nothing) is ignored."""
    pathsReceived = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._connection)
        probe = QLocalSocket()
        probe.connectToServer(_name())
        if probe.waitForConnected(200):  # another WaddleMail is already the one to ask
            probe.abort()
            self.listening = False
            return
        QLocalServer.removeServer(_name())  # (a dead one's leftover)
        self.listening = self._server.listen(_name())

    def _connection(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            sock.setParent(self)
            buf = bytearray()

            def read(sock=sock, buf=buf):
                buf.extend(bytes(sock.readAll()))
                if b"\n" in buf or len(buf) > 1_000_000:
                    self._done(sock, bytes(buf))
            sock.readyRead.connect(read)
            sock.disconnected.connect(lambda sock=sock, buf=buf: self._done(sock, bytes(buf)))
            sock.errorOccurred.connect(lambda *_a, sock=sock: sock.deleteLater())
            read()

    def _done(self, sock: QLocalSocket, data: bytes) -> None:
        if getattr(sock, "_handled", False):
            return
        sock._handled = True
        try:
            paths = json.loads(data.decode("utf-8") or "[]")
            paths = [p for p in paths if isinstance(p, str)]
        except ValueError:
            paths = []
        sock.deleteLater()
        if paths:
            self.pathsReceived.emit(paths)
