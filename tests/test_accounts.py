"""Adding an account: the address goes to the sign-in page; no account means the wizard."""
from __future__ import annotations

from waddlemail.auth import Authenticator
from waddlemail.mailboxes import MailboxManager
from waddlemail.store import Store


class Tokens:
    def load(self):
        return None

    def save(self, data):
        pass


class FakeMsal:
    def __init__(self):
        self.calls, self.accounts = [], []

    def acquire_token_interactive(self, scopes, **kw):
        self.calls.append(kw)
        self.accounts = [{"home_account_id": "h1", "username": "jordan@contoso.com"}]
        return {"access_token": "t", "id_token_claims": {"preferred_username":
                                                         "jordan@contoso.com"}}

    def get_accounts(self, username=None):
        return [a for a in self.accounts if username in (None, a["username"])]


def auth() -> Authenticator:
    a = Authenticator(client_id="x", token_store=Tokens())
    a._app = FakeMsal()
    return a


def test_the_address_is_filled_in_on_the_sign_in_page(tmp_path):
    a = auth()
    boxes = MailboxManager(Store(tmp_path / "m.db"), a)
    assert not boxes.has_accounts()  # first run: the wizard asks
    box = boxes.add_account("jordan@contoso.com")
    assert a._app.calls == [{"login_hint": "jordan@contoso.com", "timeout": 300}]
    assert box.display_name == "jordan@contoso.com" and boxes.has_accounts()
    a.add_account()  # no address: the browser's account picker
    assert a._app.calls[-1] == {"prompt": "select_account", "timeout": 300}


def test_starting_with_no_account_signs_nobody_in(tmp_path):
    a = auth()
    boxes = MailboxManager(Store(tmp_path / "m.db"), a)
    boxes.ensure_accounts()  # (used to open the browser by itself)
    assert a._app.calls == [] and boxes.all() == []


class SilentMsal(FakeMsal):
    """Stored tokens that no longer work: silent gives nothing; the browser takes a while."""

    def __init__(self):
        super().__init__()
        self.accounts = [{"home_account_id": "h1", "username": "jordan@contoso.com"}]
        self.silent_ok = False

    def acquire_token_silent(self, scopes, account=None):
        return {"access_token": "silent"} if self.silent_ok else None


def test_a_background_request_never_opens_the_browser():
    import pytest

    from waddlemail.auth import SignInRequired
    a = auth()
    a._app = SilentMsal()
    with pytest.raises(SignInRequired):
        a.get_token("h1")
    assert a._app.calls == []                    # no browser page
    a._app.silent_ok = True
    assert a.get_token("h1") == "silent"


def test_the_browser_page_does_not_hold_up_other_requests():
    import threading

    from waddlemail.auth import SignInRequired
    a = auth()
    msal = a._app = SilentMsal()
    release, started = threading.Event(), threading.Event()

    def slow(scopes, **kw):
        started.set()
        release.wait(5)
        return {"access_token": "browser"}

    msal.acquire_token_interactive = slow
    got = []
    t = threading.Thread(target=lambda: got.append(a.get_token("h1", interactive=True)))
    t.start()
    assert started.wait(5)
    try:                                         # meanwhile, a background request fails at once
        a.get_token("h1")
        raise AssertionError("should need sign-in")
    except SignInRequired:
        pass
    release.set()
    t.join(5)
    assert got == ["browser"]
