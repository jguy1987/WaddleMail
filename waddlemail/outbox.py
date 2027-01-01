"""Sending mail, and the Outbox (no Qt imports; unit-testable).

A message to send is a payload: a JSON-able dict with what the compose window made (the Graph
message, with its pictures as cid: links; the recipients and subject as typed; its attachments
and pictures; for a reply or forward, the message it answers; the draft it was saved as).
deliver() sends one: straight out when it's a plain new message, otherwise through a draft
(created or updated, attachments and pictures reconciled, then sent).

When the server can't be reached (offline, timing out, busy), the message waits in the Outbox
(the store's outbox table, with copies of its files) and goes out on a later try. Each try
records how far it got (the draft's id, the attachments' ids) in the payload, so the next one
carries on instead of making a second draft or uploading files twice.

Never twice: every message carries a hidden mark (graph.SEND_MARK). A try after the first
looks for it in Sent Items and stops if it's there. When a send failed in a way that may still
have reached the server (the answer timed out, the connection broke mid-way, a server error),
the next try waits SETTLE seconds, so a message that did get through is in Sent Items by then.
"""
from __future__ import annotations

import base64
import contextlib
import logging
import os
import shutil
import time
import uuid
from dataclasses import asdict

import requests

from .attachments import Attachment, reconcile, reconcile_inline
from .auth import AuthError
from .compose import Outgoing
from .graph import DEFERRED_SEND, SEND_MARK, GraphClient, GraphError
from .inline import InlineImage, cid_refs

log = logging.getLogger(__name__)


@contextlib.contextmanager
def _step(name: str):
    """Log how long a step of sending took (so a slow send shows where the time goes)."""
    start = time.perf_counter()
    try:
        yield
    finally:
        log.info("send: %s took %.1fs", name, time.perf_counter() - start)


TRANSIENT = {None, 408, 429, 500, 502, 503, 504}  # worth trying again later
SETTLE = 120  # seconds to wait after a send that may have got through, before looking for it


def transient(exc: BaseException) -> bool:
    """Whether a failed send is worth trying again later (rather than the server refusing
    the message: an address it won't take, no permission)."""
    if isinstance(exc, (requests.RequestException, AuthError)):  # offline, signed out
        return True
    return isinstance(exc, GraphError) and exc.status in TRANSIENT


def possibly_sent(exc: BaseException) -> bool:
    """Whether a failed send may still have reached the server: the answer timed out, the
    connection broke after the request was written, or the server failed while doing it.
    (Not when it couldn't connect at all, which is what being offline looks like.)"""
    if isinstance(exc, requests.ReadTimeout):
        return True
    if isinstance(exc, requests.ConnectionError) and not isinstance(exc, requests.ConnectTimeout):
        seen, cause = set(), exc
        while cause is not None and id(cause) not in seen:  # (urllib3's reasons, nested)
            seen.add(id(cause))
            if type(cause).__name__ == "ProtocolError":  # "Connection aborted."
                return True
            cause = getattr(cause, "reason", None) or (cause.args[0] if cause.args and
                                                       isinstance(cause.args[0], Exception)
                                                       else None)
        return False
    return isinstance(exc, GraphError) and exc.status in (500, 502, 503, 504)


def ready(p: dict, now: float | None = None) -> bool:
    """Whether to try it now: not while it is held back (the delay before sending, so it can
    still be taken back), nor while a send that may have got through settles."""
    now = now or time.time()
    return now >= p.get("hold_until", 0) and now - p.get("maybe_sent", 0) >= SETTLE


def make_payload(mailbox_id: str, out: Outgoing, kind: str = "new",
                 original_id: str | None = None, draft_id: str | None = None,
                 attachments: list[Attachment] | None = None, originals_known: bool = True,
                 has_had_attachments: bool = False, had_pictures: bool = False,
                 deliver_at: float | None = None, hold_until: float | None = None) -> dict:
    """`deliver_at` (epoch seconds): the server holds the message and delivers it then, even
    with WaddleMail closed. `hold_until`: WaddleMail itself keeps it in the Outbox until then."""
    mark = uuid.uuid4().hex
    message = out.graph_message()
    message["singleValueExtendedProperties"] = [{"id": SEND_MARK, "value": mark}]
    if deliver_at:
        message["singleValueExtendedProperties"].append(
            {"id": DEFERRED_SEND, "value": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                          time.gmtime(deliver_at))})
    return {
        "deliver_at": deliver_at, "hold_until": hold_until or 0,
        "mailbox_id": mailbox_id, "kind": kind, "original_id": original_id, "mark": mark,
        "draft_id": draft_id, "message": message,
        "subject": out.subject, "html": out.html, "body": out.body,
        "to": list(out.to), "cc": list(out.cc), "bcc": list(out.bcc),
        "attachments": [asdict(a) for a in attachments or []],
        "inline": [{"name": i.name, "content_id": i.content_id,
                    "content_type": i.content_type,
                    "data": base64.b64encode(i.data).decode("ascii")} for i in out.inline],
        "originals_known": originals_known,
        "has_had_attachments": has_had_attachments or bool(attachments),
        "had_pictures": had_pictures, "tried": False, "files": None,
        "maybe_sent": 0,  # (a key from the start, as the payload is written while it's used)
    }


