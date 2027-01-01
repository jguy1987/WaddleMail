"""The message editor: bold toggled mid-sentence, and web addresses becoming links."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QFont, QTextCursor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from waddlemail.ui.rich_editor import RichEditor  # noqa: E402


def make(qapp) -> RichEditor:
    ed = RichEditor()
    ed.show()
    ed.edit.setFocus()
    return ed


def weight_at(ed: RichEditor, pos: int) -> int:
    """The weight of the character at document position `pos`."""
    c = QTextCursor(ed.edit.document())
    c.setPosition(pos)
    c.setPosition(pos + 1, QTextCursor.MoveMode.KeepAnchor)
    return c.charFormat().fontWeight()


def test_turning_bold_off_after_typing_does_not_unbold_what_was_typed(qapp):
    ed = make(qapp)
    QTest.keyClicks(ed.edit, "plain ")
    ed.act_bold.trigger()                       # bold on
    QTest.keyClicks(ed.edit, "loud words")
    ed.act_bold.trigger()                       # bold off, cursor right after "words"
    QTest.keyClicks(ed.edit, " quiet")
    text = ed.edit.toPlainText()
    assert text == "plain loud words quiet"
    bold = QFont.Weight.Bold
    assert weight_at(ed, text.index("loud")) >= bold          # still bold
    assert weight_at(ed, text.index("words")) >= bold         # the word the cursor was on
    assert weight_at(ed, text.index("quiet")) < bold          # only what followed is plain
    assert weight_at(ed, 0) < bold
    ed.close()


def test_a_toggle_inside_a_word_still_formats_that_word(qapp):
    ed = make(qapp)
    QTest.keyClicks(ed.edit, "middle")
    for _ in range(3):
        QTest.keyClick(ed.edit, Qt.Key.Key_Left)
    ed.act_bold.trigger()
    assert weight_at(ed, 0) >= QFont.Weight.Bold and weight_at(ed, 5) >= QFont.Weight.Bold
    ed.close()


def anchors(ed: RichEditor) -> list[str]:
    out, block = [], ed.edit.document().begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.charFormat().isAnchor():
                out.append((frag.charFormat().anchorHref(), frag.text()))
            it += 1
        block = block.next()
    return out


def test_typed_addresses_become_links_when_the_word_ends(qapp):
    ed = make(qapp)
    QTest.keyClicks(ed.edit, "see https://example.com/a?b=1, and www.example.org. ")
    assert anchors(ed) == [("https://example.com/a?b=1", "https://example.com/a?b=1"),
                           ("https://www.example.org", "www.example.org")]
    assert "<a href=\"https://example.com/a?b=1\"" in ed.html()
    # what is typed after the link isn't part of it
    QTest.keyClicks(ed.edit, "more")
    assert all("more" not in text for _, text in anchors(ed))
    ed.close()


def test_a_link_at_the_end_of_a_line_is_made_on_enter(qapp):
    ed = make(qapp)
    QTest.keyClicks(ed.edit, "https://example.com")
    assert anchors(ed) == []                      # not finished yet
    QTest.keyClick(ed.edit, Qt.Key.Key_Return)
    assert anchors(ed) == [("https://example.com", "https://example.com")]
    ed.close()


def test_pasted_text_with_addresses_gets_links_too(qapp):
    ed = make(qapp)
    ed.edit.insertPlainText("start ")
    from PySide6.QtCore import QMimeData
    data = QMimeData()
    data.setText("go to https://example.com now")
    ed.edit.insertFromMimeData(data)
    assert anchors(ed) == [("https://example.com", "https://example.com")]
    ed.close()


def test_plain_text_mode_makes_no_links(qapp):
    ed = make(qapp)
    ed.set_plain(True)
    QTest.keyClicks(ed.edit, "https://example.com ")
    assert anchors(ed) == []
    ed.close()


def test_a_page_too_big_for_set_html_is_loaded_from_a_file(qapp, tmp_path):
    """QWebEngineView.setHtml() shows nothing above 2 MB: big pages go through a file."""
    from PySide6.QtCore import QUrl
    from waddlemail.ui import message_view as mv

    class Settings:
        def setAttribute(self, *_):
            pass

    class Reader:
        _big_page = None

        def __init__(self):
            self.calls = []

        def setHtml(self, page):
            self.calls.append(("html", len(page)))

        def load(self, url: QUrl):
            self.calls.append(("file", url.toLocalFile()))

        def settings(self):
            return Settings()

    r = Reader()
    mv.show_html(r, "<p>small</p>")
    assert r.calls == [("html", 12)]
    big = "<p>" + "x" * mv.SET_HTML_LIMIT + "</p>"
    mv.show_html(r, big, remote_images=False)
    kind, path = r.calls[-1]
    assert kind == "file" and open(path, encoding="utf-8").read() == big
    mv.show_html(r, big + "y")                  # the next one replaces the file
    assert not os.path.exists(path) and os.path.exists(r.calls[-1][1])
    mv._forget_big_page(r)                      # (moving on to another message)
    assert not os.path.exists(r.calls[-1][1]) and r._big_page is None


def test_dark_page_drops_black_text_and_white_backgrounds_coming_in():
    from waddlemail.ui.rich_editor import for_dark_page
    html = ('<p style="color:#000000; font-size:11pt">a</p><span style="color: black">b</span>'
            '<td bgcolor="#ffffff" style="background-color:white;">c</td>'
            '<font color="#111111">d</font>'
            '<span style="color:#1f3864">e</span><span style="color:red;background:#ffff00">f</span>')
    out = for_dark_page(html)
    assert "#000000" not in out and "black" not in out and "#111111" not in out
    assert "bgcolor" not in out and "white" not in out
    assert "#1f3864" in out and "color:red" in out and "#ffff00" in out  # real colours stay
    assert "font-size:11pt" in out


def _dark_editor(qapp):
    from PySide6.QtGui import QColor, QPalette
    old = qapp.palette()
    pal = QPalette(old)
    pal.setColor(QPalette.ColorRole.Base, QColor("#171b25"))
    qapp.setPalette(pal)
    try:
        ed = RichEditor()
    finally:
        qapp.setPalette(old)
    ed.set_default_font("Calibri", 11, "#000000")
    return ed


def test_dark_page_still_sends_black_on_white(qapp):
    ed = _dark_editor(qapp)
    assert ed.dark and ed.edit.palette().color(ed.edit.palette().ColorRole.Base).lightness() < 128
    ed.edit.setFocus()
    ed.edit.textCursor().insertText("Hello there")
    html = ed.html()
    assert "<body style=\"color:#000000;" in html  # the default colour, for the recipient
    assert "Hello there" in html
    assert "color:#e" not in html.lower() and "color:#f" not in html.lower()  # no light text
    ed.edit.setHtml(ed.adapt(html))  # (and back in, as when a draft is reopened)
    assert "color:#000000" not in ed.edit.toHtml()
    assert ed.html().count("color:#000000") == 1


def test_light_page_is_unchanged(qapp):
    ed = make(qapp)
    assert not ed.dark
    assert "<body style=\"color:" not in ed.html()


def test_spell_word_finding_skips_addresses_acronyms_and_codes():
    from waddlemail.ui import spellcheck
    text = "Helo wrold, see https://exmaple.com or me@exmaple.com. NASA plan B7 abc123 McDonald don't"
    assert [w for _, _, w in spellcheck.words_in(text)] == ["Helo", "wrold", "see", "or", "plan",
                                                            "don't"]
    assert spellcheck.word_at("Helo there", 2) == (0, 4, "Helo")
    assert spellcheck.word_at("Helo there", 5) is None or spellcheck.word_at("Helo there", 5)[2] == "there"


def test_misspelled_words_are_underlined_and_never_sent(qapp, tmp_path, monkeypatch):
    import pytest
    from waddlemail.ui import spellcheck
    if not spellcheck.available() or "en_US" not in spellcheck.languages():
        pytest.skip("no en_US dictionary")
    from waddlemail import config
    monkeypatch.setattr(config, "data_dir", lambda: tmp_path)
    spellcheck.speller.cache_clear()
    ed = make(qapp)
    ed.set_speller(spellcheck.make("en_US"))
    ed.edit.setPlainText("Hello wrold")
    ed.respell()
    layout = ed.edit.document().firstBlock().layout()
    marked = [(f.start, f.length) for f in layout.formats()
              if f.format.underlineStyle() == f.format.UnderlineStyle.SpellCheckUnderline]
    assert marked == [(6, 5)]  # only "wrold"
    assert "underline" not in ed.html().lower() and "spellcheck" not in ed.html().lower()
    spell = spellcheck.make("en_US")
    assert not spell.ok("wrold") and "world" in spell.suggest("wrold")
    spell.add("wrold")
    assert spell.ok("wrold") and (tmp_path / "spelling-en_US.txt").exists()
    spellcheck.speller.cache_clear()
