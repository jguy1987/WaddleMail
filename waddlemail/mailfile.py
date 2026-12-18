"""Reading mail saved as a file: .eml (MIME text) and .msg (Outlook's compound file), for
showing them in a window of their own (no Qt imports; unit-testable).

load() gives a MailFile: who, when, the body (HTML if there is one), the attachments and the
pictures the body links to with cid:. A message attached to a message (.eml inside .eml, or
Outlook's embedded message in a .msg) comes out as an attachment holding an .eml, so it
opens in turn.
"""
from __future__ import annotations

import datetime as dt
import email
import email.policy
import mimetypes
import re
import struct
from dataclasses import dataclass, field
from email.message import EmailMessage, Message
from email.utils import formataddr, getaddresses, parsedate_to_datetime

from .inline import cid_key, cid_refs

MAIL_EXTENSIONS = (".eml", ".msg")
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
MAX_DEPTH = 8  # messages inside messages: more than this is a bomb, not mail


class MailFileError(Exception):
    pass


@dataclass
class FileAttachment:
    name: str
    content_type: str
    data: bytes


@dataclass
class MailFile:
    subject: str = ""
    sender: tuple[str, str] = ("", "")          # (name, address)
    to: list[tuple[str, str]] = field(default_factory=list)
    cc: list[tuple[str, str]] = field(default_factory=list)
    bcc: list[tuple[str, str]] = field(default_factory=list)
    date: dt.datetime | None = None
    body_type: str = "text"                     # "html" or "text"
    body: str = ""
    attachments: list[FileAttachment] = field(default_factory=list)
    inline: dict[str, tuple[str, bytes]] = field(default_factory=dict)  # cid_key -> (type, data)


def is_mail_file(name: str) -> bool:
    return name.lower().endswith(MAIL_EXTENSIONS)


def load(source: str | bytes, depth: int = 0) -> MailFile:
    """A message from a file's path or its bytes; .msg is told from .eml by its first bytes."""
    if depth > MAX_DEPTH:
        raise MailFileError("Messages are nested too deeply")
    if isinstance(source, str):
        try:
            with open(source, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            raise MailFileError(f"Couldn't read the file: {exc.strerror or exc}") from exc
    else:
        data = source
    if not data.strip():
        raise MailFileError("The file is empty")
    try:
        if data.startswith(OLE_MAGIC):
            return _load_msg(data, depth)
        return _load_eml(data, depth)
    except MailFileError:
        raise
    except Exception as exc:  # a damaged file: say so, rather than fail in the parser
        raise MailFileError(f"This doesn't look like a readable message ({exc})") from exc


def safe_name(name: str, fallback: str = "attachment") -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name or "").strip(" .")
    return name[:150] or fallback


def eml_name(subject: str) -> str:
    return safe_name(subject, "message") + ".eml"


def with_eml(name: str) -> str:
    """`name`, as the name of an attached message: ending in .eml (or .msg)."""
    return name if is_mail_file(name) else name + ".eml"


# -- .eml ------------------------------------------------------------------------------------
def _addresses(msg: Message, *names: str) -> list[tuple[str, str]]:
    values = []
    for n in names:
        values += [str(v) for v in msg.get_all(n, [])]
    return [(name or addr, addr) for name, addr in getaddresses(values) if addr or name]


def _leaves(part: Message):
    """The parts that hold something (not the multiparts around them); an attached message
    is one part, not looked into."""
    if part.get_content_type() != "message/rfc822" and part.is_multipart():
        for child in part.iter_parts():
            yield from _leaves(child)
    else:
        yield part


def _text_of(part: Message) -> str:
    try:
        return part.get_content()
    except Exception:  # unknown charset, bad encoding
        payload = part.get_payload(decode=True) or b""
        return payload.decode(part.get_content_charset() or "utf-8", errors="replace")


