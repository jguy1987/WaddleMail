"""Reading .eml and .msg files (mailfile.py). The .msg files are built here: a minimal
compound file writer (one FAT sector, so 64 KB of sectors at most) and Outlook's property
naming."""
from __future__ import annotations

import datetime as dt
import struct
from email.message import EmailMessage

import pytest

from waddlemail import mailfile
from waddlemail.mailfile import MailFileError, decompress_rtf, load, rtf_to_html, to_eml

END, FREE, NOSTREAM = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFF


# -- a tiny compound file writer ---------------------------------------------------------------
def cfb(tree: dict) -> bytes:
    """`tree`: {name: bytes (a stream) or dict (a storage)} -> the bytes of a compound file."""
    entries: list[dict] = []

    def add(name: str, kind: int, children: dict | None = None, data: bytes = b"") -> int:
        idx = len(entries)
        entries.append({"name": name, "kind": kind, "left": NOSTREAM, "right": NOSTREAM,
                        "child": NOSTREAM, "data": data})
        if children:
            ids = [add(n, 1 if isinstance(v, dict) else 2, v if isinstance(v, dict) else None,
                       b"" if isinstance(v, dict) else v) for n, v in children.items()]
            for a, b in zip(ids, ids[1:]):  # a chain through "right"
                entries[a]["right"] = b
            entries[idx]["child"] = ids[0]
        return idx

    add("Root Entry", 5, tree)
    sectors: list[bytes] = []

    def put(data: bytes) -> tuple[int, int]:
        """Data into ordinary sectors: (first sector, how many)."""
        n = -(-len(data) // 512)
        for i in range(n):
            sectors.append(data[i * 512:(i + 1) * 512].ljust(512, b"\0"))
        return len(sectors) - n, n

    chains: dict[int, list[int]] = {}   # sector -> next (filled in as the chains are laid out)
    mini, minifat = bytearray(), []
    for e in entries:
        data = e["data"]
        e["start"] = END
        if e["kind"] != 2 or not data:
            continue
        if len(data) < 4096:             # a small stream: in the mini stream, 64-byte sectors
            first, n = len(mini) // 64, -(-len(data) // 64)
            mini += data.ljust(n * 64, b"\0")
            minifat += [first + i + 1 for i in range(n - 1)] + [END]
            e["start"] = first
        else:
            first, n = put(data)
            e["start"] = first
            chains[first] = list(range(first, first + n))
    root = entries[0]
    if mini:
        root["start"], n = put(bytes(mini))
        chains[root["start"]] = list(range(root["start"], root["start"] + n))
        root["size"] = len(mini)
    mf_start, mf_n = END, 0
    if minifat:
        minifat = [i for i in minifat] + [FREE] * (-len(minifat) % 128)
        # (the chain entries above were relative to each stream's first mini sector: absolute)
        mf_start, mf_n = put(struct.pack(f"<{len(minifat)}I", *minifat))
        chains[mf_start] = list(range(mf_start, mf_start + mf_n))
    n_dir = -(-len(entries) // 4)
    dir_start = len(sectors)
    chains[dir_start] = list(range(dir_start, dir_start + n_dir))
    fat_sector = dir_start + n_dir
    assert fat_sector < 128, "the writer has one FAT sector"
    fat = [FREE] * 128
    for chain in chains.values():
        for cur, nxt in zip(chain, chain[1:] + [END]):
            fat[cur] = nxt
    fat[fat_sector] = 0xFFFFFFFD  # FATSECT
    raw = b""
    for e in entries:
        name = e["name"].encode("utf-16-le") + b"\0\0"
        size = e.get("size", len(e["data"]) if e["kind"] == 2 else 0)
        raw += struct.pack("<64sHBBIII16sIQQIQ", name.ljust(64, b"\0"), len(name), e["kind"], 1,
                           e["left"], e["right"], e["child"], b"\0" * 16, 0, 0, 0,
                           e["start"], size)
    empty = struct.pack("<64sHBBIII16sIQQIQ", b"", 0, 0, 0, NOSTREAM, NOSTREAM, NOSTREAM,
                        b"\0" * 16, 0, 0, 0, 0, 0)
    raw += empty * (n_dir * 4 - len(entries))
    sectors += [raw[i * 512:(i + 1) * 512] for i in range(n_dir)]
    sectors.append(struct.pack("<128I", *fat))
    header = struct.pack("<8s16sHHHHH6sIIIIIIIII", mailfile.OLE_MAGIC, b"\0" * 16, 0x3E, 3,
                         0xFFFE, 9, 6, b"\0" * 6, 0, 1, dir_start, 0, 4096, mf_start, mf_n,
                         END, 0)
    header += struct.pack("<109I", fat_sector, *([FREE] * 108))
    return header + b"".join(sectors)


def props(*fixed: tuple[int, int, int], header: int = 32) -> bytes:
    """A __properties_version1.0 stream: (id, type, value) entries."""
    body = b"".join(struct.pack("<IIQ", pid << 16 | kind, 6, value) for pid, kind, value in fixed)
    return b"\0" * header + body


def text(pid: int, value: str) -> tuple[str, bytes]:
    return f"__substg1.0_{pid:04X}001F", value.encode("utf-16-le")


def blob(pid: int, value: bytes) -> tuple[str, bytes]:
    return f"__substg1.0_{pid:04X}0102", value


def filetime(t: dt.datetime) -> int:
    return int((t - dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc)).total_seconds() * 10_000_000)


def storage(header: int, fixed=(), *streams) -> dict:
    return {"__properties_version1.0": props(*fixed, header=header), **dict(streams)}


def recipient(n: int, name: str, addr: str, kind: int) -> tuple[str, dict]:
    return f"__recip_version1.0_#{n:08X}", storage(8, [(0x0C15, 3, kind)],
                                                   text(0x3001, name), text(0x39FE, addr))


def attachment(n: int, name: str, data: bytes, mime: str = "", cid: str = "") -> tuple[str, dict]:
    extra = ([text(0x370E, mime)] if mime else []) + ([text(0x3712, cid)] if cid else [])
    return f"__attach_version1.0_#{n:08X}", storage(8, [(0x3705, 3, 1)], text(0x3707, name),
                                                    blob(0x3701, data), *extra)


SENT = dt.datetime(2026, 3, 4, 15, 30, tzinfo=dt.timezone.utc)


def sample_msg(html: bool = True) -> bytes:
    body = ([blob(0x1013, b"<html><body><p>Hi <b>there</b></p><img src='cid:logo@x'></body></html>")]
            if html else [text(0x1000, "Plain hello")])
    inner = {**storage(24, [(0x0039, T_TIME, filetime(SENT))], text(0x0037, "Inner mail"),
                       text(0x1000, "inside"), text(0x0C1A, "In Ner"), text(0x5D01, "in@x.org"))}
    tree = {
        **storage(32, [(0x0039, T_TIME, filetime(SENT))], text(0x0037, "Quarterly numbers"),
                  text(0x0C1A, "Ann Lee"), text(0x5D01, "ann@example.com"), *body),
        **dict([recipient(0, "Bob", "bob@example.com", 1), recipient(1, "Cy", "cy@example.com", 2),
                recipient(2, "Dee", "dee@example.com", 3)]),
        **dict([attachment(0, "report.pdf", b"%PDF-1.4 data", "application/pdf"),
                attachment(1, "logo.png", b"\x89PNGdata", "image/png", "logo@x")]),
        "__attach_version1.0_#00000002": {
            **storage(8, [(0x3705, 3, 5)], text(0x3001, "Inner mail")),
            "__substg1.0_3701000D": inner,
        },
    }
    return cfb(tree)


T_TIME = 0x0040


# -- .msg --------------------------------------------------------------------------------------
def test_msg_headers_recipients_and_date():
    m = load(sample_msg())
    assert m.subject == "Quarterly numbers"
    assert m.sender == ("Ann Lee", "ann@example.com")
    assert m.to == [("Bob", "bob@example.com")]
    assert m.cc == [("Cy", "cy@example.com")]
    assert m.bcc == [("Dee", "dee@example.com")]
    assert m.date == SENT


def test_msg_html_body_inline_picture_attachments_and_embedded_message():
    m = load(sample_msg())
    assert m.body_type == "html" and "<b>there</b>" in m.body
    assert m.inline == {"logo@x": ("image/png", b"\x89PNGdata")}   # shown in the body, not listed
    assert [a.name for a in m.attachments] == ["report.pdf", "Inner mail.eml"]
    assert m.attachments[0].data == b"%PDF-1.4 data" and m.attachments[0].content_type == "application/pdf"
    inner = load(m.attachments[1].data)  # the embedded message opens in turn
    assert (inner.subject, inner.sender, inner.body.strip()) == ("Inner mail", ("In Ner", "in@x.org"), "inside")


def test_msg_plain_body_and_from_a_path(tmp_path):
    path = tmp_path / "a.msg"
    path.write_bytes(sample_msg(html=False))
    m = load(str(path))
    assert m.body_type == "text" and m.body == "Plain hello"


def test_msg_ansi_strings_use_the_codepage():
    tree = {**storage(32, [(0x3FFD, 3, 1251)], ("__substg1.0_0037001E", "Привет".encode("cp1251")),
                      text(0x1000, "x"))}
    assert load(cfb(tree)).subject == "Привет"


def test_msg_sender_from_headers_when_only_an_exchange_address():
    tree = storage(32, [], text(0x0037, "S"), text(0x0C1A, "Zed"), text(0x0C1E, "EX"),
                   text(0x0C1F, "/O=ORG/CN=ZED"), text(0x007D, "From: Zed <zed@corp.com>\nTo: a@b.c\n"),
                   text(0x1000, "b"))
    m = load(cfb(tree))
    assert m.sender == ("Zed", "zed@corp.com") and m.to == [("a@b.c", "a@b.c")]


def test_msg_that_is_not_a_message():
    with pytest.raises(MailFileError):
        load(cfb({"something": b"else"}))


# -- RTF -----------------------------------------------------------------------------------------
def lzfu(raw: bytes) -> bytes:
    """Compressed RTF holding `raw` as literals, ended as the format asks (a reference to the
    write position, in the flag byte after the last literal)."""
    out, pos = bytearray(), len(mailfile._RTF_DICT)
    items = [("lit", bytes([b])) for b in raw] + [("ref", None)]
    for i in range(0, len(items), 8):
        flags, body = 0, bytearray()
        for bit, (kind, byte) in enumerate(items[i:i + 8]):
            if kind == "lit":
                body += byte
                pos = (pos + 1) % 4096
            else:
                flags |= 1 << bit
                body += bytes([pos >> 4, (pos & 0xF) << 4])
        out.append(flags)
        out += body
    return struct.pack("<IIII", len(out) + 12, len(raw), 0x75465A4C, 0) + bytes(out)


def test_rtf_decompress_stored_literal_and_a_reference_into_the_dictionary():
    assert decompress_rtf(struct.pack("<IIII", 16, 5, 0x414C454D, 0) + b"hello") == b"hello"
    assert decompress_rtf(lzfu(b"{\\rtf1 hi}")) == b"{\\rtf1 hi}"
    # one reference to the start of the preset dictionary ("{\rtf1\ansi\mac"), length 9,
    # then the end marker
    end = len(mailfile._RTF_DICT) + 9
    packed = bytes([0b11, 0x00, 0x07, end >> 4, (end & 0xF) << 4])
    full = struct.pack("<IIII", len(packed) + 12, 9, 0x75465A4C, 0) + packed
    assert decompress_rtf(full) == mailfile._RTF_DICT[:9] == b"{\\rtf1\\an"


def test_rtf_with_html_inside():
    rtf = (b"{\\rtf1\\ansi\\ansicpg1252\\fromhtml1 {\\fonttbl{\\f0 Arial;}}"
           b"{\\*\\htmltag64 <html><body>}\\htmlrtf {\\b \\htmlrtf0 Caf\\'e9 {\\*\\htmltag84 <b>}"
           b"bold\\u8364?{\\*\\htmltag92 </b>}\\htmlrtf0 \\par\\htmlrtf }\\htmlrtf0 "
           b"{\\*\\htmltag72 </body></html>}}")
    html = rtf_to_html(rtf)
    assert html is not None
    assert "<html><body>" in html and "Café <b>bold€</b>" in html and "Arial" not in html
    assert rtf_to_html(b"{\\rtf1 not html}") is None


def test_msg_with_only_encapsulated_rtf_shows_its_html():
    rtf = b"{\\rtf1\\ansi\\fromhtml1 {\\*\\htmltag64 <p>}Hello{\\*\\htmltag72 </p>}}"
    tree = storage(32, [], text(0x0037, "R"), blob(0x1009, lzfu(rtf)))
    m = load(cfb(tree))
    assert m.body_type == "html" and "<p>Hello</p>" in m.body


# -- .eml ----------------------------------------------------------------------------------------
def eml(build) -> bytes:
    m = EmailMessage()
    m["Subject"] = "Lunch ☕"
    m["From"] = "Ann Lee <ann@example.com>"
    m["To"] = "Bob <bob@example.com>, cy@example.com"
    m["Cc"] = "Dee <dee@example.com>"
    m["Date"] = "Wed, 04 Mar 2026 15:30:00 +0000"
    build(m)
    return m.as_bytes()


def test_eml_plain():
    m = load(eml(lambda e: e.set_content("see you at noon\n")))
    assert m.subject == "Lunch ☕" and m.sender == ("Ann Lee", "ann@example.com")
    assert m.to == [("Bob", "bob@example.com"), ("cy@example.com", "cy@example.com")]
    assert m.cc == [("Dee", "dee@example.com")] and m.date == SENT
    assert (m.body_type, m.body.strip(), m.attachments) == ("text", "see you at noon", [])


def test_eml_html_with_inline_picture_and_attachments():
    def build(e):
        e.set_content("plain version")
        e.add_alternative("<p>html <img src='cid:pic1'></p>", subtype="html")
        e.get_body(("html",)).add_related(b"PNGDATA", "image", "png", cid="<pic1>")
        e.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="a b.pdf")
        inner = EmailMessage()
        inner["Subject"] = "Forwarded one"
        inner.set_content("inner body")
        e.add_attachment(inner)
    m = load(eml(build))
    assert m.body_type == "html" and "html" in m.body and "plain version" not in m.body
    assert m.inline == {"pic1": ("image/png", b"PNGDATA")}
    assert [a.name for a in m.attachments] == ["a b.pdf", "Forwarded one.eml"]
    assert load(m.attachments[1].data).body.strip() == "inner body"