def attachments_of(p: dict) -> list[Attachment]:
    return [Attachment(**a) for a in p["attachments"]]


def pictures_of(p: dict) -> list[InlineImage]:
    return [InlineImage(i["name"], i["content_id"], i["content_type"],
                        base64.b64decode(i["data"])) for i in p["inline"]]


def write_draft(graph: GraphClient, p: dict) -> str:
    """Create or update the draft `p` describes, with its attachments and pictures; returns
    its id. The payload keeps the ids (draft, attachments), so writing it again only sends
    what changed."""
    message = p["message"]
    if p["draft_id"] is None and p["original_id"] is None:
        with _step("create the draft"):
            p["draft_id"] = graph.create_draft(message)["id"]
    else:
        if p["draft_id"] is None:  # Exchange's reply/forward draft: threading, and the
            with _step(f"{p['kind']} draft"):  # copies
                p["draft_id"] = graph.create_response(p["original_id"], p["kind"])["id"]
        with _step("write the draft"):
            graph.update_message(p["draft_id"], message)
    item = graph.message_path(p["draft_id"])
    pictures = pictures_of(p)
    wants_pictures = bool(pictures or p["had_pictures"])
    listing = None
    if p["has_had_attachments"] or wants_pictures:  # (once, for both)
        with _step("list the draft's attachments"):
            listing = graph.attachments(item)
    if p["has_had_attachments"]:  # upload the new, remove the ones taken out
        atts = attachments_of(p)
        with _step(f"attachments ({len(atts)})"):
            reconcile(graph, item, atts, remove_others=p["originals_known"], listing=listing)
        p["attachments"] = [asdict(a) for a in atts]
    if wants_pictures:  # the body's cid: links point to these
        ours = {i.content_id.lower() for i in pictures}
        with _step(f"pictures ({len(pictures)})"):
            reconcile_inline(graph, item, pictures,
                             keep_others=bool(cid_refs(message["body"]["content"]) - ours),
                             listing=listing)
        p["had_pictures"] = True
    return p["draft_id"]


def deliver(graph: GraphClient, p: dict) -> None:
    """Send the message `p`. Raises on failure; transient() says whether to try again, and
    the payload's "maybe_sent" says when it failed in a way that may have got through."""
    deferred = bool(p.get("deliver_at"))
    if p["tried"] and p.get("mark") and graph.sent_with_mark(
            p["mark"], ("sentitems", "outbox") if deferred else ("sentitems",)):
        return  # an earlier try got through after all (a held one: it's waiting on the server)
    if p["tried"]:
        # An earlier try may have uploaded files without learning their ids: find them on
        # the draft by name and size rather than uploading them again.
        for a in p["attachments"]:
            if a["path"] and not a["remote_id"]:
                a["original"] = True
    p["tried"] = True
    sending = False  # (only a failure of the sending request itself may have got through)
    try:
        if p["original_id"] is None and p["draft_id"] is None and not p["attachments"] \
                and not p["inline"] and not deferred:  # (a held one goes through a draft)
            sending = True
            with _step("sendMail"):
                graph.send_mail(p["message"])  # a plain new message: straight out
        else:
            draft_id = write_draft(graph, p)
            sending = True
            with _step("send the draft"):
                graph.send_draft(draft_id)
            if deferred:  # ask where it went: the server should be holding it
                sending = False
                try:
                    p["server_says"] = graph.where_is(draft_id)
                except Exception as exc:  # (only for the report: the send itself worked)
                    p["server_says"] = f"couldn't check ({exc})"
                log.info("send: scheduled message %s: %s", draft_id[-8:], p["server_says"])
    except Exception as exc:
        if sending and possibly_sent(exc):
            p["maybe_sent"] = time.time()
        raise


def keep_files(p: dict, folder: str) -> None:
    """Copy the attachments to `folder` (the originals may be gone by the time it's sent)
    and point the payload at the copies."""
    os.makedirs(folder, exist_ok=True)
    for n, a in enumerate(p["attachments"]):
        if a["path"]:
            copy = os.path.join(folder, f"{n}-{os.path.basename(a['path'])}")
            shutil.copyfile(a["path"], copy)
            a["path"] = copy
    p["files"] = folder


def drop_files(p: dict) -> None:
    if p.get("files"):
        shutil.rmtree(p["files"], ignore_errors=True)