def _load_eml(data: bytes, depth: int) -> MailFile:
    msg = email.message_from_bytes(data, policy=email.policy.default)
    if not msg.keys():
        raise MailFileError("This doesn't look like an email message (no headers)")
    out = MailFile(subject=str(msg.get("subject", "") or ""))
    sender = _addresses(msg, "from")
    out.sender = sender[0] if sender else ("", "")
    out.to, out.cc, out.bcc = (_addresses(msg, h) for h in ("to", "cc", "bcc"))
    try:
        out.date = parsedate_to_datetime(str(msg["date"]))
    except (TypeError, ValueError, IndexError):
        out.date = None

    body_part = msg.get_body(("html", "plain")) if isinstance(msg, EmailMessage) else None
    if body_part is not None:
        out.body_type = "html" if body_part.get_content_subtype() == "html" else "text"
        out.body = _text_of(body_part)
    wanted = cid_refs(out.body) if out.body_type == "html" else set()

    for part in _leaves(msg):
        if part is body_part:
            continue
        ctype = part.get_content_type()
        name = part.get_filename()
        disposition = part.get_content_disposition()
        if ctype == "message/rfc822":
            payload = part.get_payload()
            inner = payload[0] if isinstance(payload, list) and payload else None
            raw = inner.as_bytes(policy=email.policy.default) if inner is not None else b""
            subject = str(inner.get("subject", "")) if inner is not None else ""
            out.attachments.append(FileAttachment(
                with_eml(safe_name(name, "")) if name else eml_name(subject),
                "message/rfc822", raw))
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        cid = part.get("content-id")
        if cid and cid_key(str(cid)) in wanted and ctype.startswith("image/"):
            out.inline[cid_key(str(cid))] = (ctype, payload)
            continue
        if ctype in ("text/plain", "text/html") and not name and disposition != "attachment":
            continue  # another version of the body, or a piece of it
        if not name:
            ext = mimetypes.guess_extension(ctype) or ".bin"
            name = "attachment" + ext
        out.attachments.append(FileAttachment(safe_name(name), ctype, payload))
    return out


# -- .msg ------------------------------------------------------------------------------------
# Property ids (MS-OXPROPS) of the ones used here.
P_SUBJECT, P_BODY, P_HTML, P_RTF = 0x0037, 0x1000, 0x1013, 0x1009
P_SENDER_NAME, P_SENDER_ADDR, P_SENDER_TYPE, P_SENDER_SMTP = 0x0C1A, 0x0C1F, 0x0C1E, 0x5D01
P_DISPLAY_TO, P_DISPLAY_CC, P_HEADERS = 0x0E04, 0x0E03, 0x007D
P_RECIP_NAME, P_RECIP_SMTP, P_RECIP_ADDR, P_RECIP_TYPE = 0x3001, 0x39FE, 0x3003, 0x0C15
P_ATTACH_DATA, P_ATTACH_LONG, P_ATTACH_SHORT, P_ATTACH_MIME = 0x3701, 0x3707, 0x3704, 0x370E
P_ATTACH_CID, P_ATTACH_METHOD = 0x3712, 0x3705
P_CODEPAGE, P_INTERNET_CP = 0x3FFD, 0x3FDE
T_LONG, T_BOOL, T_TIME = 0x0003, 0x000B, 0x0040
ATTACH_BY_VALUE, ATTACH_EMBEDDED_MSG = 1, 5