def test_eml_picture_the_body_does_not_use_is_an_attachment():
    def build(e):
        e.set_content("text")
        e.add_attachment(b"PNG", maintype="image", subtype="png", filename="x.png")
    m = load(eml(build))
    assert [a.name for a in m.attachments] == ["x.png"] and not m.inline


def test_eml_nothing_but_an_attachment():
    raw = b"Subject: s\nContent-Type: application/pdf\nContent-Transfer-Encoding: base64\n\nJVBERg==\n"
    m = load(raw)
    assert [a.name for a in m.attachments] == ["attachment.pdf"] and m.attachments[0].data == b"%PDF"


@pytest.mark.parametrize("raw", [b"", b"   \n", b"just some words, no headers at all"])
def test_not_a_message(raw):
    with pytest.raises(MailFileError):
        load(raw)


def test_missing_file(tmp_path):
    with pytest.raises(MailFileError):
        load(str(tmp_path / "nope.eml"))


def test_to_eml_round_trip_keeps_people_body_and_files():
    original = load(sample_msg())
    again = load(to_eml(original))
    assert (again.subject, again.sender, again.to, again.cc) == (
        original.subject, original.sender, original.to, original.cc)
    assert again.body_type == "html" and "<b>there</b>" in again.body
    assert again.inline == original.inline
    assert [a.name for a in again.attachments] == [a.name for a in original.attachments]


def test_names_are_made_safe():
    assert mailfile.safe_name("../../etc/passwd") == "_.._etc_passwd"  # (no folders, no dot first)
    assert mailfile.safe_name("", "x") == "x" and mailfile.eml_name("a/b: c") == "a_b_ c.eml"
    assert mailfile.is_mail_file("A.MSG") and mailfile.is_mail_file("x.eml")
    assert not mailfile.is_mail_file("x.txt")