def _filetime(value: int) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(microseconds=value // 10)
    except OverflowError:
        return None


class _Storage:
    """One storage of a .msg (the message, a recipient, an attachment, an embedded message):
    its properties by id."""

    def __init__(self, ole, prefix: str, header: int):
        self.ole, self.prefix = ole, prefix
        self.fixed: dict[int, tuple[int, int]] = {}   # id -> (type, 8 value bytes as int)
        raw = self._stream("__properties_version1.0") or b""
        for pos in range(header, len(raw) - 15, 16):
            tag, _flags, value = struct.unpack_from("<IIQ", raw, pos)
            self.fixed[tag >> 16] = (tag & 0xFFFF, value)
        cp = self.fixed.get(P_CODEPAGE, (0, 0))[1] & 0xFFFFFFFF
        self.codepage = _codec(cp) or "cp1252"

    def _stream(self, name: str) -> bytes | None:
        path = (self.prefix + name).strip("/")
        return self.ole.openstream(path).read() if self.ole.exists(path) else None

    def binary(self, pid: int) -> bytes | None:
        for kind in ("0102", "001F", "001E"):
            data = self._stream(f"__substg1.0_{pid:04X}{kind}")
            if data is not None:
                return data
        return None

    def text(self, pid: int) -> str | None:
        data = self._stream(f"__substg1.0_{pid:04X}001F")
        if data is not None:
            return data.decode("utf-16-le", errors="replace").rstrip("\x00")
        data = self._stream(f"__substg1.0_{pid:04X}001E")
        if data is not None:
            return data.decode(self.codepage, errors="replace").rstrip("\x00")
        return None

    def number(self, pid: int) -> int | None:
        found = self.fixed.get(pid)
        return None if found is None else found[1] & 0xFFFFFFFF

    def time(self, pid: int) -> dt.datetime | None:
        found = self.fixed.get(pid)
        return _filetime(found[1]) if found and found[0] == T_TIME else None


def _codec(codepage: int) -> str | None:
    if not codepage:
        return None
    name = "utf-8" if codepage == 65001 else f"cp{codepage}"
    try:
        "".encode(name)
    except LookupError:
        return None
    return name


def _load_msg(data: bytes, depth: int, prefix: str = "", header: int = 32) -> MailFile:
    try:
        import olefile
    except ImportError as exc:
        raise MailFileError("Opening .msg files needs the olefile package") from exc
    ole = olefile.OleFileIO(data) if isinstance(data, bytes) else data
    try:
        return _read_msg(ole, depth, prefix, header)
    finally:
        if isinstance(data, bytes):
            ole.close()


def _read_msg(ole, depth: int, prefix: str, header: int) -> MailFile:
    if not ole.exists(prefix + "__properties_version1.0"):
        raise MailFileError("This doesn't look like an Outlook message")
    top = _Storage(ole, prefix, header)
    out = MailFile(subject=top.text(P_SUBJECT) or "")
    headers = None
    raw_headers = top.text(P_HEADERS)
    if raw_headers:
        headers = email.message_from_string(raw_headers, policy=email.policy.default)

    # who it's from: the SMTP address (not an Exchange DN), else the headers'
    addr = top.text(P_SENDER_SMTP) or ""
    if not addr:
        raw_addr = top.text(P_SENDER_ADDR) or ""
        if "@" in raw_addr and (top.text(P_SENDER_TYPE) or "SMTP").upper() == "SMTP":
            addr = raw_addr
    name = top.text(P_SENDER_NAME) or ""
    if not addr and headers is not None:
        found = _addresses(headers, "from")
        if found:
            name, addr = name or found[0][0], found[0][1]
    out.sender = (name or addr, addr)

    out.date = top.time(0x0039) or top.time(0x0E06)  # submitted, else delivered
    if out.date is None and headers is not None:
        try:
            out.date = parsedate_to_datetime(str(headers["date"]))
        except (TypeError, ValueError, IndexError):
            pass

    # recipients: To/Cc/Bcc by each recipient's type
    kinds = {1: out.to, 2: out.cc, 3: out.bcc}
    storages = _children(ole, prefix, "__recip_version1.0_#")
    for entry in storages:
        rec = _Storage(ole, f"{prefix}{entry}/", 8)
        rname = rec.text(P_RECIP_NAME) or ""
        raddr = rec.text(P_RECIP_SMTP) or ""
        if not raddr:
            raw_addr = rec.text(P_RECIP_ADDR) or ""
            raddr = raw_addr if "@" in raw_addr else ""
        if rname or raddr:
            kinds.get(rec.number(P_RECIP_TYPE) or 1, out.to).append((rname or raddr, raddr))
    if not storages:  # no recipient list: the names as shown, or the headers
        if headers is not None:
            out.to, out.cc = _addresses(headers, "to"), _addresses(headers, "cc")
        else:
            out.to = [(n.strip(), "") for n in (top.text(P_DISPLAY_TO) or "").split(";")
                      if n.strip()]
            out.cc = [(n.strip(), "") for n in (top.text(P_DISPLAY_CC) or "").split(";")
                      if n.strip()]

    # the body: HTML, else the HTML hidden in the RTF, else the text
    html = top.binary(P_HTML)
    if html:
        out.body_type, out.body = "html", _decode_html(html, top)
    else:
        rtf = top.binary(P_RTF)
        decoded = None
        if rtf:
            try:
                decoded = rtf_to_html(decompress_rtf(rtf))
            except Exception:
                decoded = None
        if decoded:
            out.body_type, out.body = "html", decoded
        else:
            out.body = top.text(P_BODY) or ""
            if not out.body and rtf:
                try:
                    out.body = rtf_to_text(decompress_rtf(rtf))
                except Exception:
                    pass
    wanted = cid_refs(out.body) if out.body_type == "html" else set()

    # attachments
    attach_entries = _children(ole, prefix, "__attach_version1.0_#")
    for entry in attach_entries:
        att = _Storage(ole, f"{prefix}{entry}/", 8)
        method = att.number(P_ATTACH_METHOD) or ATTACH_BY_VALUE
        label = att.text(P_ATTACH_LONG) or att.text(P_ATTACH_SHORT) or att.text(P_RECIP_NAME)
        if method == ATTACH_EMBEDDED_MSG:
            inner_prefix = f"{prefix}{entry}/__substg1.0_3701000D/"
            if depth + 1 > MAX_DEPTH or not ole.exists(inner_prefix + "__properties_version1.0"):
                continue
            inner = _read_msg(ole, depth + 1, inner_prefix, 24)
            out.attachments.append(FileAttachment(
                with_eml(safe_name(label, "")) if label else eml_name(inner.subject),
                "message/rfc822", to_eml(inner)))
            continue
        if method != ATTACH_BY_VALUE:
            continue  # a link or an OLE object: nothing to give
        content = att.binary(P_ATTACH_DATA)
        if content is None:
            continue
        ctype = att.text(P_ATTACH_MIME) or mimetypes.guess_type(label or "")[0] \
            or "application/octet-stream"
        cid = att.text(P_ATTACH_CID)
        if cid and cid_key(cid) in wanted:
            out.inline[cid_key(cid)] = (ctype, content)
            continue
        out.attachments.append(FileAttachment(safe_name(label or "", "attachment"), ctype,
                                              content))
    return out


def _children(ole, prefix: str, start: str) -> list[str]:
    """The storages directly inside `prefix` whose names begin with `start`, in order."""
    base = [p for p in prefix.split("/") if p]
    return sorted({e[len(base)] for e in ole.listdir(streams=False, storages=True)
                   if len(e) > len(base) and e[:len(base)] == base
                   and e[len(base)].startswith(start)})


def _decode_html(data: bytes, store: _Storage) -> str:
    internet = _codec(store.number(P_INTERNET_CP) or 0)
    tried = [internet] if internet else []
    meta = re.search(rb"charset\s*=\s*[\"']?([\w-]+)", data[:2048], re.IGNORECASE)
    if meta:
        tried.append(meta.group(1).decode("ascii", "replace"))
    for codec in [*tried, "utf-8", store.codepage]:
        try:
            return data.decode(codec)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("cp1252", errors="replace")


# -- RTF inside .msg -------------------------------------------------------------------------
_RTF_DICT = (b"{\\rtf1\\ansi\\mac\\deff0\\deftab720{\\fonttbl;}"
             b"{\\f0\\fnil \\froman \\fswiss \\fmodern \\fscript \\fdecor MS Sans SerifSymbolArial"
             b"Times New RomanCourier{\\colortbl\\red0\\green0\\blue0\r\n"
             b"\\par \\pard\\plain\\f0\\fs20\\b\\i\\u\\tab\\tx")
assert len(_RTF_DICT) == 207


def decompress_rtf(data: bytes) -> bytes:
    """Outlook's "compressed RTF" (MS-OXRTFCP): LZ77 with a preset dictionary."""
    if len(data) < 16:
        raise ValueError("short RTF header")
    _comp, raw_size, kind = struct.unpack_from("<III", data, 0)
    if kind == 0x414C454D:  # "MELA": stored as is
        return data[16:16 + raw_size]
    if kind != 0x75465A4C:  # "LZFu"
        raise ValueError("not compressed RTF")
    window = bytearray(_RTF_DICT) + bytearray(4096 - len(_RTF_DICT))
    write, pos, out = len(_RTF_DICT), 16, bytearray()
    while pos < len(data) and len(out) < raw_size:
        flags = data[pos]
        pos += 1
        for bit in range(8):
            if pos >= len(data):
                break
            if flags >> bit & 1:
                if pos + 1 >= len(data):
                    return bytes(out)
                hi, lo = data[pos], data[pos + 1]
                pos += 2
                offset, length = (hi << 4) | (lo >> 4), (lo & 0xF) + 2
                if offset == write:  # the end marker
                    return bytes(out)
                for _ in range(length):
                    byte = window[offset]
                    offset = (offset + 1) % 4096
                    out.append(byte)
                    window[write] = byte
                    write = (write + 1) % 4096
            else:
                byte = data[pos]
                pos += 1
                out.append(byte)
                window[write] = byte
                write = (write + 1) % 4096
    return bytes(out)


_SKIP_GROUPS = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "generator", "header",
                "footer", "listtable", "listoverridetable", "rsidtbl", "latentstyles",
                "themedata", "datastore", "colorschememapping", "xmlnstbl"}
_RTF_TOKEN = re.compile(rb"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\([^a-zA-Z])|([{}])|([^\\{}]+)")


def rtf_to_html(rtf: bytes) -> str | None:
    """The HTML that Outlook wraps in RTF (\\fromhtml), or None if this RTF isn't that."""
    if b"\\fromhtml" not in rtf[:2048]:
        return None
    cp = "cp1252"
    m = re.search(rb"\\ansicpg(\d+)", rtf[:2048])
    if m:
        cp = _codec(int(m.group(1))) or cp
    out: list[str] = []
    stack: list[tuple[bool, bool, bool]] = []  # (suppressed by \htmlrtf, skipped, htmltag)
    suppressed = skipped = False
    htmltag = False
    first_in_group = False
    star = False
    skip_chars = 0
    for m in _RTF_TOKEN.finditer(rtf):
        word, num, hexa, symbol, brace, text = m.groups()
        if brace == b"{":
            stack.append((suppressed, skipped, htmltag))
            first_in_group, star = True, False
            continue
        if brace == b"}":
            if stack:
                suppressed, skipped, htmltag = stack.pop()
            first_in_group = False
            continue
        if word is not None:
            w = word.decode("ascii")
            if first_in_group and star and not w.startswith("htmltag"):
                skipped = True
            if first_in_group and w in _SKIP_GROUPS:
                skipped = True
            if w.startswith("htmltag"):
                htmltag = True
            first_in_group = False
            if w == "htmlrtf":
                suppressed = num != b"0"
            elif w == "par" and not suppressed and not skipped:
                out.append("\r\n")
            elif w == "tab" and not suppressed and not skipped:
                out.append("\t")
            elif w == "u" and num is not None and not suppressed and not skipped:
                n = int(num)
                out.append(chr(n + 65536 if n < 0 else n))
                skip_chars = 1
            continue
        if symbol is not None:
            if symbol == b"*":
                star = True
                continue  # (stays the first thing in its group)
            first_in_group = False
            if symbol in (b"\\", b"{", b"}") and not suppressed and not skipped:
                out.append(symbol.decode())
            continue
        first_in_group = False
        if hexa is not None:
            if skip_chars:
                skip_chars -= 1
            elif not suppressed and not skipped:
                out.append(bytes([int(hexa, 16)]).decode(cp, errors="replace"))
            continue
        if text is not None:
            s = text.decode(cp, errors="replace").replace("\r", "").replace("\n", "")
            if skip_chars:
                s, skip_chars = s[skip_chars:], 0
            if not suppressed and not skipped:
                out.append(s)
    return "".join(out) or None


def rtf_to_text(rtf: bytes) -> str:
    """Plain text of an RTF body (rough: for messages that have nothing else)."""
    html = rtf_to_html(rtf)
    if html is not None:
        return re.sub(r"<[^>]+>", "", html)
    text = rtf.decode("cp1252", errors="replace")
    text = re.sub(r"\\par[d]? ?", "\n", text)
    text = re.sub(r"\{\\\*[^{}]*\}|\\[a-zA-Z]+-?\d* ?|\\'[0-9a-fA-F]{2}|[{}]", "", text)
    return text.strip()


# -- turning one into an .eml ----------------------------------------------------------------
def to_eml(m: MailFile) -> bytes:
    """The message as MIME text (for a .msg's embedded message, so it can be opened or saved
    like any attached message)."""
    e = EmailMessage()
    e["Subject"] = m.subject
    if m.sender[0] or m.sender[1]:
        e["From"] = _format(m.sender)
    for header, people in (("To", m.to), ("Cc", m.cc)):
        if people:
            e[header] = ", ".join(_format(p) for p in people)
    if m.date is not None:
        e["Date"] = email.utils.format_datetime(m.date if m.date.tzinfo else
                                                m.date.replace(tzinfo=dt.timezone.utc))
    if m.body_type == "html":
        e.set_content(re.sub(r"<[^>]+>", "", m.body) or " ")
        e.add_alternative(m.body, subtype="html")
        html_part = e.get_body(("html",))
        for cid, (ctype, data) in m.inline.items():
            main, _, sub = ctype.partition("/")
            html_part.add_related(data, main, sub or "octet-stream", cid=f"<{cid}>")
    else:
        e.set_content(m.body or " ")
    for a in m.attachments:
        main, _, sub = a.content_type.partition("/")
        e.add_attachment(a.data, maintype=main or "application", subtype=sub or "octet-stream",
                         filename=a.name)
    return e.as_bytes()


def _format(person: tuple[str, str]) -> str:
    name, addr = person
    return formataddr((name if name != addr else "", addr)) if addr else name
