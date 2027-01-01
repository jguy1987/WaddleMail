"""Main window: folder pane | message list | reading pane. Network work runs off the UI thread."""
from __future__ import annotations

import atexit
import copy
import datetime as dt
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path

from PySide6.QtCore import (
    QObject, QRunnable, QStandardPaths, Qt, QThreadPool, QTimer, QUrl, Signal,
)
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QSplitter,
    QPushButton, QStackedWidget, QSystemTrayIcon, QTextEdit, QToolBar, QToolButton, QVBoxLayout, QWidget,
)

from .. import __version__, desktop, graph, query as search_query
from ..attachments import Attachment, file_name, reconcile, reconcile_inline, unique_path
from ..calendars import event_row as calendar_event_row
from ..calendars import event_span
from ..categories import names as category_names
from ..categories import should_add
from ..contacts import format_address, personal_row, removal_payload, suggestions
from ..graph import NO_SUBFOLDERS
from ..invites import Invite, parse_invite
from ..inline import cid_refs, resolve_cids
from ..mailboxes import MailboxManager
from ..mailfile import MailFile, eml_name, is_mail_file
from ..mailfile import load as load_mail_file
from ..notify import make_notifier
from ..outbox import (
    attachments_of, deliver, drop_files, keep_files, make_payload, pictures_of, ready,
    transient, write_draft,
)
from ..settings import Settings
from ..store import Store
from ..text import body_text
from ..tasks import TaskDraft, quick_due
from . import iconset
from .contacts_view import ContactsView
from .calendar_view import CalendarPage
from .category_dialog import CategoriesDialog
from .compose_window import ComposeWindow
from .account_setup import M365, AddAccountDialog, WelcomeWizard
from .dialogs import SharedMailboxDialog
from .event_editor import EventEditor, color_icon
from .reminders import ReminderService, ReminderWindow
from .folder_pane import FavoritesPane, FolderPane
from .folder_picker import TOP, FolderPicker
from .message_list import DENSITIES, OUTGOING, FilterBar, MessageListView, OlderMailBar
from .message_view import MessageView, MessageWindow
from . import theme
from .preferences import PreferencesDialog
from .render import placeholder
from .status_indicator import StatusIndicator
from .task_editor import TaskEditor
from .tasks_view import ALL as ALL_TASKS
from .tasks_view import TasksPage
from .tray import Tray

log = logging.getLogger(__name__)

READING_PANE_MODES = (("right", "&Right"), ("bottom", "&Bottom"), ("off", "&Off"))


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class Progress(QObject):
    """Progress from a worker thread; connect it to a QObject's method so the slot runs on
    the GUI thread."""
    changed = Signal(int, int)  # done, total


class Worker(QRunnable):
    def __init__(self, fn, *args):
        super().__init__()
        self.fn, self.args = fn, args
        self.signals = _Signals()

    def run(self):
        try:
            result = self.fn(*self.args)
        except Exception as exc:  # surfaced in the status bar
            log.exception("worker failed")
            self.signals.failed.emit(str(exc))
            return
        self.signals.done.emit(result)


class _CategoryHost:
    """What the Categories dialog asks of the window (see category_dialog)."""

    def __init__(self, win):
        self.win, self.dialog = win, None

    def colors(self) -> dict[str, str]:
        return self.win.store.category_colors()

    def _done(self, done):
        def finished(error):
            done(error)
        return finished

    def create(self, name, preset, done):
        self.win._category_job(lambda box: box.graph.create_category(name, preset), done)

    def recolor(self, name, preset, done):
        self.win._category_job(lambda box: box.graph.update_category(name, preset), done)

    def delete(self, name, done):
        self.win._category_job(lambda box: box.graph.delete_category(name), done)

    def rename(self, old, new, preset, done):
        self.win._category_job(lambda box: self.win.rename_category(box, old, new, preset),
                               done)


class MainWindow(QMainWindow):
    def __init__(self, store: Store, mailboxes: MailboxManager, settings: Settings):
        super().__init__()
        self.store, self.mailboxes = store, mailboxes
        self.settings = settings
        self.pool = QThreadPool.globalInstance()
        # Sending has threads of its own: it must never wait behind a sync or a download.
        self.send_pool = QThreadPool(self)
        self.send_pool.setMaxThreadCount(2)
        self._sending: set[int] = set()  # Outbox items being sent now (after the window left)
        self._workers: set[Worker] = set()
        self._windows: set[MessageWindow] = set()
        self._current_folder: str | None = None
        self._current_message: str | None = None  # the one selected message, if exactly one
        self._syncing = False  # one sync/send job at a time
        self._flushing = False  # sending the Outbox
        self._sync_after: str | None = None  # a sync asked for while one ran ("full"/"folder")
        self._started = False   # the first sync is done (there's an account)
        # Server search for the quick filter: hits per (folder, words), and a generation
        # number so a slow answer to an older query is ignored.
        self._server_hits: dict[tuple[str, str], list[str]] = {}
        self._search_note = ""
        self._search_gen = 0
        self._pending_search: tuple[str, str] | None = None
        self._room_cache: dict[tuple, list] = {}  # rooms and room lists, per account

        self.setWindowTitle("WaddleMail")
        self.resize(1200, 760)

        # Bottom right: connection state and what's happening.
        self.status = StatusIndicator(self.store.pending_count)
        self.status.clicked.connect(self._status_clicked)
        self.status.connection_changed.connect(self._connection_changed)
        self.statusBar().addPermanentWidget(self.status)
        # The countdown (with Undo) for a message held in the Outbox before it goes out.
        self._hold_item = self._hold_until = self._hold_title = None
        self._hold_bar = QWidget()
        hold_lay = QHBoxLayout(self._hold_bar)
        hold_lay.setContentsMargins(0, 0, 0, 0)
        self._hold_label = QLabel()
        undo = QPushButton("Undo")
        undo.clicked.connect(self._undo_hold)
        hold_lay.addWidget(self._hold_label)
        hold_lay.addWidget(undo)
        self.statusBar().addPermanentWidget(self._hold_bar)
        self._hold_bar.hide()
        # "Moved 3 messages to Archive  [Undo]": for a moment after a move or a delete.
        self._undo_fn = None
        self._undo_bar = QWidget()
        undo_lay = QHBoxLayout(self._undo_bar)
        undo_lay.setContentsMargins(0, 0, 0, 0)
        self._undo_label = QLabel()
        undo_button = QPushButton("Undo")
        undo_button.clicked.connect(self.undo_last)
        undo_lay.addWidget(self._undo_label)
        undo_lay.addWidget(undo_button)
        self.statusBar().addPermanentWidget(self._undo_bar)
        self._undo_bar.hide()
        self._undo_timer = QTimer(self)
        self._undo_timer.setSingleShot(True)
        self._undo_timer.setInterval(15_000)
        self._undo_timer.timeout.connect(self._forget_undo)
        self._hold_tick = QTimer(self)
        self._hold_tick.setInterval(500)
        self._hold_tick.timeout.connect(self._tick_hold)
        self._hold_timer = QTimer(self)  # the delay of the next held message is over
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self.flush_outbox)
        graph.status_hook = self.status.report
        self.mailboxes.progress = self.status.progress

        # folders
        self.folder_tree = FolderPane(store)
        self.folder_tree.setMinimumWidth(160)
        self.folder_tree.folderSelected.connect(self._on_folder_selected)
        self.folder_tree.removeMailboxRequested.connect(self.remove_mailbox)
        self.folder_tree.createFolderRequested.connect(self._create_folder)
        self.folder_tree.renameFolderRequested.connect(self._rename_folder)
        self.folder_tree.deleteFolderRequested.connect(self.delete_folder)
        self.folder_tree.emptyFolderRequested.connect(self.empty_deleted_items)
        self.folder_tree.moveFolderRequested.connect(self.move_folder)
        self.folder_tree.pickMoveFolderRequested.connect(self.pick_move_folder)
        self.folder_tree.messagesDropped.connect(
            lambda ids, dest, copy: self.move_messages(ids, dest, copy))
        self.folder_tree.favoriteToggled.connect(
            lambda fid, on: self.favorites.set_favorite(fid, on))
        self._last_dest: dict[str, str] = {}  # mailbox -> last Move/Copy destination

        # Favorites: a box of their own above the folders, the line between them draggable
        self.favorites = FavoritesPane(store)
        self.favorites.folderSelected.connect(self._favorite_selected)
        self.favorites.messagesDropped.connect(
            lambda ids, dest, copy: self.move_messages(ids, dest, copy))
        self.folder_tree.folderSelected.connect(lambda _: self.favorites.clear_current())
        favorites_box = QWidget()
        flay = QVBoxLayout(favorites_box)
        flay.setContentsMargins(0, 0, 0, 0)
        flay.setSpacing(0)
        title = QLabel("  Favorites")
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        title.setContentsMargins(4, 4, 4, 2)
        flay.addWidget(title)
        flay.addWidget(self.favorites, 1)
        self.left = QSplitter(Qt.Orientation.Vertical)
        self.left.addWidget(favorites_box)
        self.left.addWidget(self.folder_tree)
        self.left.setStretchFactor(1, 1)  # a taller window grows the folders
        self.left.setChildrenCollapsible(False)
        self.left.setSizes([120, 600])
        self.left.setMinimumWidth(160)

        # messages: quick filter bar over the list
        self.filter_bar = FilterBar()
        self.filter_bar.changed.connect(self._refresh_messages)
        self.msg_list = MessageListView()
        self.msg_list.selectionModel().selectionChanged.connect(self._on_message_selected)
        self.msg_list.openRequested.connect(self.open_message)
        self.msg_list.toggleReadRequested.connect(self._toggle_read)
        self.msg_list.toggleFlagRequested.connect(self._toggle_flag)
        self.filter_bar.sort_button.clicked.connect(self._show_sort_menu)
        self.msg_list.header().sortIndicatorChanged.connect(self._update_sort_button)
        list_box = QWidget()
        lay = QVBoxLayout(list_box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.filter_bar)
        lay.addWidget(self.msg_list)
        self.older_bar = OlderMailBar()
        self.older_bar.requested.connect(self.download_older)
        self._downloading: set[str] = set()  # folders fetching older mail now
        self._no_older: set[str] = set()     # folders where the server had nothing older
        lay.addWidget(self.older_bar)

        self.msg_view = MessageView()
        self._connect_attachments(self.msg_view)
        self._save_dir: str | None = None  # where attachments were last saved
        # messages opened from .eml / .msg files, by the id their window uses ("file:...")
        self._mail_files: dict[str, MailFile] = {}
        self._file_rows: dict[str, dict] = {}  # the header of each, as a stored message's row
        self._attach_dir: str | None = None  # messages dragged into a new message, as .eml
        # meeting invitations seen this session: message id -> Invite (None: not an invitation)
        self._invites: dict[str, Invite | None] = {}
        self._invite_failed = False
        self._answering: set[str] = set()  # messages whose invitation is being answered

        self.content = QSplitter()
        self.content.addWidget(list_box)
        self.content.addWidget(self.msg_view)
        self.content.setChildrenCollapsible(False)
        self.outer = QSplitter()
        self.outer.addWidget(self.left)
        self.outer.addWidget(self.content)
        self.outer.setStretchFactor(1, 1)  # resizing the window grows the mail, not the folders
        self.outer.setSizes([240, 960])
        # Mail and Contacts are pages of one window, switched with the rail on the left.
        self.contacts_view = ContactsView(store, lambda: suggestions(self.store))
        self.contacts_view.composeRequested.connect(lambda to: self.new_mail(to))
        self.contacts_view.refreshRequested.connect(self.refresh_contacts)
        self.contacts_view.saveRequested.connect(self.save_contact)
        self.contacts_view.deleteRequested.connect(self.delete_contact)
        self.contacts_view.groupSaveRequested.connect(self.save_group)
        self.contacts_view.groupDeleteRequested.connect(self.delete_group)
        self.contacts_view.photoWanted.connect(self.fetch_photo)
        self._photos_pending: set[str] = set()
        self.calendar_page = CalendarPage(store)
        cp = self.calendar_page
        cp.rangeChanged.connect(lambda a, b: self._calendar_fetch_soon.start())
        cp.newEventRequested.connect(lambda s, e, all_day: self.new_event(s, e, all_day))
        cp.editRequested.connect(self.edit_event)
        cp.deleteRequested.connect(self.delete_event)
        cp.respondRequested.connect(self.respond_event)
        cp.refreshRequested.connect(lambda: self.refresh_calendar(calendars=True))
        cp.calendarToggled.connect(self.store.set_calendar_visible)
        self._calendar_fetch_soon = QTimer(self)  # wait for clicking through weeks to stop
        self._calendar_fetch_soon.setSingleShot(True)
        self._calendar_fetch_soon.setInterval(300)
        self._calendar_fetch_soon.timeout.connect(self.refresh_calendar)
        self._calendar_busy = False
        self.tasks_page = TasksPage(store)
        tp = self.tasks_page
        tp.newRequested.connect(lambda lid: self.new_task(list_id=lid or None))
        tp.quickAddRequested.connect(self.quick_add_task)
        tp.editRequested.connect(self.edit_task)
        tp.completeRequested.connect(self.complete_tasks)
        tp.dueRequested.connect(self.set_task_due)
        tp.categoryRequested.connect(self.set_task_category)
        tp.manageCategoriesRequested.connect(self.manage_categories)
        tp.deleteRequested.connect(self.delete_tasks)
        tp.openEmailRequested.connect(self.open_task_email)
        tp.refreshRequested.connect(self.refresh_tasks)
        self._tasks_busy = False
        self.reminder_window = ReminderWindow(self)
        rw = self.reminder_window
        rw.dismissRequested.connect(self.dismiss_reminders)
        rw.snoozeRequested.connect(self.snooze_reminders)
        rw.openRequested.connect(self._open_reminder)
        rw.joinRequested.connect(lambda url: QDesktopServices.openUrl(QUrl(url)))
        self.pages = QStackedWidget()
        self.pages.addWidget(self.outer)
        self.pages.addWidget(self.calendar_page)
        self.pages.addWidget(self.contacts_view)
        self.pages.addWidget(self.tasks_page)
        self.setCentralWidget(self.pages)
        self._contacts_busy = False

        # Session toggle in the View menu; its starting value comes from Preferences.
        self.images_action = QAction("Load remote &images", self)
        self.images_action.setCheckable(True)
        self.images_action.setChecked(self.settings.get("images/load_remote"))
        self.images_action.toggled.connect(self.msg_view.rerender)

        self._build_actions()
        self._build_nav()
        self._build_menus()
        self._build_toolbar()
        self.folder_tree.set_context_actions([self.act_add_shared, self.act_add_account])
        QApplication.instance().focusChanged.connect(self._update_edit_actions)
        self._update_edit_actions()
        self._update_message_actions()

        # Marking read after a delay in the reading pane; sending local changes shortly after.
        self._read_timer = QTimer(self)
        self._read_timer.setSingleShot(True)
        self._read_timer.timeout.connect(self._mark_viewed_read)
        self._send_timer = QTimer(self)
        self._send_timer.setSingleShot(True)
        self._send_timer.setInterval(1500)
        self._send_timer.timeout.connect(self._send_changes)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(600)  # after typing pauses
        self._search_timer.timeout.connect(self._search_server)

        # System integration: tray icon, desktop notifications, task manager badge.
        self._quitting = False
        self.tray = Tray(self, self.sync_current, self.quit_app)
        self.notifier = make_notifier(self.tray)
        self.notifier.activated.connect(self._open_from_notification)
        self.reminders = ReminderService(self.store, self.notifier, self.reminder_window,
                                         lambda: self.settings.get("reminders/enabled"))

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.sync_current)
        self.calendar_timer = QTimer(self)  # meetings arrive and move: every few minutes
        self.calendar_timer.setInterval(5 * 60_000)
        self.calendar_timer.timeout.connect(self.refresh_calendar)
        self.tasks_timer = QTimer(self)  # tasks change now and then: every ten minutes
        self.tasks_timer.setInterval(10 * 60_000)
        self.tasks_timer.timeout.connect(self.refresh_tasks)
        self.contacts_timer = QTimer(self)  # contacts change slowly: hourly is plenty
        self.contacts_timer.setInterval(60 * 60_000)
        self.contacts_timer.timeout.connect(self.refresh_contacts)
        self._clean_outbox_files()
        self._apply_settings()
        theme.listeners.append(self._retheme)  # a later theme change redraws what's here
        self._restore_layout()

        self._populate_folders()
        self._start_initial_sync()

    # -- background plumbing ------------------------------------------
    def _run(self, fn, on_done, *args, on_failed=None, activity: str | None = None, pool=None):
        """Run `fn` on a worker thread (of `pool`, else the shared ones); `activity` names it
        in the status indicator."""
        w = Worker(fn, *args)
        self._workers.add(w)
        token = self.status.begin(activity) if activity else None

        def cleanup():
            self._workers.discard(w)
            if token is not None:
                self.status.end(token)

        w.signals.done.connect(on_done)
        w.signals.done.connect(cleanup)
        w.signals.failed.connect(self._on_error)
        if on_failed is not None:
            w.signals.failed.connect(on_failed)
        w.signals.failed.connect(cleanup)
        (pool or self.pool).start(w)

    def _status_clicked(self):
        """The status indicator: sync now, or, when it says sign-in is needed, sign in."""
        if self.status.state == graph.SIGNIN:
            self.sign_in_again()
        else:
            self.sync_current()

    def _connection_changed(self, state: str, _detail: str):
        if state == graph.SIGNIN:  # (nothing opens by itself: a page nobody sees hangs things)
            self.statusBar().showMessage(
                "Sign-in needed: click the status indicator (bottom right) to sign in", 30_000)

    def sign_in_again(self):
        """Sign in again, in the browser, where the stored sign-in no longer works; then sync."""
        if getattr(self, "_signing_in", False):
            return
        self._signing_in = True
        self.statusBar().showMessage("Signing in… (finish in your browser)")

        def done(_renewed):
            self._signing_in = False
            self.statusBar().clearMessage()
            self.sync_current()

        def failed(msg: str):
            self._signing_in = False
            QMessageBox.warning(self, "Sign in", f"Signing in didn't finish.\n\n{msg}")

        self._run(self.mailboxes.sign_in_again, done, on_failed=failed,
                  activity="Signing in…")

    def _on_error(self, msg: str):
        if self.status.state in (graph.OFFLINE, graph.SIGNIN):
            return  # the indicator already says so; no need to repeat it on the left
        self.statusBar().showMessage(f"Error: {msg}", 10_000)

    def _sync_failed(self, _msg: str):
        self._syncing = False
        self._sync_after = None

    # -- startup ------------------------------------------------------
    def _start_initial_sync(self):
        """Open the mailboxes; on the first run (no account yet), the welcome wizard first."""
        if not self.mailboxes.has_accounts():
            QTimer.singleShot(0, self._welcome)  # (once the window is up)
            return
        self._initial_sync()

    def _welcome(self):
        wizard = WelcomeWizard(self)
        if not wizard.exec():
            self.msg_view.show_placeholder("No account yet: add one with File > Add account…")
            self.statusBar().showMessage("No account yet: File > Add account…")
            return
        self._initial_sync(sign_in=wizard.account())

    def _initial_sync(self, sign_in: dict | None = None):
        """Sign in first with `sign_in` ({"kind", "email"}: from the wizard), then open the
        mailboxes and sync the first Inbox."""
        mailboxes = self.mailboxes
        if sign_in is not None:
            self.statusBar().showMessage("Signing in… (finish in your browser)")

        def job():
            if sign_in is not None:
                mailboxes.add_account(sign_in["email"] or None)
            mailboxes.ensure_accounts()
            self._sync_all_folders()
            if not mailboxes.all():
                return None, None, []
            first, inbox = self._startup_folder()
            error, new = None, []
            if inbox:
                try:
                    new = first.sync.sync_folder(inbox).new_ids
                except Exception as exc:  # offline: still show what's stored locally
                    log.warning("first folder sync failed: %s", exc)
                    error = str(exc)
            return inbox, error, new

        def failed(msg: str):
            self._syncing = False
            if sign_in is None:
                return
            QMessageBox.warning(self, "Sign in", f"Signing in didn't finish.\n\n{msg}")
            if not mailboxes.has_accounts():
                self._welcome()  # (try again, or cancel)

        self._syncing = True
        self._run(job, self._initial_sync_done, on_failed=failed,
                  activity="Signing in…" if sign_in is not None else "Connecting…")

    def _startup_folder(self):
        """(mailbox, folder id) the view starts on: the top favorite, whatever folder of
        whichever mailbox; with no favorites, the first mailbox's Inbox."""
        top = next((r["id"] for r in self.store.favorite_folders()
                    if self.mailboxes.for_folder(r["id"]) is not None), None)
        if top:
            return self.mailboxes.for_folder(top), top
        first = self.mailboxes.all()[0]
        return first, self.store.well_known_folder(first.id, "inbox")

    def _sync_all_folders(self):
        """Send queued changes and refresh every mailbox's folder list and counts (worker
        thread). One mailbox failing, say a shared one whose access was taken away, doesn't
        stop the others."""
        for box in self.mailboxes.all():
            try:
                box.sync.send_changes()
            except Exception as exc:  # stays queued; mustn't hold up the folder refresh
                log.warning("sending changes for %s failed: %s", box.display_name, exc)
            try:
                box.sync.sync_folders()
            except Exception as exc:
                log.warning("folder sync failed for %s: %s", box.display_name, exc)

    def _initial_sync_done(self, payload):
        self._started = True
        inbox_id, error, new = payload
        self._populate_folders()
        if inbox_id:  # (the sync this starts is skipped below)
            favorites = self.store.favorite_folders()
            if favorites and favorites[0]["id"] == inbox_id:
                # The top favorite, in its own box. The pane may already show it as current
                # (the populate above keeps the selection), and then selecting it again
                # says nothing, so open its folder outright.
                self.favorites.select_folder(inbox_id, emit=False)
                self._favorite_selected(inbox_id)
            else:
                self.folder_tree.select_folder(inbox_id, emit=False)
                self._on_folder_selected(inbox_id)
        self._syncing = False
        if error:
            self.statusBar().showMessage(f"Couldn't sync, showing stored mail: {error}", 10_000)
        else:
            self.status.synced()
        self.timer.start()
        self._schedule_holds()
        self._notify_new(new)  # mail that arrived while WaddleMail was closed
        self.contacts_timer.start()
        self.refresh_contacts()
        self.calendar_timer.start()
        self.refresh_calendar(calendars=True)
        self.tasks_timer.start()
        self.refresh_tasks()
        self.reminders.start()
        QTimer.singleShot(3000, self._backfill_meetings)  # (after the first screen is up)

    def _backfill_meetings(self):
        """Once per folder: mark the stored messages that are meeting messages (mail from
        before WaddleMail asked for it). A job of its own, so a sync never waits for it."""
        boxes = list(self.mailboxes.all())

        def job():
            marked = 0
            for box in boxes:
                folders = sorted(self.store.folder_rows(box.id),
                                 key=lambda f: (f["well_known"] != "inbox", f["name"]))
                for f in folders:
                    if not self.store.message_count(f["id"]):
                        continue
                    try:
                        marked += box.sync.backfill_meetings(f["id"])
                    except Exception as exc:  # offline, say: the next start tries again
                        log.info("meeting messages in %s not marked: %s", f["name"], exc)
                        break
            return marked

        self._run(job, lambda marked: marked and self._refresh_messages(),
                  activity="Marking meeting messages…")

    # -- folders ------------------------------------------------------
    def _populate_folders(self):
        self.folder_tree.extra_totals = self.favorites.extra_totals = self._outbox_totals()
        self.folder_tree.populate()
        self.favorites.populate()
        self._update_unread_indicators()
        self._update_title()

    def _on_folder_selected(self, fid: str):
        if fid == self._current_folder:
            return
        self._current_folder = fid
        self._current_message = None
        self._update_title()
        self.msg_view.show_placeholder("Select a message.")
        self.filter_bar.clear(emit=False)  # a filter belongs to the folder it was typed in
        self.msg_list.clearSelection()
        self._refresh_messages()  # instant, from the local store
        self.msg_list.scrollToTop()
        self.sync_current(full=False)  # then this folder catches up in the background

    def _favorite_selected(self, fid: str):
        """A favorite opens its folder (the tree shows nothing selected meanwhile)."""
        self.folder_tree.clear_current()
        if fid == self._current_folder:
            return
        self._on_folder_selected(fid)

    def _update_title(self):
        folder = self.store.folder_row(self._current_folder) if self._current_folder else None
        box = self.mailboxes.for_folder(self._current_folder) if self._current_folder else None
        if folder is None or box is None:
            self.setWindowTitle("WaddleMail")
        else:
            self.setWindowTitle(f"{folder['name']} – {box.display_name} – WaddleMail")

    # -- mailboxes ----------------------------------------------------
    def add_account(self):
        """File > Add account: what kind, and its address (filled in on the sign-in page)."""
        if self._syncing:
            self.statusBar().showMessage("Wait for the current sync to finish", 4000)
            return
        dlg = AddAccountDialog(self)
        if not dlg.exec():
            return
        account = dlg.account()
        if account["kind"] != M365:
            return
        if not self._started:  # (no account yet: this one starts everything)
            self._initial_sync(sign_in=account)
            return
        self.statusBar().showMessage("Signing in… (finish in your browser)")
        self._syncing = True

        def job():
            box = self.mailboxes.add_account(account["email"] or None)
            box.sync.sync_folders()
            return box.id

        def failed(msg: str):
            self._syncing = False
            QMessageBox.warning(self, "Add account", f"The account wasn't added.\n\n{msg}")

        self._run(job, self._mailbox_added, on_failed=failed, activity="Signing in…")

    def add_shared_mailbox(self):
        accounts = [(b.account_id, b.display_name) for b in self.mailboxes.all() if not b.shared]
        if not accounts:
            self.statusBar().showMessage("Sign in first", 4000)
            return
        dlg = SharedMailboxDialog(accounts, self)
        if not dlg.exec():
            return
        v = dlg.values()
        self.statusBar().showMessage(f"Opening {v['address']}…")
        self._syncing = True

        def job():
            return self.mailboxes.add_shared(v["account_id"], v["address"], v["display_name"]).id

        def failed(msg: str):
            self._syncing = False
            QMessageBox.warning(
                self, "Add shared mailbox",
                f"Couldn't open {v['address']}.\n\nCheck the address and that you've been "
                f"given access to the mailbox or some of its folders.\n\n{msg}")

        self._run(job, self._mailbox_added, on_failed=failed, activity="Opening mailbox…")

    def _mailbox_added(self, mailbox_id: str):
        self._syncing = False
        self._populate_folders()
        self.contacts_view.reload()  # (another account to choose contacts from)
        inbox = self.store.well_known_folder(mailbox_id, "inbox")
        if inbox:
            self.folder_tree.select_folder(inbox)
        self.statusBar().showMessage("Mailbox added", 3000)

    def remove_mailbox(self, mailbox_id: str):
        box = self.mailboxes.get(mailbox_id)
        if box is None:
            return
        if box.shared:
            gone = {box.id}
            q = (f"Remove {box.display_name} from the folder pane?\n\nIts locally stored mail "
                 "is deleted; nothing changes on the server.")
        else:
            gone = {b.id for b in self.mailboxes.all() if b.account_id == box.account_id}
            q = (f"Sign out of {box.display_name}?\n\nIts locally stored mail and any shared "
                 "mailboxes opened with it are removed from this computer.")
        if QMessageBox.question(self, "WaddleMail", q) != QMessageBox.StandardButton.Yes:
            return
        if self._current_folder and self.store.folder_mailbox(self._current_folder) in gone:
            self._current_folder = self._current_message = None
            self.msg_list.set_messages([], False)
            self.msg_view.show_placeholder("Select a folder.")
        self.mailboxes.remove(mailbox_id)
        self._populate_folders()
        self.contacts_view.reload()
        self.calendar_page.reload_calendars()

    # -- folder management --------------------------------------------
    def new_folder(self):
        """New subfolder of the selected folder (File > New > Folder)."""
        item = self.folder_tree.currentItem()
        if item is None:
            self.statusBar().showMessage("Select a folder or mailbox first", 4000)
            return
        if not self.folder_tree.can_hold_folders(item):
            self.statusBar().showMessage(f"{item.text(0)} can't contain folders", 4000)
            return
        self.folder_tree.setFocus()
        self.folder_tree.start_new_folder()

    def _name_problem(self, mailbox_id: str, parent_id: str, name: str,
                      exclude: str | None = None) -> str | None:
        """Why `name` can't be used under `parent_id` ("" = top of the mailbox), if it can't."""
        parent = self.store.folder_row(parent_id) if parent_id else None
        if parent is not None and parent["well_known"] in NO_SUBFOLDERS:
            return f"{parent['name']} can't contain folders."
        if not name:
            return "A folder needs a name."
        if len(name) > 255:
            return "That name is too long."
        rows = self.store.folder_rows(mailbox_id)
        ids = {r["id"] for r in rows}
        for r in rows:
            sibling_parent = r["parent_id"] if r["parent_id"] in ids else ""
            if sibling_parent == parent_id and r["id"] != exclude \
                    and r["name"].casefold() == name.casefold():
                return f"There is already a folder called \"{r['name']}\" there."
        return None

    def _folder_failed(self, title: str, msg: str):
        self._populate_folders()  # put the pane back the way the store has it
        QMessageBox.warning(self, title, msg)

    def _create_folder(self, mailbox_id: str, parent_id: str, name: str):
        box = self.mailboxes.get(mailbox_id)
        problem = self._name_problem(mailbox_id, parent_id, name) if box else "No such mailbox."
        if problem:
            self._folder_failed("New folder", problem)
            return
        self.statusBar().showMessage(f"Creating {name}…")

        def job():
            folder = box.graph.create_folder(name, parent_id or None)
            box.sync.sync_folders()
            return folder["id"]

        def done(folder_id: str):
            self._populate_folders()
            self.folder_tree.select_folder(folder_id)
            self.statusBar().showMessage(f"Created {name}", 3000)

        self._run(job, done, activity="Creating folder…",
                  on_failed=lambda msg: self._folder_failed(
                      "New folder", f"Couldn't create \"{name}\".\n\n{msg}"))

    def _rename_folder(self, folder_id: str, name: str):
        row = self.store.folder_row(folder_id)
        box = self.mailboxes.for_folder(folder_id)
        if row is None or box is None:
            return
        ids = {r["id"] for r in self.store.folder_rows(box.id)}
        parent = row["parent_id"] if row["parent_id"] in ids else ""
        problem = self._name_problem(box.id, parent, name, exclude=folder_id)
        if problem:
            self._folder_failed("Rename folder", problem)
            return

        def job():
            box.graph.rename_folder(folder_id, name)
            box.sync.sync_folders()

        def done(_):
            self._populate_folders()
            self.statusBar().showMessage(f"Renamed to {name}", 3000)

        self._run(job, done, activity="Renaming folder…",
                  on_failed=lambda msg: self._folder_failed(
                      "Rename folder", f"Couldn't rename \"{row['name']}\".\n\n{msg}"))

    def delete_folder(self, folder_id: str):
        """Move a folder to Deleted Items, as Outlook does; one already in Deleted Items is
        deleted for good."""
        row = self.store.folder_row(folder_id)
        box = self.mailboxes.for_folder(folder_id)
        if row is None or box is None or row["well_known"]:
            return
        in_trash = any(r["well_known"] == "deleteditems" for r in self.store.folder_path(folder_id))
        subtree = self.store.folder_subtree(folder_id)
        items = sum(r["total"] or 0 for r in subtree)
        parts = [f"{items} message{'s' if items != 1 else ''}"]
        if len(subtree) > 1:
            n = len(subtree) - 1
            parts.append(f"{n} subfolder{'s' if n != 1 else ''}")
        contents = " and ".join(parts)
        if in_trash:
            title = "Delete folder permanently"
            q = (f"Permanently delete \"{row['name']}\" and its {contents}?\n\n"
                 "This can't be undone.")
        else:
            title = "Delete folder"
            q = f"Move \"{row['name']}\" and its {contents} to Deleted Items?"
        if QMessageBox.question(self, title, q) != QMessageBox.StandardButton.Yes:
            return
        gone = {r["id"] for r in subtree}
        self.statusBar().showMessage(f"Deleting {row['name']}…")

        def job():
            if in_trash:
                box.graph.delete_folder(folder_id)
            else:
                box.graph.move_folder(folder_id, "deleteditems")
            box.sync.sync_folders()

        def done(_):
            if in_trash and self._current_folder in gone:
                # the folder we were looking at no longer exists: go to the Inbox
                self._current_folder = None
                inbox = self.store.well_known_folder(box.id, "inbox")
                self._populate_folders()
                if inbox:
                    self.folder_tree.select_folder(inbox)
            else:
                self._populate_folders()
            self.statusBar().showMessage(f"Deleted {row['name']}", 3000)

        self._run(job, done, activity="Deleting folder…",
                  on_failed=lambda msg: self._folder_failed(
                      title, f"Couldn't delete \"{row['name']}\".\n\n{msg}"))

    # -- message list ---------------------------------------------------
    def _box_of(self, message_id: str):
        """The mailbox a message is in. A search can list mail of other folders (and, with
        `in:all`, other mailboxes) than the one open, so ask the message, not the folder."""
        row = self.store.message_row(message_id)
        box = self.mailboxes.for_folder(row["folder_id"]) if row is not None else None
        return box or (self.mailboxes.for_folder(self._current_folder)
                       if self._current_folder else None)

    def _by_mailbox(self, ids: list[str]):
        """`ids` grouped by their mailbox: [(mailbox, [id, ...]), ...]."""
        groups: dict[str, tuple] = {}
        for mid in ids:
            box = self._box_of(mid)
            if box is not None:
                groups.setdefault(box.id, (box, []))[1].append(mid)
        return list(groups.values())

    def _refresh_messages(self):
        if not self._current_folder:
            return
        self.msg_list.model_.set_colors(self.store.category_colors())
        words = self.filter_bar.search_text()
        hits = self._server_hits.get((self._current_folder, words)) if words else None
        q = search_query.parse(words)
        folders = self.store.folders_in_scope(self._current_folder, q.scope)
        rows = self.store.list_messages(self._current_folder, since=self._list_cutoff(),
                                        also_ids=hits, folder_ids=folders,
                                        **{**self.filter_bar.criteria(), "search": q})
        folder = self.store.folder_row(self._current_folder)
        if folder is not None and folder["well_known"] == "outbox" and not words:
            box = self.mailboxes.for_folder(self._current_folder)
            rows = self.store.outbox_rows(folder["mailbox_id"], folder["id"],
                                          box.display_name if box else "") + list(rows)
        # messages waiting for a send time: held by the server, or still here in the Outbox
        held = self.store.scheduled_map()
        for item in self.store.outbox_items():
            due = json.loads(item["payload"]).get("deliver_at")
            if due and due > time.time():
                held[f"outbox:{item['id']}"] = due
        self.msg_list.model_.scheduled = held
        self.msg_list.model_.follow_ups = self.store.follow_up_map()
        self.msg_list.folder_id = self._current_folder  # for dragging messages out
        self.msg_list.set_messages(rows, bool(folder) and folder["well_known"] in OUTGOING
                                   and folders is None)
        self._update_message_actions()
        self._update_older_bar()
        if not words:
            self._search_note = ""
            self._search_timer.stop()
        elif hits is None and self.settings.get("search/server"):
            self._search_note = "searching server…"
            # restart the wait only for new words, not for every refresh (syncs, read marks)
            query = (self._current_folder, words)
            if not self._search_timer.isActive() or self._pending_search != query:
                self._pending_search = query
                self._search_timer.start()
        self.filter_bar.set_count(len(rows), self._search_note if words else "")

    def _search_server(self):
        """Ask the server for matches (in the current folder, or with `in:mailbox` / `in:all`
        in every folder of one or all mailboxes), including mail whose body was never
        downloaded or that is older than the sync window. Hits are stored like synced mail,
        then shown alongside the local matches."""
        fid, words = self._current_folder, self.filter_bar.search_text()
        box = self.mailboxes.for_folder(fid) if fid else None
        if box is None or not words:
            return
        q = search_query.parse(words)
        boxes = self.mailboxes.all() if q.scope == "all" else [box]
        asks = []  # (mailbox, folder or None for every folder, KQL, KQL without dates)
        for b in boxes:
            me = [b.address or b.display_name]
            kql = search_query.kql(q, me)
            if kql:
                asks.append((b, fid if q.scope == "folder" else None, kql,
                             search_query.kql(q, me, dates=False)))
        if not asks:  # nothing the server can look at (only flags, exclusions, ...)
            self._search_note = ""
            self.filter_bar.set_count(len(self._listed_ids()), "")
            return
        self._search_gen += 1
        gen = self._search_gen

        def job():
            ids: list[str] = []
            failures: list[str] = []
            for b, folder, kql, plain in asks:
                try:
                    items = b.graph.search_kql(folder, kql, fallback=plain)
                except Exception as exc:  # one mailbox may be offline or refuse; show the rest
                    log.info("server search failed for %s: %s", b.display_name, exc)
                    failures.append(str(exc))
                    continue
                self.store.apply_message_changes(folder or fid, items)
                ids += [i["id"] for i in items]
            if failures and len(failures) == len(asks):
                raise RuntimeError(failures[0])
            return gen, fid, words, ids

        def done(payload):
            gen_, fid_, words_, ids = payload
            self._server_hits[(fid_, words_)] = ids
            if gen_ == self._search_gen:
                self._search_note = f"{len(ids)} on server" if ids else "none on server"
                self._refresh_messages()

        def failed(msg: str):
            if gen == self._search_gen:
                self._search_note = "server search unavailable"
                self.filter_bar.set_count(len(self._listed_ids()), self._search_note)

        self._run(job, done, on_failed=failed, activity="Searching server…")

    def _listed_ids(self) -> list[str]:
        return [m["id"] for m in self.msg_list.model_.root.messages()]

    def send_receive(self):
        """F5: sync, and try the whole Outbox again (refused messages too)."""
        self.flush_outbox(everything=True)
        self.sync_current()

    def sync_current(self, full: bool = True):
        """Sync the folder shown. `full` (the timer, Send/Receive, after sending): every
        account's Inbox and every mailbox's folder list and counts too. Not full (opening a
        folder): just that folder, so switching folders stays quick in a big mailbox."""
        fid = self._current_folder
        box = self.mailboxes.for_folder(fid) if fid else None
        if box is None:
            return
        if self._syncing:  # once this one is done, catch up with where you are now
            self._sync_after = self._sync_after or (full and "full") or "folder"
            return
        self._syncing = True

        max_age_days = self.settings.get("cache/max_age_days")  # read on the UI thread

        def job():
            pending = self.store.pending_count()  # (a change of yours refused: shown undone)
            res = box.sync.sync_folder(fid)
            try:  # sizes come separately (one cheap request, only when some are missing)
                box.sync.fill_sizes(fid)
            except Exception as exc:
                log.info("message sizes not fetched: %s", exc)
            new = list(res.new_ids)
            if not full:
                return fid, res, new, False, pending != self.store.pending_count()
            # Every account's Inbox too, so new mail is noticed (and announced) wherever
            # you are. Shared mailboxes only get their counts refreshed.
            for other in self.mailboxes.all():
                inbox = None if other.shared else self.store.well_known_folder(other.id, "inbox")
                if inbox and inbox != fid:
                    try:
                        new += other.sync.sync_folder(inbox).new_ids
                    except Exception as exc:
                        log.warning("inbox sync failed for %s: %s", other.display_name, exc)
            self._sync_all_folders()  # refresh unread counts / new folders everywhere
            if max_age_days:
                self.store.purge_bodies_older_than(max_age_days)
            return fid, res, new, True, pending != self.store.pending_count()

        self._run(job, self._sync_done, on_failed=self._sync_failed,
                  activity="Syncing with server…" if full else "Syncing this folder…")

    def _sync_done(self, payload):
        self._syncing = False
        fid, res, new, full, sent_changes = payload
        for box in self.mailboxes.all():  # say it (once) if the server won't give these
            refused = [what for what, why in (("replied/forwarded marks",
                                               box.sync.verbs_refused),
                                              ("message sizes", box.sync.sizes_refused)) if why]
            if refused and not getattr(box, "_told_refused", False):
                box._told_refused = True
                self.statusBar().showMessage(
                    f"The server didn't send {' or '.join(refused)} for {box.display_name}",
                    15_000)
        self.status.synced()
        self.flush_outbox()  # connected again: what's waiting goes out
        self._notify_new(new)
        changed = bool(res.upserted or res.removed)
        if changed:  # new mail may match a search: ask the server again
            self._server_hits = {k: v for k, v in self._server_hits.items() if k[0] != fid}
        if full:
            self._populate_folders()  # (new folders, everyone's counts)
        else:
            self._counts_changed()
        if fid == self._current_folder and (changed or sent_changes):
            self._refresh_messages()  # (not again for nothing: a big folder takes a moment)
        later, self._sync_after = self._sync_after, None
        if later:  # (asked for while this one ran: another folder, or a full sync)
            self.sync_current(full=later == "full")

    def _on_message_selected(self, *_):
        self._update_message_actions()
        self._read_timer.stop()
        # One row (a message, or a conversation: its newest message) shows in the pane.
        shown = self.msg_list.shown_id()
        if shown is None:
            self._current_message = None
            n = len(self.msg_list.selected_ids())
            self.msg_view.show_placeholder(
                f"{n} messages selected." if n else "Select a message.")
            return
        if shown == self._current_message:
            return
        self._current_message = shown
        if not self.msg_view.isHidden():  # reading pane is on
            self._show_in_pane(shown)

    def _show_in_pane(self, mid: str):
        if self.outbox_id(mid) is not None:  # a message waiting in the Outbox
            row = next((r for r in self.msg_list.model_.root.messages() if r["id"] == mid),
                       None)
            if row is not None:
                self.msg_view.show_message(row)
                self._show_outbox_item(self.outbox_id(mid), self.msg_view)
            return
        row = self.store.message_row(mid)
        box = self._box_of(mid)
        if row is None or box is None:
            return
        self.msg_view.show_message(row)
        self._load_attachments(box, row, lambda items: self.msg_view.set_attachments(mid, items))
        self._load_invite(box, row)
        self._run(lambda: (mid, box.bodies.get(mid)), self._body_ready,
                  on_failed=lambda msg: self._body_failed(mid, msg),
                  activity=None if self.store.has_body(mid) else "Downloading message…")
        if self.settings.get("read/mark_on_view") and not row["is_read"]:
            self._read_timer.start(self.settings.get("read/mark_delay_sec") * 1000)

    def _body_ready(self, payload):
        mid, body = payload
        if mid != self.msg_view.message_id:  # user already moved on
            return
        self.msg_view.set_body(body.content_type, body.content, self.images_action.isChecked())
        self.statusBar().showMessage("Loaded from local cache" if body.from_cache
                                     else "Fetched from server and cached", 3000)

    def _body_failed(self, mid: str, msg: str):
        if mid == self.msg_view.message_id:
            self.msg_view.reader.setHtml(placeholder(f"Couldn't load this message: {msg}"))

    def open_message(self, mid: str):
        """Open one message in its own window (double-click / Enter) and mark it read. One
        waiting in the Outbox, or in your Drafts, opens to edit."""
        if self.outbox_id(mid) is not None:
            self.edit_outbox_item(self.outbox_id(mid))
            return
        row = self.store.message_row(mid)
        box = self._box_of(mid)
        if row is None or box is None:
            return
        if not box.shared and self._is_draft(row):
            self.edit_draft(mid)
            return
        # (no parent yet: a main-window parent would make Del delete it from the main window)
        delete = QAction(iconset.load("trash-2"), "Delete")
        delete.setShortcut(QKeySequence.StandardKey.Delete)
        delete.setToolTip("Delete: to Deleted Items (Del)")
        task = QAction(iconset.load("square-check-big"), "Task")
        task.setToolTip("Create a task from this message")
        task.triggered.connect(lambda: self.task_from_message(mid))
        win = MessageWindow(row, self.images_action.isChecked(), [task, delete],
                            lambda copy: self.move_messages([mid], copy=copy, parent=win), self,
                            respond=lambda kind: self.respond(kind, mid))
        delete.setParent(win)
        task.setParent(win)
        delete.triggered.connect(lambda: self.delete_messages([mid], parent=win) and win.close())
        self._windows.add(win)
        win.destroyed.connect(lambda *_: self._windows.discard(win))
        self._connect_attachments(win.view)  # (this connects the invitation's buttons too)
        win.show()
        self._load_attachments(box, row, win.set_attachments)
        self._load_invite(box, row)
        self._run(lambda: box.bodies.get(mid),
                  lambda body: win.set_body(body.content_type, body.content),
                  activity=None if self.store.has_body(mid) else "Downloading message…",
                  on_failed=win.show_error)
        self.mark_read([mid], True)

    # -- received attachments -------------------------------------------------
    def _connect_attachments(self, view: MessageView):
        view.attachments.open_requested.connect(self.open_attachments)
        view.attachments.save_requested.connect(self.save_attachments)
        view.invite.respond_requested.connect(self.respond_invite)

    # -- meeting invitations ----------------------------------------------------
    def _load_invite(self, box, row):
        """If the message is a meeting invitation, show it with Accept / Tentative / Decline.
        Asks the server (one request per message viewed; ordinary mail comes back with no
        event and is remembered as such), and never reports a failure: it's only a bonus."""
        mid = row["id"]
        if box.shared or self.outbox_id(mid) is not None:  # (not someone else's calendar)
            return
        if mid in self._invites:
            if self._invites[mid] is None:
                return
            self._show_invite(mid, self._invites[mid])  # at once; refreshed below

        def job():
            try:
                return parse_invite(box.graph.message_event(mid))
            except Exception as exc:
                # (the first is logged where it shows; a mailbox that is offline would repeat)
                first = not self._invite_failed
                self._invite_failed = True
                log.log(logging.INFO if first else logging.DEBUG,
                        "invitation check of %s failed: %s", mid, exc)
                return False  # unknown: try again next time

        def done(inv):
            if inv is not False:
                self._show_invite(mid, inv)

        self._run(job, done)

    def _show_invite(self, mid: str, inv: Invite | None):
        self._invites[mid] = inv
        if inv is not None:  # (for the list's calendar icon: it knows from now on)
            self.store.set_meeting(mid, "eventMessage" if inv.cancelled
                                   else "eventMessageRequest")
        self.msg_view.set_invite(mid, inv)
        for win in self._windows:
            if win.message_id == mid:
                win.set_invite(mid, inv)

    def respond_invite(self, mid: str, event_id: str, response: str):
        """Accept / tentatively accept / decline the meeting a message invites you to (the
        organizer is told); then show your answer."""
        row = self.store.message_row(mid)
        box = self.mailboxes.for_folder(row["folder_id"]) if row else None
        old = self._invites.get(mid)
        if box is None or old is None or mid in self._answering:
            return  # (an answer already on its way is never sent twice: the organizer is told)
        self._answering.add(mid)
        words = {"accept": "Accepted", "tentativelyAccept": "Tentatively accepted",
                 "decline": "Declined"}

        def job():
            box.graph.respond_event(event_id, response)

        def done(_):
            self._answering.discard(mid)
            self._show_invite(mid, old.answered(response))
            self.statusBar().showMessage(f"{words[response]}: {old.subject}", 4000)
            self.refresh_calendar()  # the event is now accepted (or gone, if declined)

        def failed(msg):
            self._answering.discard(mid)
            self._show_invite(mid, old)  # buttons back
            QMessageBox.warning(self, "Meeting", f"Couldn't send the response.\n\n{msg}")

        self._run(job, done, activity="Sending response…", on_failed=failed)

    def _load_attachments(self, box, row, show):
        """List a message's attachments (not the pictures in its body) for `show`."""
        if not row["has_attachments"]:
            return
        item = box.graph.message_path(row["id"])
        self._run(lambda: [a for a in box.graph.attachments(item) if not a.get("isInline")],
                  show)

    def _download(self, mid: str, items: list[dict], folder: str, paths=None):
        """A job writing attachments into `folder` (or to `paths`); returns the paths."""
        mail_file = self._mail_files.get(mid)
        if mail_file is not None:  # from a file: already in memory
            def fetch(att):
                return mail_file.attachments[att["id"]].data
        else:
            row = self.store.message_row(mid)
            box = self.mailboxes.for_folder(row["folder_id"]) if row else None
            if box is None:
                return None
            item = box.graph.message_path(mid)

            def fetch(att):
                return box.graph.attachment_content(item, att["id"])

        def job():
            out = []
            for i, att in enumerate(items):
                path = paths[i] if paths else unique_path(folder, file_name(att))
                data = fetch(att)
                with open(path, "wb") as fh:
                    fh.write(data)
                out.append(path)
            return out
        return job

    def open_attachments(self, mid: str, items: list[dict]):
        """Download to a private temporary folder and open with the desktop's app."""
        job = self._download(mid, items, tempfile.mkdtemp(prefix="waddlemail-"))
        if job is None:
            return

        def done(paths):
            for path in paths:
                if is_mail_file(path):  # a message: in a window of ours
                    self.open_mail_files([path])
                else:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(path))

        self._run(job, done, on_failed=lambda msg: QMessageBox.warning(
            self, "Open attachment", f"The attachment couldn't be opened.\n\n{msg}"),
                  activity="Downloading attachment…")

    def save_attachments(self, mid: str, items: list[dict]):
        """One: Save as; several: into a folder (names already there get " (2)")."""
        parent = QApplication.activeWindow() or self
        start = self._save_dir or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DownloadLocation) or os.path.expanduser("~")
        if len(items) == 1:
            path, _ = QFileDialog.getSaveFileName(parent, "Save attachment",
                                                  os.path.join(start, file_name(items[0])))
            if not path:
                return
            folder, paths = os.path.dirname(path), [path]
        else:
            folder = QFileDialog.getExistingDirectory(parent, "Save attachments to", start)
            if not folder:
                return
            paths = None
        self._save_dir = folder
        job = self._download(mid, items, folder, paths)
        if job is None:
            return

        def done(saved):
            what = os.path.basename(saved[0]) if len(saved) == 1 else f"{len(saved)} attachments"
            self.statusBar().showMessage(f"Saved {what} to {folder}", 5000)

        self._run(job, done, on_failed=lambda msg: QMessageBox.warning(
            parent, "Save attachment", f"The attachment wasn't saved.\n\n{msg}"),
                  activity="Saving attachment…")

    # -- messages saved as files (.eml, .msg) ---------------------------------
    def choose_mail_files(self):
        """File > Open message file…"""
        start = self._save_dir or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DownloadLocation) or os.path.expanduser("~")
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open message file", start,
            "Email messages (*.eml *.msg);;All files (*)")
        if paths:
            self._save_dir = os.path.dirname(paths[0])
            self.open_mail_files(paths)

    def open_from_outside(self, paths: list[str]):
        """Another start of WaddleMail (a double-click on an .eml in the file manager, say)
        handed its files to this one."""
        self.tray.show_window()
        self.open_mail_files(paths)

    def open_mail_files(self, paths: list[str]):
        """Each file in a window of its own (read only: nothing is added to a mailbox)."""
        for path in paths:
            label = os.path.basename(path)
            self._run(lambda path=path: load_mail_file(path),
                      lambda mf, label=label: self._show_mail_file(mf, label),
                      on_failed=lambda msg, label=label: QMessageBox.warning(
                          self, "Open message", f"{label} couldn't be opened.\n\n{msg}"),
                      activity="Opening message…")

    def _show_mail_file(self, mf: MailFile, label: str):
        mid = f"file:{uuid.uuid4().hex}"
        self._mail_files[mid] = mf
        row = {"id": mid, "subject": mf.subject or label, "sender_name": mf.sender[0],
               "sender_addr": mf.sender[1],
               "to_recipients": json.dumps([list(p) for p in mf.to]),
               "cc_recipients": json.dumps([list(p) for p in mf.cc]),
               "received": mf.date.astimezone(dt.timezone.utc).isoformat() if mf.date else None}
        self._file_rows[mid] = row
        win = MessageWindow(row, self.images_action.isChecked(), [], None, self,
                            respond=lambda kind: self.respond_to_file(kind, mid))
        self._windows.add(win)

        def gone(*_):
            self._windows.discard(win)
            self._mail_files.pop(mid, None)
            self._file_rows.pop(mid, None)
        win.destroyed.connect(gone)
        self._connect_attachments(win.view)
        win.show()
        win.set_attachments([{"id": i, "name": a.name, "size": len(a.data),
                              "contentType": a.content_type}
                             for i, a in enumerate(mf.attachments)])
        body = resolve_cids(mf.body, mf.inline) if mf.body_type == "html" else mf.body
        win.set_body(mf.body_type, body)

    def respond_to_file(self, kind: str, mid: str):
        """Reply / reply all / forward a message opened from a file. There is no copy of it on
        the server to answer, so this is a new message made to look like the answer: its
        recipients, subject and quoted text filled in, and, for a forward, the message's
        files attached (as real files, uploaded when it's sent)."""
        mf, row = self._mail_files.get(mid), self._file_rows.get(mid)
        accounts = self._compose_accounts()
        if mf is None or row is None:
            return
        if not accounts:
            self.statusBar().showMessage("Sign in first", 4000)
            return
        # from the account the message was sent to if you have it, else the one in view
        mine = {addr.lower(): acc for acc, addr in accounts}
        account_id = next((mine[a.lower()] for _, a in (*mf.to, *mf.cc, *mf.bcc)
                           if a.lower() in mine), None)
        if account_id is None:
            box = self.mailboxes.for_folder(self._current_folder) if self._current_folder else None
            account_id = box.account_id if box else accounts[0][0]
        body = resolve_cids(mf.body, mf.inline) if mf.body_type == "html" else mf.body
        files: list[Attachment] = []
        if kind == "forward":
            folder = self._temp_dir()
            for att in mf.attachments:
                path = unique_path(folder, file_name({"name": att.name}))
                with open(path, "wb") as fh:
                    fh.write(att.data)
                files.append(Attachment.from_file(path))
                files[-1].content_type = att.content_type
        win = self._compose(kind=kind, original={**row, "id": None},
                            original_body=(mf.body_type, body), account_id=account_id,
                            original_attachments=files, detached=True)
        win.sender.setEnabled(True)

    def _temp_dir(self) -> str:
        """A private folder for files made on the way (removed when WaddleMail quits)."""
        if self._attach_dir is None:
            self._attach_dir = tempfile.mkdtemp(prefix="waddlemail-")
            atexit.register(shutil.rmtree, self._attach_dir, True)
        return self._attach_dir

    def attach_messages(self, win: ComposeWindow, folder_id: str, ids: list[str]):
        """Messages dragged from the list into a message being written go along as .eml
        files, as Outlook does."""
        box = self.mailboxes.for_folder(folder_id)
        wanted = []
        for mid in ids:
            if self.outbox_id(mid) is None:  # (one waiting in the Outbox has no copy on the server)
                row = self.store.message_row(mid)
                wanted.append((mid, row["subject"] if row else ""))
        if box is None or not wanted:
            self.statusBar().showMessage("Those messages can't be attached yet", 4000)
            return
        folder = self._temp_dir()

        def job():
            out = []
            for mid, subject in wanted:
                data = box.graph.message_mime(mid)
                path = unique_path(folder, eml_name(subject or ""))
                with open(path, "wb") as fh:
                    fh.write(data)
                out.append(path)
            return out

        def done(paths):
            if win not in self._windows:  # closed meanwhile
                return
            refused = win.attachments.add_files(paths)
            if refused:
                QMessageBox.warning(win, "Attach", "Not attached:\n" + "\n".join(refused))

        def failed(msg):
            QMessageBox.warning(win if win in self._windows else self, "Attach",
                                f"The message couldn't be attached.\n\n{msg}")

        self._run(job, done, on_failed=failed,
                  activity="Attaching message…" if len(wanted) == 1 else "Attaching messages…")

    # -- older mail ---------------------------------------------------------
    def _update_older_bar(self):
        fid = self._current_folder
        folder = self.store.folder_row(fid) if fid else None
        if folder is None or fid in self._no_older or self.filter_bar.active():
            self.older_bar.hide()
            return
        missing = (folder["total"] or 0) - self.store.message_count(fid)
        self.older_bar.show_missing(missing, busy=fid in self._downloading)

    def download_older(self):
        """Fetch the next 500 messages older than what this folder has stored."""
        fid = self._current_folder
        box = self.mailboxes.for_folder(fid) if fid else None
        if box is None or fid in self._downloading:
            return
        self._downloading.add(fid)
        self._update_older_bar()

        def done(count: int):
            self._downloading.discard(fid)
            if count == 0:  # the rest aren't messages we can list (or are already here)
                self._no_older.add(fid)
            if fid == self._current_folder:
                self._refresh_messages()
            self.statusBar().showMessage(
                f"Downloaded {count} older message{'s' if count != 1 else ''}", 4000)

        def failed(_msg: str):
            self._downloading.discard(fid)
            self._update_older_bar()

        self._run(lambda: box.sync.fetch_older(fid), done, on_failed=failed,
                  activity="Downloading older mail…")

    # -- contacts -----------------------------------------------------------
    _NEW = {"mail": ("New Mail", "mail-plus", "New mail message (Ctrl+N)"),
            "calendar": ("New Event", "calendar-plus", "New event (Ctrl+Shift+E)"),
            "contacts": ("New Contact", "user-plus", "New contact (Ctrl+Shift+C)"),
            "tasks": ("New Task", "square-check-big", "New task (Ctrl+Shift+T)")}

    def _update_new_button(self, page: str):
        text, icon, tip = self._NEW[page]
        self.new_btn.setText(text)
        self.new_btn.setIcon(iconset.load(icon))
        self.new_btn.setToolTip(f"{tip}; the arrow offers the others")
        self._new_page = page

    def _new_for_page(self):
        {"calendar": self.new_event, "contacts": self.new_contact,
         "tasks": lambda: self.new_task(list_id=self.tasks_page.current_list() or None)}.get(
            self._new_page, self.new_mail)()

    def new_contact(self):
        self.contacts_view.new_contact()

    def show_page(self, page: str):
        """"mail", "calendar", "contacts" or "tasks"."""
        widget = {"contacts": self.contacts_view, "calendar": self.calendar_page,
                  "tasks": self.tasks_page}.get(page, self.outer)
        self.pages.setCurrentWidget(widget)
        self._nav[page].setChecked(True)
        self._update_new_button(page)
        if page == "contacts":
            self.contacts_view.search.setFocus()
        elif page == "calendar":
            self.calendar_page.grid.setFocus()
        elif page == "tasks":
            self.tasks_page.reload()
            self.tasks_page.tree.setFocus()

    def refresh_contacts(self):
        """Download contacts, contact groups and the directory for every account, and
        recount the people you write to (from Sent Items, synced here too)."""
        if self._contacts_busy:
            return
        boxes = [b for b in self.mailboxes.all() if b.contacts is not None]
        if not boxes:
            return
        self._contacts_busy = True

        def job():
            problems = []
            for box in boxes:
                res = box.contacts.refresh()
                problems += [f"{box.display_name}: {p}" for p in res.problems]
                if res.groups is None:
                    problems.append(f"{box.display_name}: contact groups are unavailable "
                                    "(Microsoft offers them only in a preview API).")
                sent = self.store.well_known_folder(box.id, "sentitems")
                if sent:
                    try:
                        box.sync.sync_folder(sent)
                    except Exception as exc:
                        log.warning("sent items sync failed: %s", exc)
            self.store.rebuild_recipients()
            return problems

        def done(problems: list[str]):
            self._contacts_busy = False
            self.contacts_view.reload()
            self.contacts_view.show_problems(sorted(set(problems)))

        def failed(_msg: str):
            self._contacts_busy = False

        self._run(job, done, on_failed=failed, activity="Updating contacts…")

    def _contacts_box(self, account_id: str | None = None):
        own = [b for b in self.mailboxes.all() if b.contacts is not None]
        return next((b for b in own if b.account_id == account_id), own[0] if own else None)

    def save_contact(self, fields: dict, contact_id: str, folder_id: str, folder_name: str,
                     photo: bytes | None = None):
        row = self.store.contact_row(contact_id) if contact_id else None
        # (a new one: in the account whose contacts are showing)
        box = self._contacts_box(row["account_id"] if row else self.contacts_view.account())
        if box is None:
            return

        def job():
            item = box.graph.save_contact(fields, contact_id or None, folder_id or None)
            self.store.upsert_contact(personal_row(item, box.account_id, folder_id, folder_name))
            if photo:
                box.graph.set_contact_photo(item["id"], photo, folder_id or None)
                self.store.set_photo(item["id"], photo)
            return item["id"]

        def done(new_id: str):
            self.contacts_view.reload()
            self.contacts_view.select_contact(new_id)
            self.statusBar().showMessage("Contact saved", 3000)

        self._run(job, done, activity="Saving contact…", on_failed=lambda msg: QMessageBox.warning(
            self, "Contacts", f"Couldn't save the contact.\n\n{msg}"))

    def delete_contact(self, contact_id: str):
        row = self.store.contact_row(contact_id)
        box = self._contacts_box(row["account_id"] if row else None)
        if row is None or box is None:
            return
        if QMessageBox.question(self, "Delete contact",
                                f"Delete {row['display_name']} from your contacts?") \
                != QMessageBox.StandardButton.Yes:
            return

        def job():
            box.graph.delete_contact(contact_id)
            self.store.delete_contact(contact_id)

        def done(_):
            self.contacts_view.reload()
            self.statusBar().showMessage("Contact deleted", 3000)

        self._run(job, done, activity="Deleting contact…",
                  on_failed=lambda msg: QMessageBox.warning(
                      self, "Contacts", f"Couldn't delete the contact.\n\n{msg}"))

    def fetch_photo(self, contact_id: str, folder_id: str):
        """Download a contact's (or directory person's) photo once; the view redraws."""
        row = self.store.contact_row(contact_id)
        box = self._contacts_box(row["account_id"] if row else None)
        if box is None or contact_id in self._photos_pending:
            return
        self._photos_pending.add(contact_id)

        def done(_):
            self._photos_pending.discard(contact_id)
            self.contacts_view.photo_arrived(contact_id)

        def failed(_msg):
            self._photos_pending.discard(contact_id)

        self._run(lambda: box.contacts.photo(contact_id, folder_id or None), done,
                  on_failed=failed)

    def save_group(self, group_id: str, name: str, notes: str, add: list, remove: list):
        """Create a contact group (no `group_id`) or change one: name, notes, members to add
        (addMembers payloads) and stored members to remove."""
        g = self.store.group_row(group_id) if group_id else None
        box = self._contacts_box(g["account_id"] if g else self.contacts_view.account())
        if box is None:
            return

        def job():
            gid = group_id
            if not gid:
                gid = box.graph.create_group(name, notes)["id"]
            elif (name, notes) != (g["name"], g["notes"] or ""):
                box.graph.update_group(gid, name, notes)
            box.graph.remove_group_members(gid, [removal_payload(m) for m in remove])
            box.graph.add_group_members(gid, add)
            box.contacts.sync_groups()  # read back members as the server now has them
            return gid

        def done(gid: str):
            self.contacts_view.reload()
            self.contacts_view.show_source("groups")
            self.contacts_view.select_key(("group", gid))
            self.statusBar().showMessage(f"Saved group {name}", 3000)

        self._run(job, done, activity="Saving contact group…",
                  on_failed=lambda msg: self._group_failed(f"Couldn't save {name}.\n\n{msg}"))

    def delete_group(self, group_id: str):
        g = self.store.group_row(group_id)
        box = self._contacts_box(g["account_id"] if g else None)
        if g is None or box is None:
            return
        if QMessageBox.question(self, "Delete contact group",
                                f"Delete the group {g['name']}?\n\nThe people in it stay in "
                                "your contacts.") != QMessageBox.StandardButton.Yes:
            return

        def job():
            box.graph.delete_group(group_id)
            self.store.delete_group(group_id)

        def done(_):
            self.contacts_view.reload()
            self.statusBar().showMessage(f"Deleted group {g['name']}", 3000)

        self._run(job, done, activity="Deleting contact group…",
                  on_failed=lambda msg: self._group_failed(
                      f"Couldn't delete {g['name']}.\n\n{msg}"))

    def _group_failed(self, text: str):
        self.contacts_view.reload()
        QMessageBox.warning(self, "Contact groups",
                            text + "\n\n(Contact groups use Microsoft's preview API.)")

    # -- move / copy --------------------------------------------------------
    def _pick_folder(self, mailbox_id: str, title: str, prompt: str, parent=None,
                     **kwargs) -> str | None:
        dlg = FolderPicker(self.store, mailbox_id, title, prompt,
                           preselect=self._last_dest.get(mailbox_id), parent=parent or self,
                           **kwargs)
        if not dlg.exec() or dlg.chosen is None:
            return None
        return dlg.chosen

    def move_messages(self, ids: list[str], dest: str | None = None, copy: bool = False,
                      parent=None, status: str | None = None):
        """Move (or copy) messages to folder `dest`; without `dest`, ask which folder.
        A move shows at once and is sent through the change queue; a copy needs the server,
        which makes the new message."""
        rows = [r for r in (self.store.message_row(i) for i in ids) if r is not None]
        if not rows:
            return
        source = rows[0]["folder_id"]
        box = self.mailboxes.for_folder(source)
        if len({self.store.folder_mailbox(r["folder_id"]) for r in rows}) > 1:
            QMessageBox.information(parent or self, "Messages from several mailboxes",
                                    "Select messages from one mailbox at a time.")
            return
        if box is None:
            return
        ids = [r["id"] for r in rows]
        what = "1 message" if len(ids) == 1 else f"{len(ids)} messages"
        if dest is None:
            verb = "Copy" if copy else "Move"
            dest = self._pick_folder(box.id, f"{verb} to folder", f"{verb} {what} to:",
                                     parent=parent,
                                     disabled=frozenset() if copy else frozenset({source}))
            if dest is None:
                return
        if self.store.folder_mailbox(dest) != box.id:
            QMessageBox.warning(parent or self, "Move to folder",
                                "Messages can only be moved or copied within one mailbox.")
            return
        self._last_dest[box.id] = dest
        name = (self.store.folder_row(dest) or {"name": "folder"})["name"]
        if copy:
            self.statusBar().showMessage(f"Copying {what} to {name}…")

            def job():
                items = [box.graph.copy_message(i, dest) for i in ids]
                self.store.apply_message_changes(dest, items)
                box.sync.sync_folders()

            def done(_):
                self._counts_changed()
                if dest == self._current_folder:
                    self._refresh_messages()
                self.statusBar().showMessage(f"Copied {what} to {name}", 4000)

            self._run(job, done, activity="Copying messages…",
                      on_failed=lambda msg: QMessageBox.warning(
                          parent or self, "Copy to folder", f"Couldn't copy {what}.\n\n{msg}"))
            return
        follow = self.msg_list.neighbor_after(set(ids))  # Outlook moves on to the next one
        origins = {r["id"]: r["folder_id"] for r in rows}
        moved = self.store.move_messages(box.id, ids, dest)
        if not moved:
            return
        if source == self._current_folder or self.filter_bar.scope() != "folder":
            selected = set(self.msg_list.selected_ids())
            self._refresh_messages()
            if selected & set(moved) and follow:
                self.msg_list.select_id(follow)
        self._counts_changed()
        self._send_timer.start()
        text = status or f"Moved {what} to {name}"
        self.statusBar().showMessage(text, 4000)
        undo_ids = {i: origins[i] for i in moved}
        self._offer_undo(text, lambda: self._undo_move(box, undo_ids))

    # -- undo ----------------------------------------------------------------
    def _offer_undo(self, text: str, fn) -> None:
        """Say what was done and offer to take it back for a little while (Ctrl+Z in the
        message list too)."""
        self._undo_fn = fn
        self._undo_label.setText(text)
        self._undo_bar.show()
        self._undo_timer.start()

    def _forget_undo(self) -> None:
        self._undo_fn = None
        self._undo_bar.hide()

    def undo_last(self) -> None:
        fn = self._undo_fn
        self._forget_undo()
        if fn is not None:
            fn()

    def _undo_move(self, box, origins: dict[str, str]) -> None:
        """Put moved (or deleted) messages back in the folders they came from."""
        by_folder: dict[str, list[str]] = {}
        for mid, folder in origins.items():
            by_folder.setdefault(folder, []).append(mid)
        back = []
        for folder, mids in by_folder.items():
            back += self.store.move_messages(box.id, mids, folder)
        self._refresh_messages()
        self._counts_changed()
        self._send_timer.start()
        if back:
            self.msg_list.select_id(back[0])
        self.statusBar().showMessage(
            f"Put {len(back)} message{'s' if len(back) != 1 else ''} back", 4000)

    # -- deleting ------------------------------------------------------------
    def _in_trash(self, folder_id: str) -> bool:
        return any(r["well_known"] == "deleteditems" for r in self.store.folder_path(folder_id))

    def delete_messages(self, ids: list[str], permanent: bool = False, parent=None) -> bool:
        """Delete as Outlook does: to Deleted Items; for good (after asking) with `permanent`
        (Shift+Del), in Deleted Items, or where there's no Deleted Items to use. Sent through
        the change queue; messages waiting in the Outbox are just dropped (after asking).
        Returns whether anything was deleted."""
        waiting = [n for n in map(self.outbox_id, ids) if n is not None]
        if waiting:
            what = "this unsent message" if len(waiting) == 1 else \
                f"these {len(waiting)} unsent messages"
            if QMessageBox.question(parent or self, "Delete",
                                    f"Delete {what} from the Outbox?") != \
                    QMessageBox.StandardButton.Yes:
                return False
            for n in waiting:
                item = self.store.outbox_item(n)
                if item is not None:
                    drop_files(json.loads(item["payload"]))
                    self.store.outbox_remove(n)
            self._outbox_changed()
            self.statusBar().showMessage("Deleted from the Outbox", 4000)
            return True
        rows = [r for r in (self.store.message_row(i) for i in ids) if r is not None]
        if not rows:
            return False
        source = rows[0]["folder_id"]
        box = self.mailboxes.for_folder(source)
        if len({self.store.folder_mailbox(r["folder_id"]) for r in rows}) > 1:
            QMessageBox.information(parent or self, "Messages from several mailboxes",
                                    "Select messages from one mailbox at a time.")
            return False
        if box is None:
            return False
        ids = [r["id"] for r in rows]
        what = "1 message" if len(ids) == 1 else f"{len(ids)} messages"
        trash = self.store.well_known_folder(box.id, "deleteditems")
        if not (permanent or trash is None or self._in_trash(source)):
            self.move_messages(ids, trash, parent=parent, status=f"Deleted {what}")
            return True
        if QMessageBox.question(
                parent or self, "Delete permanently",
                f"Permanently delete {what}?\n\nThey won't go to Deleted Items. Outlook's "
                "\"Recover deleted items\" can still bring them back for a while.") != \
                QMessageBox.StandardButton.Yes:
            return False
        follow = self.msg_list.neighbor_after(set(ids))
        gone = self.store.delete_messages(box.id, ids)
        if source == self._current_folder or self.filter_bar.scope() != "folder":
            selected = set(self.msg_list.selected_ids())
            self._refresh_messages()
            if selected & set(gone) and follow:
                self.msg_list.select_id(follow)
        self._counts_changed()
        self._send_timer.start()
        self.statusBar().showMessage(f"Permanently deleted {what}", 4000)
        return True

    def _empty_current_trash(self):
        folder = self._current_folder
        box = self.mailboxes.for_folder(folder) if folder else None
        boxes = [box] if box is not None else self.mailboxes.all()
        trash = next((t for t in (self.store.well_known_folder(b.id, "deleteditems")
                                  for b in boxes) if t), None)
        if trash is None:
            QMessageBox.information(self, "Empty Deleted Items",
                                    "There's no Deleted Items folder to empty.")
            return
        self.empty_deleted_items(trash)

    def _emptying(self, done: int, total: int):
        self.statusBar().showMessage(f"Emptying Deleted Items: {done} of {total}…")

    def empty_deleted_items(self, folder_id: str):
        """Delete everything in Deleted Items for good: its messages (all of them on the
        server, not only the ones kept here) and its folders, after asking."""
        row = self.store.folder_row(folder_id)
        box = self.mailboxes.for_folder(folder_id)
        if row is None or box is None or row["well_known"] != "deleteditems":
            return
        subtree = self.store.folder_subtree(folder_id)
        children = [r["id"] for r in subtree if r["parent_id"] == folder_id]
        items = row["total"] or 0
        parts = [f"{items} message{'s' if items != 1 else ''}"]
        if children:
            n = len(subtree) - 1
            parts.append(f"{n} folder{'s' if n != 1 else ''}")
        where = f" of {box.display_name}" if len(self.mailboxes.all()) > 1 else ""
        if QMessageBox.question(
                self, "Empty Deleted Items",
                f"Permanently delete everything in Deleted Items{where} "
                f"({' and '.join(parts)})?\n\nOutlook's \"Recover deleted items\" can still "
                "bring messages back for a while.") != QMessageBox.StandardButton.Yes:
            return
        token = self.status.begin("Emptying Deleted Items…")
        progress = Progress()
        progress.changed.connect(self._emptying)

        def job():
            try:
                box.sync.send_changes()  # (messages on their way there go too)
            except Exception:
                log.exception("sending changes before emptying")
            ids = box.graph.folder_message_ids(folder_id)
            refused = box.graph.delete_messages(ids, progress.changed.emit)
            for child in children:
                box.graph.delete_folder(child)
            box.sync.sync_folders()
            self.store.clear_folders([r["id"] for r in subtree])
            try:  # what's left (refused ones), and the counts
                box.sync.sync_folder(folder_id)
            except Exception:
                log.exception("syncing Deleted Items after emptying it")
            return len(ids) - len(refused), refused

        def done(result):
            self.status.end(token)
            deleted, refused = result
            self._populate_folders()
            if self._current_folder not in {r["id"] for r in self.store.folder_rows(box.id)}:
                self._current_folder = None
                self.folder_tree.select_folder(folder_id)
            elif self._current_folder in {r["id"] for r in subtree}:
                self._refresh_messages()
            self.statusBar().showMessage(
                f"Emptied Deleted Items ({deleted} message{'s' if deleted != 1 else ''})"
                + (f"; {len(refused)} couldn't be deleted" if refused else ""), 6000)

        def failed(msg):
            self.status.end(token)
            self._refresh_messages()
            QMessageBox.warning(self, "Empty Deleted Items",
                                f"Deleted Items wasn't emptied completely.\n\n{msg}")

        self._run(job, done, on_failed=failed)

    def pick_move_folder(self, folder_id: str):
        row = self.store.folder_row(folder_id)
        box = self.mailboxes.for_folder(folder_id)
        if row is None or box is None:
            return
        ids = {r["id"] for r in self.store.folder_rows(box.id)}
        parent = row["parent_id"] if row["parent_id"] in ids else TOP
        no_room = {r["id"] for r in self.store.folder_rows(box.id)
                   if r["well_known"] in NO_SUBFOLDERS}
        dest = self._pick_folder(box.id, "Move folder", f"Move \"{row['name']}\" to:",
                                 subtree=folder_id, allow_top=parent != TOP,
                                 disabled=frozenset({parent} | no_room))
        if dest is not None:
            self.move_folder(folder_id, dest)

    def move_folder(self, folder_id: str, dest: str):
        """Move a folder (and everything in it) under folder `dest`, or to the top of its
        mailbox when `dest` is ""."""
        row = self.store.folder_row(folder_id)
        box = self.mailboxes.for_folder(folder_id)
        if row is None or box is None or row["well_known"]:
            return
        if dest and dest in {r["id"] for r in self.store.folder_subtree(folder_id)}:
            return
        problem = self._name_problem(box.id, dest, row["name"], exclude=folder_id)
        if problem:
            self._folder_failed("Move folder", problem)
            return
        target = (self.store.folder_row(dest)["name"] if dest
                  else box.display_name)
        self.statusBar().showMessage(f"Moving {row['name']}…")

        def job():
            moved = box.graph.move_folder(folder_id, dest or "msgfolderroot") or {}
            box.sync.sync_folders()
            return moved.get("id") or folder_id

        def done(new_id: str):
            was_current = self._current_folder == folder_id
            self._populate_folders()
            if was_current and new_id != folder_id:  # Exchange gave it a new id
                self.folder_tree.select_folder(new_id)
            self.statusBar().showMessage(f"Moved {row['name']} to {target}", 4000)

        self._run(job, done, activity="Moving folder…",
                  on_failed=lambda msg: self._folder_failed(
                      "Move folder", f"Couldn't move \"{row['name']}\".\n\n{msg}"))

    # -- read / flag ------------------------------------------------------
    def _mark_viewed_read(self):
        if self._current_message and not self.msg_view.isHidden() \
                and self.msg_view.message_id == self._current_message:
            self.mark_read([self._current_message], True)

    def mark_read(self, ids: list[str], read: bool):
        for box, group in self._by_mailbox(ids):
            self._local_change(self.store.set_read(box.id, group, read))

    def set_flag(self, ids: list[str], status: str):
        for box, group in self._by_mailbox(ids):
            self._local_change(self.store.set_flag(box.id, group, status))

    def _toggle_read(self, ids: list[str]):
        rows = [self.store.message_row(i) for i in ids]
        self.mark_read(ids, any(r and not r["is_read"] for r in rows))

    def _toggle_flag(self, ids: list[str]):
        rows = [self.store.message_row(i) for i in ids]
        flag_them = any(r and r["flag"] != "flagged" for r in rows)
        self.set_flag(ids, "flagged" if flag_them else "notFlagged")

    # -- categories -------------------------------------------------------
    def _fill_category_menu(self):
        """The Categorize menu: each category, ticked when every selected message is in it."""
        menu = self.category_menu
        menu.clear()
        ids = self.msg_list.selected_ids()
        rows = [self.store.message_row(i) for i in ids]
        have = [category_names(r["categories"]) for r in rows if r is not None]
        colors = self.store.category_colors()
        for name, color in colors.items():
            act = menu.addAction(color_icon(color), name)
            act.setCheckable(True)
            act.setChecked(bool(have) and all(name in h for h in have))
            act.setEnabled(bool(have))
            act.triggered.connect(lambda _=False, n=name: self.categorize(self.msg_list
                                                                          .selected_ids(), n))
        if colors:
            menu.addSeparator()
        clear = menu.addAction("&Clear categories", lambda: self.categorize(
            self.msg_list.selected_ids(), None))
        clear.setEnabled(any(have))
        menu.addAction("&Manage categories…", self.manage_categories)

    def categorize(self, ids: list[str], name: str | None):
        """Put messages in a category (out of it, when they all are already); `name` None
        takes them out of every category."""
        rows = [r for r in map(self.store.message_row, ids) if r is not None]
        if not rows:
            return
        have = [category_names(r["categories"]) for r in rows]
        add = name is not None and should_add(have, name)
        changed = []
        for box, group in self._by_mailbox([r["id"] for r in rows]):
            if name is None:
                for r in rows:
                    if r["id"] in group:
                        changed += self.store.set_message_categories(
                            box.id, [r["id"]], remove=category_names(r["categories"]))
            elif add:
                changed += self.store.set_message_categories(box.id, group, add=[name])
            else:
                changed += self.store.set_message_categories(box.id, group, remove=[name])
        self._local_change(changed)

    def set_task_category(self, ids: list[str], name: str, on: bool):
        for task_id in ids:
            r = self.store.task(task_id)
            if r is None:
                continue
            cats = json.loads(r["categories"] or "[]")
            new = ([*cats, name] if name not in cats else cats) if on else \
                [c for c in cats if c != name]
            if new != cats:
                self._task_changes([task_id], {"categories": new}, {"categories": json.dumps(new)})

    def manage_categories(self):
        """Add, recolour, rename and delete categories (they are Outlook's, on the server)."""
        if not self._calendar_boxes():
            self.statusBar().showMessage("Sign in first", 4000)
            return
        host = _CategoryHost(self)
        dlg = CategoriesDialog(host, self)
        host.dialog = dlg
        dlg.exec()
        host.dialog = None

    def _category_job(self, work, done):
        """`work(box)` on every account (worker thread), then categories, mail, calendar and
        tasks are shown as they are; `done(error or None)`."""
        boxes = self._calendar_boxes()

        def job():
            errors = []
            for box in boxes:
                try:
                    work(box)
                except Exception as exc:
                    log.warning("categories for %s: %s", box.display_name, exc)
                    errors.append(f"{box.display_name}: {exc}")
                try:
                    box.calendar.sync_calendars()  # (the categories, as they are now)
                    box.sync.send_changes()
                except Exception as exc:
                    log.info("categories not refreshed for %s: %s", box.display_name, exc)
            return "; ".join(errors) or None

        def finished(error):
            self._refresh_messages()
            self.refresh_calendar()
            self.refresh_tasks()
            self.status.refresh()
            done(error)

        self._run(job, finished, activity="Changing categories…",
                  on_failed=lambda msg: finished(msg))

    def rename_category(self, box, old: str, new: str, preset: str) -> None:
        """Worker thread: make `new`, move what WaddleMail has of `old` into it, drop `old`.
        Anything further back stays with the old name (Outlook can't rename)."""
        try:
            box.graph.create_category(new, preset)
        except Exception as exc:
            if getattr(exc, "status", None) != 409:  # (409: it is there already)
                raise
        mine = [b for b in self.mailboxes.all() if b.account_id == box.account_id]
        for b in mine:
            ids = self.store.messages_in_category(b.id, old)
            self.store.set_message_categories(b.id, ids, add=[new], remove=[old])
        box.sync.send_changes()
        for r in self.store.events_in_category(box.account_id, old):
            cats = [new if c == old else c for c in json.loads(r["categories"] or "[]")]
            try:
                box.graph.save_event({"categories": cats}, r["id"])
            except Exception as exc:  # (an event you can't change keeps the old name)
                log.info("event %s not moved to %s: %s", r["id"], new, exc)
        for r in self.store.tasks_in_category(box.account_id, old):
            cats = [new if c == old else c for c in json.loads(r["categories"] or "[]")]
            try:
                box.tasks.update(r["list_id"], r["id"], {"categories": cats})
            except Exception as exc:
                log.info("task %s not moved to %s: %s", r["id"], new, exc)
        box.graph.delete_category(old)

    def _local_change(self, changed: list[str]):
        """Show a local read/flag change at once; it goes to the server shortly after."""
        if not changed:
            return
        self.msg_list.model_.update_rows([self.store.message_row(i) for i in changed])
        self._counts_changed()
        self._send_timer.start()

    def _send_changes(self):
        if self._syncing:  # try again once the running job is done
            self._send_timer.start()
            return
        self._syncing = True
        boxes = self.mailboxes.all()

        def job():
            for box in boxes:
                try:
                    box.sync.send_changes()
                except Exception as exc:  # offline: stays queued for the next sync
                    log.warning("sending changes for %s failed: %s", box.display_name, exc)

        self._run(job, self._changes_sent, on_failed=self._sync_failed,
                  activity="Sending changes…")

    def _changes_sent(self, _):
        self._syncing = False
        self.status.refresh()  # fewer changes waiting
        # A change the server refused was undone in the store; show that.
        self._refresh_messages()
        self._counts_changed()

    # -- tray, notifications, badge ---------------------------------------
    def _counts_changed(self):
        self.folder_tree.refresh_counts()
        self.favorites.refresh_counts()
        self._update_unread_indicators()
        self.status.refresh()  # read/flag/move changes waiting to be sent

    def _own_inboxes(self) -> list[tuple[str, str]]:
        """(mailbox display name, inbox folder id) for each signed-in account."""
        out = []
        for box in self.mailboxes.all():
            inbox = None if box.shared else self.store.well_known_folder(box.id, "inbox")
            if inbox:
                out.append((box.display_name, inbox))
        return out

    def _update_unread_indicators(self):
        """Unread mail in the accounts' Inboxes: the tray's dot and the task manager badge."""
        total = sum((self.store.folder_row(fid) or {"unread": 0})["unread"] or 0
                    for _, fid in self._own_inboxes())
        self.tray.set_unread(total)
        self.notifier.set_badge(total)

    def _notify_new(self, ids: list[str]):
        """A notification per account for new, unread Inbox mail from the last day (older
        "new" mail is a catch-up after a long time offline, not news)."""
        if not ids or not self.settings.get("notify/new_mail"):
            return
        cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        for mailbox, inbox in self._own_inboxes():
            if inbox == self._current_folder and self.isActiveWindow():
                continue  # it's in front of you already
            rows = [r for r in (self.store.message_row(i) for i in ids)
                    if r and r["folder_id"] == inbox and not r["is_read"]
                    and (r["received"] or "") >= cutoff]
            if not rows:
                continue
            rows.sort(key=lambda r: r["received"] or "", reverse=True)
            if len(rows) == 1:
                r = rows[0]
                summary = r["sender_name"] or r["sender_addr"] or "New message"
                body = (r["subject"] or "(no subject)") + (
                    "\n" + r["preview"][:140] if r["preview"] else "")
                key = f"{inbox}|{r['id']}"
            else:
                summary = f"{len(rows)} new messages"
                lines = [f"{r['sender_name'] or r['sender_addr']}: {r['subject'] or '(no subject)'}"
                         for r in rows[:4]]
                if len(rows) > 4:
                    lines.append(f"…and {len(rows) - 4} more")
                body = "\n".join(lines)
                key = f"{inbox}|"
            self.notifier.notify(summary, body, key, origin=mailbox)

    def _open_from_notification(self, key: str):
        if key == "tasks|":  # the day's task summary
            self.tray.show_window()
            self.show_page("tasks")
            return
        if key.startswith("event|"):  # a reminder: show the reminders
            self.reminder_window.show()
            self.reminder_window.raise_()
            self.reminder_window.activateWindow()
            return
        self.tray.show_window()
        folder, _, message = key.partition("|")
        if folder:
            self.folder_tree.select_folder(folder)
        if message:
            self.msg_list.select_id(message)

    def close_to_tray(self) -> bool:
        return (self.settings.get("tray/close_to_tray") and self.tray.isVisible())

    def quit_app(self):
        self._quitting = True
        self.close()
        QApplication.quit()

    def _toggle_launcher(self):
        try:
            if desktop.is_installed():
                desktop.uninstall()
                self.statusBar().showMessage("Removed from the application menu", 4000)
            else:
                desktop.install()
                self.statusBar().showMessage("Added to the application menu", 4000)
        except OSError as exc:
            QMessageBox.warning(self, "Application menu", f"That didn't work: {exc}")
        self.act_launcher.setText(self._launcher_label())

    @staticmethod
    def _launcher_label() -> str:
        return ("Remove from &application menu" if desktop.is_installed()
                else "Add to &application menu")

    def _update_message_actions(self, *_):
        any_selected = bool(self.msg_list.selected_ids())
        for act in self._message_actions:
            act.setEnabled(any_selected)
        one = self.msg_list.shown_id() is not None  # reply to one message (or conversation)
        for act in (self.act_reply, self.act_reply_all, self.act_forward):
            act.setEnabled(one)

    # -- reading pane / layout -----------------------------------------
    def set_reading_pane(self, mode: str):
        if mode not in dict(READING_PANE_MODES):
            mode = "bottom"
        prev = getattr(self, "_pane_mode", None)
        if prev in ("right", "bottom"):
            self._split_states[prev] = self.content.saveState()
        self._pane_mode = mode
        self._pane_actions[mode].setChecked(True)
        # Beside the reading pane the list is narrow: two-line rows instead of columns.
        self.msg_list.set_compact(mode == "right")
        self.filter_bar.set_compact(mode == "right")
        self._update_sort_button()
        if mode == "off":
            self.msg_view.hide()
            self._read_timer.stop()
            return
        self.content.setOrientation(Qt.Orientation.Horizontal if mode == "right"
                                    else Qt.Orientation.Vertical)
        state = self._split_states.get(mode)
        if not (state and not state.isEmpty() and self.content.restoreState(state)):
            total = sum(self.content.sizes()) or 1000
            share = 0.45 if mode == "right" else 0.4  # the list's share
            self.content.setSizes([int(total * share), int(total * (1 - share))])
        self.msg_view.show()
        if self._current_message and self.msg_view.message_id != self._current_message:
            self._show_in_pane(self._current_message)

    def _restore_layout(self):
        s = self.settings
        geometry = s.get("window/geometry")
        if not geometry.isEmpty():
            self.restoreGeometry(geometry)
        split = s.get("window/folder_split")
        if not split.isEmpty():
            self.outer.restoreState(split)
        split = s.get("window/favorites_split")
        if not split.isEmpty():
            self.left.restoreState(split)
        self._split_states = {"right": s.get("window/split_right"),
                              "bottom": s.get("window/split_bottom")}
        self.msg_list.restore_header(s.get("list/header"))
        density = s.get("list/density")
        self.msg_list.set_density(density)
        self._density_actions[self.msg_list.density].setChecked(True)
        self._apply_list_options()
        self.act_filter_bar.setChecked(s.get("view/filter_bar"))
        self.filter_bar.setVisible(s.get("view/filter_bar"))
        self.set_reading_pane(s.get("view/reading_pane"))

    def closeEvent(self, event):
        if not self._quitting and self.close_to_tray():
            event.ignore()
            self.hide()  # keeps syncing and notifying; the tray brings it back
            return
        self.notifier.close()
        s = self.settings
        if self._pane_mode in ("right", "bottom"):
            self._split_states[self._pane_mode] = self.content.saveState()
        s.set("window/geometry", self.saveGeometry())
        s.set("window/folder_split", self.outer.saveState())
        s.set("window/favorites_split", self.left.saveState())
        s.set("window/split_right", self._split_states["right"])
        s.set("window/split_bottom", self._split_states["bottom"])
        s.set("list/header", self.msg_list.header_state())
        s.set("view/reading_pane", self._pane_mode)
        s.set("view/filter_bar", self.act_filter_bar.isChecked())
        s.set("list/density", self.msg_list.density)
        s.set("list/threads", self.act_threads.isChecked())
        s.set("list/date_groups", self.act_date_groups.isChecked())
        for win in list(self._windows):
            win.close()
        super().closeEvent(event)

    def _apply_list_options(self, *_):
        self.msg_list.set_options(self.act_threads.isChecked(), self.act_date_groups.isChecked())

    def _show_sort_menu(self):
        button = self.filter_bar.sort_button
        self.msg_list.sort_menu().exec(button.mapToGlobal(button.rect().bottomLeft()))

    def _update_sort_button(self, *_):
        self.filter_bar.sort_button.setText(self.msg_list.sort_label())

    def _set_filter_bar(self, on: bool):
        self.filter_bar.setVisible(on)
        if not on:
            self.filter_bar.clear(emit=False)
        self._refresh_messages()

    def _focus_filter(self):
        self.act_filter_bar.setChecked(True)
        self.filter_bar.focus_search()

    # -- menus ----------------------------------------------------------
    def _action(self, text: str, slot, shortcut=None) -> QAction:
        act = QAction(text, self)
        if shortcut is not None:
            act.setShortcut(QKeySequence(shortcut))
        act.triggered.connect(lambda checked=False: slot())
        return act

    def _themed(self, text: str, icon_name: str, slot, shortcut=None, enabled: bool = True,
                tip: str | None = None) -> QAction:
        """An action with a bundled Lucide icon (text only if the icon is missing)."""
        act = self._action(text, slot, shortcut)
        act.setIcon(iconset.load(icon_name))
        act.setToolTip(tip or text.replace("&", ""))
        act.setEnabled(enabled)
        return act

    def _list_action(self, text: str, slot, shortcut=None, icon: str = "") -> QAction:
        """A message action: in the Message menu and the list's context menu. Its shortcut
        works while the list has focus, so single keys (M, S) don't fire while typing."""
        act = self._themed(text, icon, slot, shortcut)
        act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.msg_list.addAction(act)
        return act

    def _build_actions(self):
        self.new_menu = QMenu("&New", self)
        self.new_menu.addAction(self._themed(
            "&Mail message", "mail-plus", self.new_mail, QKeySequence.StandardKey.New))
        self.new_menu.addAction(self._themed(
            "&Event", "calendar-plus", self.new_event, "Ctrl+Shift+E"))
        self.new_menu.addAction(self._themed(
            "&Contact…", "user-plus", self.new_contact, "Ctrl+Shift+C"))
        self.new_menu.addAction(self._themed(
            "&Task…", "square-check-big", lambda: self.new_task(), "Ctrl+Shift+T"))
        self.new_menu.addSeparator()
        self.new_menu.addAction(self._themed("&Folder…", "folder-plus", self.new_folder))

        self.act_add_account = self._action("Add &account…", self.add_account)
        self.act_add_shared = self._action("Add &shared mailbox…", self.add_shared_mailbox)

        self.act_send_receive = self._themed(
            "Send/&Receive", "refresh-cw", self.send_receive, "F5",
            tip="Send and receive mail (F5)")

        self.act_cut = self._themed("Cu&t", "scissors", self._edit_cut, QKeySequence.StandardKey.Cut)
        self.act_copy = self._themed("&Copy", "copy", self._edit_copy, QKeySequence.StandardKey.Copy)
        self.act_paste = self._themed("&Paste", "clipboard-paste", self._edit_paste, QKeySequence.StandardKey.Paste)
        self.act_select_all = self._themed(
            "Select &all", "", self._edit_select_all, QKeySequence.StandardKey.SelectAll)

        # Reply, reply all, forward: on the shown message.
        self.act_reply = self._themed("Reply", "reply", lambda: self.respond("reply"),
                                      "Ctrl+R", enabled=False, tip="Reply (Ctrl+R)")
        self.act_reply_all = self._themed("Reply all", "reply-all",
                                          lambda: self.respond("replyAll"), "Ctrl+Shift+R",
                                          enabled=False, tip="Reply all (Ctrl+Shift+R)")
        self.act_forward = self._themed("Forward", "forward", lambda: self.respond("forward"),
                                        "Ctrl+F", enabled=False, tip="Forward (Ctrl+F)")

        # Message actions; they work on the selection. "\tEnter" only labels the key: the
        # list handles Enter itself.
        sel = self.msg_list.selected_ids
        self.act_open = self._list_action(
            "&Open in new window\tEnter",
            lambda: self.msg_list.current_id() and self.open_message(self.msg_list.current_id()))
        self.msg_list.addAction(self._separator())
        self.act_mark_read = self._list_action(
            "Mark as &read", lambda: self.mark_read(sel(), True), icon="mail")
        self.act_mark_unread = self._list_action(
            "Mark as &unread", lambda: self.mark_read(sel(), False), "Ctrl+U")
        self.act_toggle_read = self._list_action(
            "&Toggle read/unread", lambda: self._toggle_read(sel()), "M")
        self.msg_list.addAction(self._separator())
        self.act_toggle_flag = self._list_action(
            "Toggle &flag", lambda: self._toggle_flag(sel()), "S", icon="flag")
        self.act_flag_complete = self._list_action(
            "Mark flag &complete", lambda: self.set_flag(sel(), "complete"), icon="check")
        self.category_menu = QMenu("Cate&gorize", self)
        self.category_menu.aboutToShow.connect(self._fill_category_menu)
        self.act_categorize = QAction(iconset.load("tag"), "Cate&gorize", self)
        self.act_categorize.setMenu(self.category_menu)
        self.msg_list.addAction(self.act_categorize)
        self.msg_list.addAction(self._separator())
        self.act_move = self._list_action(
            "Mo&ve to folder…", lambda: self.move_messages(sel()), "Ctrl+Shift+V",
            icon="folder-input")
        self.act_copy_to = self._list_action(
            "Cop&y to folder…", lambda: self.move_messages(sel(), copy=True), icon="copy")
        self.act_task = self._list_action(
            "Create &task from message…", lambda: self.task_from_message(),
            icon="square-check-big")
        self.act_task.setToolTip("A task to follow this message up, linked to it")
        undo_key = QShortcut(QKeySequence("Ctrl+Z"), self.msg_list)  # (the list only)
        undo_key.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        undo_key.activated.connect(self.undo_last)
        self.act_remind = self._list_action(
            "&Remind me…", lambda: self.remind_me(), "Ctrl+Alt+R", icon="bell")
        self.act_remind.setToolTip("Bring this message back up at a time you choose")
        self.act_unremind = self._list_action(
            "Clear re&minder", lambda: self.clear_reminder(), icon="x")
        self.msg_list.addAction(self._separator())
        self.act_delete = self._list_action(
            "&Delete", lambda: self.delete_messages(sel()), QKeySequence.StandardKey.Delete,
            icon="trash-2")
        self.act_delete.setToolTip("Delete: to Deleted Items (Del)")
        self.act_delete_forever = self._list_action(
            "Delete &permanently…", lambda: self.delete_messages(sel(), permanent=True),
            "Shift+Del")
        self._message_actions = [self.act_open, self.act_mark_read, self.act_mark_unread,
                                 self.act_toggle_read, self.act_toggle_flag,
                                 self.act_flag_complete, self.act_move, self.act_copy_to,
                                 self.act_task, self.act_remind, self.act_unremind,
                                 self.act_delete, self.act_delete_forever]

        self.act_threads = QAction("Group by &conversation", self)
        self.act_threads.setCheckable(True)
        self.act_threads.setChecked(self.settings.get("list/threads"))
        self.act_date_groups = QAction("Show &date headings", self)
        self.act_date_groups.setCheckable(True)
        self.act_date_groups.setChecked(self.settings.get("list/date_groups"))
        self.act_date_groups.setToolTip("Today, Yesterday, Last week, ... (when sorted by date)")
        for act in (self.act_threads, self.act_date_groups):
            act.toggled.connect(self._apply_list_options)
        self.act_filter_bar = QAction("&Quick filter bar", self)
        self.act_filter_bar.setCheckable(True)
        self.act_filter_bar.toggled.connect(self._set_filter_bar)
        self.act_focus_filter = self._action("&Filter messages…", self._focus_filter,
                                             "Ctrl+Shift+K")
        self._density_actions: dict[str, QAction] = {}
        density_group = QActionGroup(self)
        for key, label in DENSITIES:
            act = QAction(label, self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, k=key: self.msg_list.set_density(k))
            density_group.addAction(act)
            self._density_actions[key] = act
        self._pane_actions: dict[str, QAction] = {}
        group = QActionGroup(self)
        for mode, label in READING_PANE_MODES:
            act = QAction(label, self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, m=mode: self.set_reading_pane(m))
            group.addAction(act)
            self._pane_actions[mode] = act

    def _separator(self) -> QAction:
        act = QAction(self)
        act.setSeparator(True)
        return act

    def _build_nav(self):
        """The rail on the far left: Mail / Calendar / Contacts / Tasks (Ctrl+1 to 4)."""
        rail = QToolBar("Navigation", self)
        rail.setObjectName("nav-rail")
        rail.setMovable(False)
        rail.setOrientation(Qt.Orientation.Vertical)
        rail.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        rail.setIconSize(rail.iconSize() * 1.2)
        group = QActionGroup(self)
        self._nav: dict[str, QAction] = {}
        for page, label, icon, key in (("mail", "Mail", "mail", "Ctrl+1"),
                                       ("calendar", "Calendar", "calendar", "Ctrl+2"),
                                       ("contacts", "Contacts", "contact", "Ctrl+3"),
                                       ("tasks", "Tasks", "square-check-big", "Ctrl+4")):
            act = self._themed(label, icon, lambda p=page: self.show_page(p), key,
                               tip=f"{label} ({key})")
            act.setCheckable(True)
            group.addAction(act)
            rail.addAction(act)
            self._nav[page] = act
        self._nav["mail"].setChecked(True)
        self.addToolBar(Qt.ToolBarArea.LeftToolBarArea, rail)

    def _build_toolbar(self):
        bar = QToolBar("Main", self)
        bar.setObjectName("main-toolbar")
        bar.setMovable(False)
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.addToolBar(bar)
        self.toolbar = bar

        # The button makes what belongs to the page you're on (New Mail / New Event /
        # New Contact); its arrow still offers everything.
        self.new_btn = new_btn = QToolButton()
        new_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        new_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        new_btn.setMenu(self.new_menu)
        new_btn.clicked.connect(lambda checked=False: self._new_for_page())
        bar.addWidget(new_btn)
        self._update_new_button("mail")
        bar.addAction(self.act_send_receive)
        bar.addSeparator()
        for act in (self.act_cut, self.act_copy, self.act_paste):
            bar.addAction(act)
        bar.addSeparator()
        for act in (self.act_reply, self.act_reply_all, self.act_forward, self.act_delete):
            bar.addAction(act)

    # -- cut / copy / paste: act on whatever has focus -------------------
    @staticmethod
    def _focused_text_widget():
        w = QApplication.focusWidget()
        return w if isinstance(w, (QLineEdit, QPlainTextEdit, QTextEdit)) else None

    def _reader_has_focus(self) -> bool:
        w = QApplication.focusWidget()
        reader = self.msg_view.reader
        return w is not None and (w is reader or reader.isAncestorOf(w))

    def _edit_cut(self):
        t = self._focused_text_widget()
        if t is not None and not t.isReadOnly():
            t.cut()

    def _edit_copy(self):
        t = self._focused_text_widget()
        if t is not None:
            t.copy()
        elif self._reader_has_focus():
            self.msg_view.reader.page().triggerAction(QWebEnginePage.WebAction.Copy)

    def _edit_paste(self):
        t = self._focused_text_widget()
        if t is not None and not t.isReadOnly():
            t.paste()

    def _edit_select_all(self):
        t = self._focused_text_widget()
        if t is not None:
            t.selectAll()
        elif self._reader_has_focus():
            self.msg_view.reader.page().triggerAction(QWebEnginePage.WebAction.SelectAll)
        elif QApplication.focusWidget() is self.msg_list:
            self.msg_list.selectAll()

    def _update_edit_actions(self, *_):
        t = self._focused_text_widget()
        editable = t is not None and not t.isReadOnly()
        readable = t is not None or self._reader_has_focus()
        self.act_cut.setEnabled(editable)
        self.act_paste.setEnabled(editable)
        self.act_copy.setEnabled(readable)
        self.act_select_all.setEnabled(readable or QApplication.focusWidget() is self.msg_list)

    def _build_menus(self):
        mb = self.menuBar()

        file_menu = mb.addMenu("&File")
        file_menu.addMenu(self.new_menu)          # same menu the toolbar's New button drops down
        file_menu.addAction(self._action("&Open message file…", self.choose_mail_files,
                                         QKeySequence.StandardKey.Open))
        file_menu.addSeparator()
        file_menu.addAction(self.act_send_receive)
        file_menu.addSeparator()
        file_menu.addAction(self._action("&Empty Deleted Items…", self._empty_current_trash))
        file_menu.addSeparator()
        file_menu.addAction(self.act_add_account)
        file_menu.addAction(self.act_add_shared)
        file_menu.addSeparator()
        file_menu.addAction(self._action("&Quit", self.quit_app, QKeySequence.StandardKey.Quit))

        edit_menu = mb.addMenu("&Edit")
        for act in (self.act_cut, self.act_copy, self.act_paste):
            edit_menu.addAction(act)
        edit_menu.addSeparator()
        edit_menu.addAction(self.act_select_all)
        edit_menu.addAction(self.act_focus_filter)
        edit_menu.addSeparator()
        edit_menu.addAction(self._themed("Cate&gories…", "tag", self.manage_categories))
        edit_menu.addAction(self._action("&Preferences…", self.show_preferences, "Ctrl+,"))

        view_menu = mb.addMenu("&View")
        view_menu.addAction(self._nav["mail"])
        view_menu.addAction(self._nav["calendar"])
        view_menu.addAction(self._nav["contacts"])
        view_menu.addSeparator()
        pane_menu = view_menu.addMenu("&Reading pane")
        for mode, _label in READING_PANE_MODES:
            pane_menu.addAction(self._pane_actions[mode])
        density_menu = view_menu.addMenu("List &density")
        for key, _label in DENSITIES:
            density_menu.addAction(self._density_actions[key])
        view_menu.addAction(self.act_threads)
        view_menu.addAction(self.act_date_groups)
        view_menu.addAction(self.act_filter_bar)
        folders = QAction("Show &folder pane", self)
        folders.setCheckable(True)
        folders.setChecked(True)
        folders.toggled.connect(self.left.setVisible)
        view_menu.addAction(folders)
        view_menu.addSeparator()
        view_menu.addAction(self.images_action)

        msg_menu = mb.addMenu("&Message")
        msg_menu.addAction(self.act_open)
        msg_menu.addSeparator()
        for act in (self.act_mark_read, self.act_mark_unread, self.act_toggle_read):
            msg_menu.addAction(act)
        msg_menu.addSeparator()
        msg_menu.addAction(self.act_toggle_flag)
        msg_menu.addAction(self.act_flag_complete)
        msg_menu.addAction(self.act_categorize)
        msg_menu.addSeparator()
        msg_menu.addAction(self.act_move)
        msg_menu.addAction(self.act_copy_to)
        msg_menu.addSeparator()
        msg_menu.addAction(self.act_task)
        msg_menu.addAction(self.act_remind)
        msg_menu.addAction(self.act_unremind)
        msg_menu.addSeparator()
        msg_menu.addAction(self.act_delete)
        msg_menu.addAction(self.act_delete_forever)

        help_menu = mb.addMenu("&Help")
        self.act_launcher = self._action(self._launcher_label(), self._toggle_launcher)
        self.act_launcher.setToolTip("Puts WaddleMail and its icon in your desktop's "
                                     "application menu (for this user only)")
        if sys.platform.startswith("linux"):
            help_menu.addAction(self.act_launcher)
            help_menu.addSeparator()
        help_menu.addAction(self._action("&About WaddleMail", self.show_about))

    def show_about(self):
        QMessageBox.about(
            self, "About WaddleMail",
            f"WaddleMail {__version__}\n\nA Linux mail client for Microsoft 365.")

    # -- composing and sending -------------------------------------------------------
    def _compose_accounts(self) -> list[tuple[str, str]]:
        return [(b.account_id, b.display_name) for b in self.mailboxes.all() if not b.shared]

    def _compose(self, **kwargs) -> ComposeWindow:
        s = self.settings
        win = ComposeWindow(self._compose_accounts(), suggestions(self.store),
                            {"html": s.get("compose/html"), "font": s.get("compose/font"),
                             "size": s.get("compose/size"), "color": s.get("compose/color"),
                             "spell": s.get("compose/spell"),
                             "attach_check": s.get("compose/attach_check"),
                             "spell_lang": s.get("compose/spell_lang")},
                            self.store.signature, parent=self, **kwargs)
        win.sendRequested.connect(self.send_message)
        win.draftRequested.connect(self.save_draft)
        win.messagesDropped.connect(self.attach_messages)
        self._windows.add(win)
        win.destroyed.connect(lambda *_: self._windows.discard(win))
        win.show()
        return win

    def new_mail(self, to: list[str] | None = None):
        if not self._compose_accounts():
            self.statusBar().showMessage("Sign in first", 4000)
            return
        box = self.mailboxes.for_folder(self._current_folder) if self._current_folder else None
        self._compose(to=to, account_id=box.account_id if box else None)

    def respond(self, kind: str, message_id: str | None = None):
        """Reply (kind "reply"), reply all ("replyAll") or forward ("forward") the message
        shown (or `message_id`), with its text quoted below."""
        mid = message_id or self.msg_list.current_id() or self._current_message
        row = self.store.message_row(mid) if mid else None
        box = self.mailboxes.for_folder(row["folder_id"]) if row else None
        if row is None or box is None:
            return
        def job():
            body = box.bodies.get(mid)
            originals: list | None = []
            if kind == "forward" and row["has_attachments"]:
                try:  # shown in the forward, so some can be taken out
                    originals = [Attachment.from_server(a, original=True) for a in
                                 box.graph.attachments(box.graph.message_path(mid))
                                 if not a.get("isInline")]
                except Exception as exc:  # can't list them: they all go along, unshown
                    log.warning("original attachments not listed: %s", exc)
                    originals = None
            return body, originals

        def done(result):
            body, originals = result
            self._compose(kind=kind, original=row,
                          original_body=(body.content_type, body.content),
                          account_id=box.account_id, original_attachments=originals)

        self._run(job, done,
                  activity=None if self.store.has_body(mid) else "Downloading message…")

    def _sending_box(self, win: ComposeWindow):
        """A reply goes out from the mailbox its message is in; new mail from From; one
        taken back out of the Outbox from where it was going to go."""
        if win.mailbox_id is not None:
            return next((b for b in self.mailboxes.all() if b.id == win.mailbox_id), None)
        if win.original is not None and not win.detached:
            return self.mailboxes.for_folder(win.original["folder_id"])
        return next((b for b in self.mailboxes.all()
                     if not b.shared and b.account_id == win.account_id()), None)

    def _payload(self, box, win: ComposeWindow) -> dict:
        """What the window has, to send or save (on the GUI thread)."""
        return make_payload(box.id, win.outgoing(), win.kind,
                            win.original["id"] if win.original is not None and not win.detached
                            else None,
                            win.draft_id, win.attachments.items(), win.originals_known,
                            win.has_had_attachments, win.had_pictures, win.deliver_at)

    @staticmethod
    def _saved(win: ComposeWindow, p: dict):
        """Remember what writing the draft did, so the next save only sends changes."""
        win.had_pictures = p["had_pictures"]
        for att, done in zip(win.attachments.items(), p["attachments"]):
            att.remote_id = done["remote_id"]

    def _outbox_folder(self) -> str:
        return str(Path(self.store.path).parent / "outbox" / uuid.uuid4().hex)

    SEND_PATIENCE_MS = 2500  # a send still going after this waits in the Outbox, window gone

    def send_message(self, win: ComposeWindow):
        """Send now. If it takes longer than a moment (a reply through a draft, big files, a
        slow server), the message goes to the Outbox to wait, the window closes, and the
        sending carries on from there. If the server can't be reached, it waits in the Outbox
        (with copies of its files) and goes out on a later try. A refusal (an address the
        server won't take) is shown, and the window stays open to fix it: or, when the window
        has gone, the message stays in the Outbox with the reason, to open and fix."""
        box = self._sending_box(win)
        if box is None:
            return
        p = self._payload(box, win)
        win.act_send.setEnabled(False)
        win.act_later.setEnabled(False)
        title = p["subject"] or "(no subject)"
        delay = 0 if p["deliver_at"] else self.settings.get("send/delay_sec")
        if delay:  # wait in the Outbox first, so it can be taken back
            p["hold_until"] = time.time() + delay
            keep_files(p, self._outbox_folder())
            item = self.store.outbox_add(box.id, p)
            win.sent = True  # (closes without asking)
            win.close()
            self._outbox_changed()
            self._show_hold(item, title, p["hold_until"])
            return
        state = {"item": None, "over": False}  # the Outbox item it waits in; finished?
        started = time.perf_counter()

        def job():
            try:
                deliver(box.graph, p)
                return None
            except Exception as exc:
                if not transient(exc):
                    raise
                keep_files(p, self._outbox_folder())
                return str(exc)

        def detach():
            """Still sending: let it wait in the Outbox, and give the window back."""
            if state["over"] or state["item"] is not None:
                return
            try:  # (the worker is writing to `p`: a copy of how far it got)
                waiting = copy.deepcopy(p)
            except RuntimeError:
                return  # changed under our hands: keep the window, look again at the end
            # If this app is closed before the send ends, the Outbox has it as a send that
            # may have got through (so it looks in Sent Items before it sends again).
            waiting["tried"], waiting["maybe_sent"] = True, time.time()
            state["item"] = self.store.outbox_add(box.id, waiting)
            self._sending.add(state["item"])
            win.sent = True  # (closes without asking)
            win.close()
            self.statusBar().showMessage(
                f"Sending \"{title}\" in the Outbox…", 8000)
            self._outbox_changed()

        def finish():
            state["over"] = True
            timer.stop()
            item = state["item"]
            if item is not None:
                self._sending.discard(item)
            return item

        def done(queued: str | None):
            item = finish()
            log.info("send of %r took %.1fs (%s)", title, time.perf_counter() - started,
                     "queued" if queued else "sent")
            if item is not None:  # the window has gone: the Outbox item is what's left
                if queued is None:
                    self.store.outbox_remove(item)
                else:
                    self.store.outbox_update(item, p, queued)
            else:
                win.sent = True
                win.close()
                if queued is not None:
                    self.store.outbox_add(box.id, p, queued)
            if queued is not None:
                self.statusBar().showMessage(
                    f"Not sent yet ({queued}): \"{title}\" waits in "
                    "the Outbox and goes out when the server can be reached", 10_000)
                self._outbox_changed()
                return
            self._outbox_changed()
            if p["deliver_at"]:
                self.store.schedule_add(p["draft_id"], p["deliver_at"])
                when = dt.datetime.fromtimestamp(p["deliver_at"]).strftime("%a %b %d, %H:%M")
                self.statusBar().showMessage(
                    f"Scheduled: \"{title}\" for {when}. The server has it "
                    f"{p.get('server_says', '(not checked)')}", 20_000)
            else:
                self.statusBar().showMessage(f"Sent: {title}", 5000)
            self._answered(p)
            QTimer.singleShot(5000, self.sync_current)  # the reply mark, Sent Items

        def failed(msg: str):
            item = finish()
            log.warning("send of %r failed after %.1fs: %s", title,
                        time.perf_counter() - started, msg)
            if item is not None:  # the window has gone: the message stays, with the reason
                try:
                    keep_files(p, self._outbox_folder())
                except OSError:
                    pass
                self.store.outbox_update(item, p, msg, refused=True)
                self._outbox_changed()
                QMessageBox.warning(
                    self, "Send", f"\"{title}\" wasn't sent.\n\n{msg}\n\nIt's in the "
                    "Outbox: open it there to fix it, then send it again.")
                return
            win.act_send.setEnabled(True)
            win.act_later.setEnabled(True)
            self._saved(win, p)  # (a draft may have been made: the next try reuses it)
            win.draft_id = p["draft_id"]
            QMessageBox.warning(win, "Send", f"The message wasn't sent.\n\n{msg}")

        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(detach)
        timer.start(self.SEND_PATIENCE_MS)
        self._run(job, done, on_failed=failed, activity="Sending…", pool=self.send_pool)

    def _answered(self, p: dict):
        """The replied / forwarded mark on the original, right away."""
        verb = {"reply": 102, "replyAll": 103, "forward": 104}.get(p["kind"])
        if p["original_id"] and verb:
            self.store.mark_responded(p["original_id"], verb)
            row = self.store.message_row(p["original_id"])
            if row is not None:
                self.msg_list.model_.update_rows([row])

    def _is_draft(self, row) -> bool:
        folder = self.store.folder_row(row["folder_id"])
        return bool(folder and folder["well_known"] == "drafts")

    def edit_draft(self, mid: str):
        """Open a message from Drafts to go on writing it. Save draft and Send then update
        that same draft on the server (no second copy). It is read from the server, not the
        cache: it may have been changed elsewhere."""
        for w in self._windows:  # already open for editing: bring it forward
            if isinstance(w, ComposeWindow) and w.draft_id == mid:
                w.raise_()
                w.activateWindow()
                return
        row = self.store.message_row(mid)
        box = self.mailboxes.for_folder(row["folder_id"]) if row else None
        if box is None:
            return

        def people(items):
            return [format_address((r.get("emailAddress") or {}).get("name") or "",
                                   (r.get("emailAddress") or {}).get("address") or "")
                    for r in items or [] if (r.get("emailAddress") or {}).get("address")]

        def job():
            data = box.graph.get_draft(mid)
            body = data.get("body") or {}
            html = (body.get("contentType") or "html").lower() == "html"
            content = body.get("content") or ""
            pictures = html and bool(cid_refs(content))
            if html:  # its pictures, as the editor holds them
                content = box.bodies.with_pictures(mid, content)
            attachments = []
            if data.get("hasAttachments"):
                attachments = [Attachment.from_server(a) for a in
                               box.graph.attachments(box.graph.message_path(mid))
                               if not a.get("isInline")]
            return data, html, content, pictures, attachments

        def done(result):
            data, html, content, pictures, attachments = result
            win = self._compose(account_id=box.account_id)
            win.mailbox_id, win.draft_id = box.id, mid
            win.originals_known = True  # (what the server has is what the list shows)
            win.had_pictures = pictures
            win.load(data.get("subject") or "", people(data.get("toRecipients")),
                     people(data.get("ccRecipients")), people(data.get("bccRecipients")),
                     html, content, attachments)
            win.mark_saved(mid)  # as it is on the server: closing it unchanged asks nothing

        self._run(job, done, activity="Opening draft…",
                  on_failed=lambda msg: QMessageBox.warning(
                      self, "Draft", f"The draft couldn't be opened.\n\n{msg}"))

    def save_draft(self, win: ComposeWindow):
        box = self._sending_box(win)
        if box is None:
            return
        closing = win.sent  # "Save draft" from closing the window
        p = self._payload(box, win)

        def done(draft_id: str):
            self._saved(win, p)
            win.mark_saved(draft_id)
            self.statusBar().showMessage("Saved to Drafts", 3000)
            QTimer.singleShot(2000, lambda: self.sync_current(full=False))  # the list's copy
            if closing:
                win.close()

        def failed(msg: str):
            win.sent = False
            QMessageBox.warning(win, "Save draft", f"The draft wasn't saved.\n\n{msg}")

        self._run(lambda: write_draft(box.graph, p), done, on_failed=failed,
                  activity="Saving draft…")

    # -- the Outbox ------------------------------------------------------------
    @staticmethod
    def outbox_id(mid: str | None) -> int | None:
        """The Outbox item a message-list id stands for ("outbox:<n>"), if it is one."""
        return int(mid[7:]) if mid and mid.startswith("outbox:") else None

    def _clean_outbox_files(self):
        """Remove copies of files no waiting message uses any more (one taken out of the
        Outbox to edit leaves its copies to the window)."""
        root = Path(self.store.path).parent / "outbox"
        used = {json.loads(i["payload"]).get("files") for i in self.store.outbox_items()}
        for folder in root.iterdir() if root.is_dir() else []:
            if str(folder) not in used:
                shutil.rmtree(folder, ignore_errors=True)

    def _outbox_totals(self) -> dict[str, int]:
        """Each mailbox's Outbox folder -> its waiting messages (for the folder's count)."""
        return {fid: n for mbox, n in self.store.outbox_counts().items()
                if (fid := self.store.well_known_folder(mbox, "outbox"))}

    def _outbox_changed(self):
        self.folder_tree.extra_totals = self.favorites.extra_totals = self._outbox_totals()
        self.folder_tree.refresh_counts()
        self.favorites.refresh_counts()
        self.status.refresh()
        folder = self.store.folder_row(self._current_folder) if self._current_folder else None
        if folder is not None and folder["well_known"] == "outbox":
            self._refresh_messages()

    def flush_outbox(self, everything: bool = False):
        """Try the Outbox again: the messages that couldn't reach the server (and, with
        `everything`, the ones it refused too: Send/Receive). A mailbox still offline is
        left for later; a refusal is reported and stays in the Outbox for you to fix."""
        if self._flushing:
            return
        items = self.store.outbox_items(refused=everything)
        boxes = {b.id: b for b in self.mailboxes.all()}
        items = [i for i in items if i["mailbox_id"] in boxes and i["id"] not in self._sending]
        if not items:
            return
        self._flushing = True

        def job():
            sent, refused, offline = [], [], set()
            for item in items:
                if item["mailbox_id"] in offline or self.store.outbox_item(item["id"]) is None:
                    continue  # (taken out to edit meanwhile)
                p = json.loads(item["payload"])
                if not ready(p):  # it may have got through: give it time to show up
                    continue
                try:
                    deliver(boxes[item["mailbox_id"]].graph, p)
                except Exception as exc:
                    if transient(exc):
                        offline.add(item["mailbox_id"])
                        self.store.outbox_update(item["id"], p, str(exc))
                    else:
                        self.store.outbox_update(item["id"], p, str(exc), refused=True)
                        refused.append((p["subject"], str(exc)))
                    continue
                log.info("outbox: %r sent (%s)", p["subject"], p.get("server_says", "-"))
                if p.get("deliver_at") and p.get("draft_id"):
                    self.store.schedule_add(p["draft_id"], p["deliver_at"])
                self.store.outbox_remove(item["id"])
                drop_files(p)
                sent.append(p)
            return sent, refused

        def done(result):
            self._flushing = False
            self._schedule_holds()
            sent, refused = result
            for p in sent:
                self._answered(p)
            self._outbox_changed()
            if sent:
                n = len(sent)
                self.statusBar().showMessage(
                    f"Sent {n} message{'s' if n != 1 else ''} from the Outbox", 5000)
                QTimer.singleShot(5000, self.sync_current)
            if refused:
                QMessageBox.warning(self, "Outbox", "The server didn't accept:\n\n" + "\n".join(
                    f"\"{subject or '(no subject)'}\": {why}" for subject, why in refused)
                    + "\n\nThey stay in the Outbox: open one to fix it, then send it again.")

        def failed(_msg):
            self._flushing = False
            self._schedule_holds()

        self._run(job, done, on_failed=failed, activity="Sending Outbox…")

    # -- delayed sending ---------------------------------------------------------
    def _schedule_holds(self):
        """Wake up when the next held message's delay is over, to send it."""
        now = time.time()
        due = [h for i in self.store.outbox_items(refused=False)
               if (h := json.loads(i["payload"]).get("hold_until", 0))]
        if not due:
            self._hold_timer.stop()
            return
        self._hold_timer.start(max(int((min(due) - now) * 1000), 0) + 300)

    def _show_hold(self, item_id: int, title: str, until: float):
        """A line in the status bar with a countdown and Undo, for the message just sent."""
        self._hold_item, self._hold_title, self._hold_until = item_id, title, until
        self._hold_bar.show()
        self._tick_hold()
        self._hold_tick.start()
        self._schedule_holds()

    def _tick_hold(self):
        left = int(self._hold_until - time.time()) + 1
        item = self.store.outbox_item(self._hold_item) if self._hold_item else None
        if item is None or left <= 0:
            self._hold_tick.stop()
            self._hold_bar.hide()
            self._hold_item = None
            return
        self._hold_label.setText(f"Sending \"{self._hold_title}\" in {left} s")

    def _undo_hold(self):
        item, self._hold_item = self._hold_item, None
        self._hold_tick.stop()
        self._hold_bar.hide()
        if item is not None:
            self.edit_outbox_item(item)  # back in a compose window, as you left it

    def _show_outbox_item(self, item_id: int, view):
        """A waiting message in the reader: as it will go out."""
        item = self.store.outbox_item(item_id)
        if item is None:
            view.show_placeholder("This message is no longer in the Outbox.")
            return
        p = json.loads(item["payload"])
        body = p["message"]["body"]["content"]
        if p["html"]:
            body = resolve_cids(body, {i.content_id.lower(): (i.content_type, i.data)
                                       for i in pictures_of(p)})
        view.set_body("html" if p["html"] else "text", body, self.images_action.isChecked())

    def edit_outbox_item(self, item_id: int):
        """Take a waiting message out of the Outbox and open it to change (Send puts it back
        on its way)."""
        item = self.store.outbox_item(item_id)
        if item is None:
            return
        if item_id in self._sending:
            self.statusBar().showMessage("That message is being sent right now", 4000)
            return
        p = json.loads(item["payload"])
        original = self.store.message_row(p["original_id"]) if p["original_id"] else None
        win = self._compose(account_id=next((b.account_id for b in self.mailboxes.all()
                                             if b.id == p["mailbox_id"]), None))
        win.mailbox_id = p["mailbox_id"]
        win.kind, win.draft_id = p["kind"], p["draft_id"]
        win.deliver_at = p.get("deliver_at")
        win.back_to_outbox = self._put_back_in_outbox
        win.original = original if original is not None else (
            {"id": p["original_id"]} if p["original_id"] else None)
        win.originals_known = p["originals_known"]
        win.had_pictures = p["had_pictures"]
        win.load(p["subject"], p["to"], p["cc"], p["bcc"], p["html"],
                 resolve_cids(p["body"], {i.content_id.lower(): (i.content_type, i.data)
                                          for i in pictures_of(p)}) if p["html"] else p["body"],
                 attachments_of(p))
        log.info("outbox: %r taken out to edit", p["subject"])
        self.store.outbox_remove(item_id)  # (its files stay: the window uses them)
        self._outbox_changed()
        self.statusBar().showMessage("Taken out of the Outbox to edit: Send to send it", 6000)

    def _put_back_in_outbox(self, win: ComposeWindow):
        """A message taken out of the Outbox to edit, closed without sending: back it goes,
        as it is now."""
        box = self._sending_box(win)
        if box is None:
            return
        p = self._payload(box, win)
        keep_files(p, self._outbox_folder())
        self.store.outbox_add(box.id, p)
        log.info("outbox: %r put back", p["subject"])
        self._outbox_changed()
        self.statusBar().showMessage("Put back in the Outbox", 4000)

    # -- calendar ------------------------------------------------------------
    def _calendar_boxes(self):
        return [b for b in self.mailboxes.all() if b.calendar is not None]

    def _calendar_box(self, account_id: str | None = None):
        boxes = self._calendar_boxes()
        return next((b for b in boxes if b.account_id == account_id),
                    boxes[0] if boxes else None)

    def refresh_calendar(self, calendars: bool = False):
        """Fetch the events of the period the Calendar page shows (and, with `calendars`, the
        list of calendars and categories first)."""
        boxes = self._calendar_boxes()
        if not boxes:
            return
        if self._calendar_busy:  # fetch again once this one is done
            self._calendar_fetch_soon.start()
            return
        self._calendar_busy = True
        first, last = self.calendar_page.period()

        def job():
            for box in boxes:
                if calendars or not any(c["account_id"] == box.account_id
                                        for c in self.store.calendar_rows()):
                    box.calendar.sync_calendars()
                box.calendar.fetch(first, last)
                if not (first <= today and last >= ahead):  # keep the coming week for reminders
                    box.calendar.fetch(today - dt.timedelta(days=1), ahead)

        today = dt.date.today()
        ahead = today + dt.timedelta(days=ReminderService.WINDOW_DAYS)

        def done(_):
            self._calendar_busy = False
            self.reminders.check()
            if calendars:
                self.calendar_page.reload_calendars()
            self.calendar_page.reload()
            if self.calendar_page.period() != (first, last):  # moved on meanwhile
                self._calendar_fetch_soon.start()

        def failed(_msg):
            self._calendar_busy = False

        self._run(job, done, on_failed=failed, activity="Updating calendar…")

    @staticmethod
    def _time_zone() -> str:
        """This computer's time zone by its Windows name (what Exchange understands best),
        so repeating events keep their wall-clock time across daylight saving changes."""
        from PySide6.QtCore import QTimeZone
        iana = QTimeZone.systemTimeZoneId()  # (a QByteArray, which the next call wants)
        windows = bytes(QTimeZone.ianaIdToWindowsId(iana)).decode() if not iana.isEmpty() else ""
        return windows or "UTC"

    def _event_editor(self, row=None, **kwargs) -> EventEditor:
        box = self._calendar_box(row["account_id"] if row else None)
        me = box.display_name if box else ""

        def schedule(addresses, day, done):
            if box is None:
                return
            start = dt.datetime.combine(day, dt.time()).astimezone()
            end = start + dt.timedelta(days=1)
            utc = lambda t: t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
            self._run(lambda: box.graph.schedule(addresses, utc(start), utc(end)), done,
                      activity="Checking availability…")

        def fetch_rooms(kind, argument, done, failed):
            """The organization's room lists / rooms for the room picker (asked once each)."""
            if box is None:
                failed("Sign in first.")
                return
            key = (box.account_id, kind, argument)
            if key in self._room_cache:
                done(self._room_cache[key])
                return

            def job():
                return box.graph.room_lists() if kind == "lists" else box.graph.rooms(argument)

            def got(items):
                self._room_cache[key] = items
                done(items)

            def problem(msg):
                if "403" in msg or "401" in msg or "Authorization" in msg:
                    msg = ("this account can't list rooms (personal accounts have none, and "
                           "an administrator may have turned it off).")
                failed(msg)

            self._run(job, got, on_failed=problem, activity="Getting rooms…")

        dlg = EventEditor(self.store.calendar_rows(), self.store.category_colors(),
                          suggestions(self.store), schedule, me, row=row, parent=self,
                          tz=self._time_zone(), rooms=fetch_rooms, **kwargs)
        if row is not None and box is not None:  # the full notes (the list has a preview)
            event_id = row["id"]

            def load_body():
                content_type, content = box.graph.event_body(event_id)
                wanted = cid_refs(content) if content_type == "html" else set()
                if wanted:  # its pictures, as data: URIs the editor can show
                    try:
                        content = resolve_cids(content, box.graph.inline_images(
                            box.graph.event_path(event_id), wanted))
                    except Exception:  # (the notes without pictures, then)
                        log.exception("pictures of event %s", event_id)
                return content_type, content

            self._run(load_body, lambda body: dlg.set_body(*body))
            self._run(lambda: [Attachment.from_server(a) for a in box.graph.attachments(
                box.graph.event_path(event_id)) if not a.get("isInline")],
                dlg.set_attachments)
        return dlg

    def new_event(self, start=None, end=None, all_day: bool = False):
        if not self._calendar_boxes():
            self.statusBar().showMessage("Sign in first", 4000)
            return
        dlg = self._event_editor(start=start, end=end, all_day=all_day)
        if dlg.exec():
            self._save_event(dlg, None)

    def _series_choice(self, row, verb: str) -> str | None:
        """For an occurrence of a repeating event: "one", "series", or None (cancelled)."""
        if not row["series_id"]:
            return "one"
        box = QMessageBox(QMessageBox.Icon.Question, "Repeating event",
                          f"\"{row['subject']}\" is part of a series. {verb.capitalize()} just "
                          "this one, or the whole series?", parent=self)
        one = box.addButton("Just this one", QMessageBox.ButtonRole.AcceptRole)
        series = box.addButton("The whole series", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return {one: "one", series: "series"}.get(box.clickedButton())

    def edit_event(self, event_id: str):
        row = self.store.event_row(event_id)
        if row is None:
            return
        choice = self._series_choice(row, "open")
        if choice == "one":
            dlg = self._event_editor(row=row)
            if dlg.exec():
                self._save_event(dlg, row)
        elif choice == "series":
            self._edit_series(row)

    def _edit_series(self, occurrence):
        """Fetch the series' master event (it has the pattern) and edit that."""
        box = self._calendar_box(occurrence["account_id"])
        if box is None:
            return
        series_id, calendar_id = occurrence["series_id"], occurrence["calendar_id"]

        def done(master: dict):
            row = calendar_event_row(master, box.account_id, calendar_id)
            dlg = self._event_editor(row=row, recurrence=master.get("recurrence"), series=True)
            if dlg.exec():
                self._save_event(dlg, row)

        self._run(lambda: box.graph.get_event(series_id), done, activity="Opening series…",
                  on_failed=lambda msg: QMessageBox.warning(
                      self, "Calendar", f"Couldn't open the series.\n\n{msg}"))

    # -- tasks ---------------------------------------------------------------
    def _task_boxes(self):
        return [b for b in self.mailboxes.all() if b.tasks is not None]

    def _task_box(self, account_id: str | None):
        boxes = self._task_boxes()
        return next((b for b in boxes if b.account_id == account_id), boxes[0] if boxes else None)

    def _default_task_list(self, account_id: str | None = None) -> str | None:
        rows = self.store.task_lists(account_id) or self.store.task_lists()
        return next((r["id"] for r in rows if r["well_known"] == "defaultList"),
                    rows[0]["id"] if rows else None)

    def refresh_tasks(self):
        """Get every account's To Do lists and their changes."""
        boxes = self._task_boxes()
        if self._tasks_busy or not boxes:
            return
        self._tasks_busy = True

        def job():
            problems = []
            for box in boxes:
                try:
                    box.tasks.sync()
                except Exception as exc:
                    log.warning("tasks not synced for %s: %s", box.display_name, exc)
                    problems.append(f"{box.display_name}: {exc}")
            return problems

        def done(problems):
            self._tasks_busy = False
            self._tasks_changed()
            if problems:
                self.statusBar().showMessage("Couldn't get tasks: " + "; ".join(problems),
                                             10_000)

        def failed(_msg):
            self._tasks_busy = False

        self._run(job, done, on_failed=failed, activity="Syncing tasks…")

    def _tasks_changed(self):
        self.tasks_page.reload()
        n = self.tasks_page.overdue_count()
        act = self._nav["tasks"]
        act.setText(f"Tasks ({n})" if n else "Tasks")
        act.setIcon(iconset.load_colored("square-check-big", "#c42b1c") if n
                    else iconset.load("square-check-big"))
        act.setToolTip(f"Tasks (Ctrl+4): {n} overdue" if n else "Tasks (Ctrl+4)")
        self.reminders.check()

    def new_task(self, list_id: str | None = None, title: str = "", body: str = "",
                 due: dt.date | None = None, links: list | None = None,
                 account_id: str | None = None):
        """A new task (Ctrl+Shift+T), in `list_id` or the default list."""
        lists = self.store.task_lists()
        if not lists:
            QMessageBox.information(self, "Tasks", "Your task lists haven't arrived yet. "
                                    "They're being fetched: try again in a moment.")
            self.refresh_tasks()
            return
        dlg = self._task_editor(list_id=list_id or self._default_task_list(account_id),
                                title=title, body=body, due=due, links=links)
        if dlg.exec():
            self._save_task(dlg, None)

    def _task_editor(self, row=None, **kwargs) -> TaskEditor:
        """The editor for a task (`row`) or a new one; for an email's task, which email."""
        dlg = TaskEditor(self.store.task_lists(), self.store.category_colors(), row=row,
                         tz=self._time_zone(), parent=self,
                         account_names=self.store.account_names(), **kwargs)
        dlg.openEmailRequested.connect(self.open_task_email)
        if row is None:
            return dlg
        lst = self.store.task_list(row["list_id"])
        box = self._task_box(row["account_id"])
        if row["links"] is None and box is not None and lst is not None \
                and lst["well_known"] == "flaggedEmails":  # which email: ask the server
            self._run(lambda: box.tasks.links(row["list_id"], row["id"]),
                      lambda links: dlg.show_links([(n, u, e) for n, u, e, _ in links]))
        return dlg

    def edit_task(self, task_id: str):
        row = self.store.task(task_id)
        if row is None:
            return
        dlg = self._task_editor(row)
        if dlg.exec():
            self._save_task(dlg, row)

    def _save_task(self, dlg: TaskEditor, row):
        draft, list_id = dlg.draft(self._time_zone()), dlg.list_id()
        lst = self.store.task_list(list_id)
        box = self._task_box(lst["account_id"] if lst else None)
        old_box = self._task_box(row["account_id"]) if row is not None else None
        if box is None:
            return

        def job():
            if row is None:
                return box.tasks.save(list_id, draft)
            if row["list_id"] == list_id:
                return box.tasks.save(list_id, draft, row["id"])
            if old_box is box:
                return box.tasks.move(row["id"], list_id, draft)
            made = box.tasks.save(list_id, draft)  # (to another account's list)
            old_box.tasks.delete(row["list_id"], row["id"])
            return made

        self._run(job, lambda _: (self._tasks_changed(),
                                  self.statusBar().showMessage("Task saved", 3000)),
                  activity="Saving task…", on_failed=lambda msg: QMessageBox.warning(
                      self, "Tasks", f"The task wasn't saved.\n\n{msg}"))

    def quick_add_task(self, list_id: str, title: str):
        """From the box on the Tasks page: due today, like Outlook's To-Do Bar."""
        list_id = list_id if list_id != ALL_TASKS else self._default_task_list()
        lst = self.store.task_list(list_id) if list_id else None
        box = self._task_box(lst["account_id"] if lst else None)
        if box is None or lst is None:
            self.refresh_tasks()
            return
        draft = TaskDraft(title, due=dt.date.today(), tz=self._time_zone())
        self._run(lambda: box.tasks.save(list_id, draft), lambda _: self._tasks_changed(),
                  activity="Saving task…", on_failed=lambda msg: QMessageBox.warning(
                      self, "Tasks", f"The task wasn't added.\n\n{msg}"))

    def _task_changes(self, ids: list[str], fields: dict, local: dict, then=None):
        """Change some tasks: here at once, then on the server (put back if it fails);
        `then()` after that."""
        rows = [r for r in map(self.store.task, ids) if r is not None]
        for r in rows:
            self.store.update_task(r["id"], **local)
        self._tasks_changed()
        work = [(self._task_box(r["account_id"]), r) for r in rows]

        def job():
            for box, r in work:
                if box is not None:
                    box.tasks.update(r["list_id"], r["id"], fields)

        def failed(msg):
            QMessageBox.warning(self, "Tasks", f"The change didn't reach the server.\n\n{msg}")
            self.refresh_tasks()  # (back as the server has it)

        def done(_):
            self._tasks_changed()
            if then is not None:
                then()

        self._run(job, done, on_failed=failed, activity="Saving tasks…")

    def complete_tasks(self, ids: list[str], done: bool):
        """Mark complete (or not). Completing a repeating task makes To Do create the next
        one: it's fetched once the change has gone through."""
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        status = "completed" if done else "notStarted"
        repeating = done and any(r is not None and r["recurrence"]
                                 for r in map(self.store.task, ids))
        self._task_changes(ids, {"status": status},
                           {"status": status, "completed": now if done else None},
                           then=self.refresh_tasks if repeating else None)
        self.statusBar().showMessage("Marked complete" if done else "Marked not complete",
                                     3000)

    def set_task_due(self, ids: list[str], choice: str):
        """Outlook's follow-up dates: Today, Tomorrow, This week, Next week, No date."""
        day = quick_due(choice, dt.date.today())
        due = {"dateTime": f"{day.isoformat()}T00:00:00", "timeZone": self._time_zone()} \
            if day else None
        self._task_changes(ids, {"dueDateTime": due},
                           {"due": day.isoformat() if day else None})

    def delete_tasks(self, ids: list[str]):
        rows = [r for r in map(self.store.task, ids) if r is not None]
        if not rows:
            return
        what = f"\"{rows[0]['title']}\"" if len(rows) == 1 else f"these {len(rows)} tasks"
        if QMessageBox.question(self, "Delete task", f"Delete {what}?") != \
                QMessageBox.StandardButton.Yes:
            return
        work = [(self._task_box(r["account_id"]), r) for r in rows]

        def job():
            for box, r in work:
                if box is not None:
                    box.tasks.delete(r["list_id"], r["id"])

        self._run(job, lambda _: (self._tasks_changed(),
                                  self.statusBar().showMessage("Deleted", 3000)),
                  activity="Deleting tasks…", on_failed=lambda msg: QMessageBox.warning(
                      self, "Tasks", f"Not everything was deleted.\n\n{msg}"))

    def open_task_email(self, task_id: str):
        """The email a task came from: here if it's stored, else in Outlook on the web."""
        row = self.store.task(task_id)
        box = self._task_box(row["account_id"]) if row is not None else None
        if row is None:
            return
        if row["links"] is None and box is not None:
            self._run(lambda: box.tasks.links(row["list_id"], task_id),
                      lambda _: self._open_links(task_id))
        else:
            self._open_links(task_id)

    def _open_links(self, task_id: str):
        row = self.store.task(task_id)
        links = json.loads(row["links"]) if row is not None and row["links"] else []
        for _name, url, external, *_ in links:
            msg = self.store.message_row(external) if external else None
            if msg is not None and msg["folder_id"]:
                self.tray.show_window()
                self.show_page("mail")
                self.folder_tree.select_folder(msg["folder_id"])
                self.msg_list.select_id(external)
                self.open_message(external)
                return
        url = next((u for _, u, *_ in links if u), "")
        if url:
            QDesktopServices.openUrl(QUrl(url))
        else:
            self.statusBar().showMessage("This task doesn't say which email it came from", 5000)

    def task_from_message(self, mid: str | None = None):
        """Create a task from a message (as dragging it to Tasks did in Outlook): its subject,
        its text as notes, due today, and a link back to it."""
        mid = mid or self.msg_list.current_id() or self._current_message
        row = self.store.message_row(mid) if mid else None
        box = self.mailboxes.for_folder(row["folder_id"]) if row else None
        if row is None or box is None:
            return
        account = box.account_id

        def job():
            try:
                body = box.bodies.get(mid)
                text = body_text(body.content_type, body.content)
            except Exception as exc:
                log.info("message text not fetched for a task: %s", exc)
                text = row["preview"] or ""
            try:
                url = box.graph.message_link(mid)
            except Exception as exc:
                log.info("message link not fetched: %s", exc)
                url = ""
            return text, url

        def done(result):
            text, url = result
            sender = row["sender_name"] or row["sender_addr"] or ""
            head = f"From: {sender}\nReceived: {row['received'] or ''}\n\n"
            subject = row["subject"] or "(no subject)"
            self.new_task(title=subject, body=head + text[:8000], due=dt.date.today(),
                          links=[(subject, url, mid)], account_id=account)

        self._run(job, done, activity="Reading message…")

    def _open_event(self, event_id: str):
        """From a reminder: show the event in the Calendar and open it."""
        row = self.store.event_row(event_id)
        if row is None:
            return
        self.tray.show_window()
        self.show_page("calendar")
        self.calendar_page.go_to(event_span(row)[0].date())
        self.calendar_page.select_event(event_id)
        self.edit_event(event_id)

    def remind_me(self, ids: list[str] | None = None):
        """Message > Remind me…: bring the selected message(s) back up at a time you pick."""
        ids = ids or self.msg_list.selected_ids()
        rows = [r for r in map(self.store.message_row, ids) if r is not None]
        if not rows:
            return
        from .schedule_dialog import ScheduleDialog
        dlg = ScheduleDialog(self, "Remind me", "WaddleMail reminds you about "
                             + (f"\"{rows[0]['subject'] or '(no subject)'}\"" if len(rows) == 1
                                else f"these {len(rows)} messages") + " at this time.", "Remind me")
        if not dlg.exec():
            return
        due = dt.datetime.fromtimestamp(dlg.when(), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for r in rows:
            self.store.follow_up_set(r["id"], due, r["subject"] or "",
                                     r["sender_name"] or r["sender_addr"] or "")
        self.reminders.check()
        self._refresh_messages()
        self.statusBar().showMessage(
            f"You'll be reminded at {dt.datetime.fromtimestamp(dlg.when()):%a %b %d, %H:%M}", 5000)

    def clear_reminder(self, ids: list[str] | None = None):
        for mid in ids or self.msg_list.selected_ids():
            self.store.follow_up_remove(mid)
        self.reminders.check()
        self._refresh_messages()

    def _open_message_reminder(self, message_id: str):
        row = self.store.message_row(message_id)
        if row is None or not row["folder_id"]:
            self.statusBar().showMessage("That message is no longer here", 5000)
            return
        self.tray.show_window()
        self.show_page("mail")
        self.folder_tree.select_folder(row["folder_id"])
        self.msg_list.select_id(message_id)
        self.open_message(message_id)

    def _open_reminder(self, key: str):
        if key.startswith("msg:"):
            self._open_message_reminder(key[4:])
        elif key.startswith("task:"):
            self.tray.show_window()
            self.show_page("tasks")
            self.edit_task(key[5:])
        else:
            self._open_event(key)

    def dismiss_reminders(self, keys: list):
        for k, _ in [k for k in keys if k[0].startswith("msg:")]:
            self.store.follow_up_remove(k[4:])
        keys = [k for k in keys if not k[0].startswith("msg:")]
        tasks = [k[5:] for k, _ in keys if k.startswith("task:")]
        keys = [k for k in keys if not k[0].startswith("task:")]
        for event_id, start in keys:
            self.store.set_reminder_state(event_id, start, dismissed=True)
        if tasks:  # a task's reminder is just turned off
            self._task_changes(tasks, {"isReminderOn": False}, {"reminder": None})
        self.reminders.check()
        self._reminder_calls([(eid, None) for eid, _ in keys])

    def snooze_reminders(self, keys: list, minutes: int):
        until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        for k, _ in [k for k in keys if k[0].startswith("msg:")]:
            row = self.store.follow_ups_due("9999")  # (every one: to find this one's text)
            mine = next((r for r in row if r["id"] == k[4:]), None)
            if mine is not None:
                self.store.follow_up_set(k[4:], until, mine["subject"], mine["sender"])
        keys = [k for k in keys if not k[0].startswith("msg:")]
        tasks = [k[5:] for k, _ in keys if k.startswith("task:")]
        keys = [k for k in keys if not k[0].startswith("task:")]
        for event_id, start in keys:
            self.store.set_reminder_state(event_id, start, snoozed_until=until)
        if tasks:  # a task's reminder moves on
            self._task_changes(tasks, {"isReminderOn": True, "reminderDateTime": {
                "dateTime": until.rstrip("Z"), "timeZone": "UTC"}}, {"reminder": until})
        self.reminders.check()
        self._reminder_calls([(eid, until) for eid, _ in keys])

    def _reminder_calls(self, items: list):
        """Tell Exchange too (dismiss, or snooze until), so Outlook elsewhere agrees. Best
        effort: it is already remembered here."""
        work = []
        for event_id, until in items:
            row = self.store.event_row(event_id)
            box = self._calendar_box(row["account_id"] if row else None)
            if box is not None:
                work.append((box, event_id, until))

        def job():
            for box, event_id, until in work:
                try:
                    if until:
                        box.graph.snooze_reminder(event_id, until)
                    else:
                        box.graph.dismiss_reminder(event_id)
                except Exception as exc:
                    log.info("reminder not synced for %s: %s", event_id, exc)

        if work:
            self._run(job, lambda _: None)

    def _save_event(self, dlg: EventEditor, row):
        draft, calendar_id = dlg.draft(), (row["calendar_id"] if row else dlg.calendar_id())
        cal = self.store.calendar_row(calendar_id)
        box = self._calendar_box(cal["account_id"] if cal else None)
        if box is None:
            return
        fields = draft.fields()
        meeting = bool(draft.required or draft.optional)
        # A series (new, changed, or no longer repeating): its occurrences have to be fetched
        # again. A single event or occurrence comes back whole and is stored as it is.
        series = bool(draft.recurrence) or dlg.series

        files = dlg.attachments.items()
        known = dlg.attachments_known
        attachments_changed = dlg.attachments_changed
        # pictures in the notes: inline attachments (also to remove ones taken out)
        pictures = draft.body is not None and bool(draft.inline or dlg.had_pictures)
        extra = attachments_changed or pictures

        def upload(event_id: str):
            path = box.graph.event_path(event_id)
            if attachments_changed:  # add the new files, remove the ones taken out
                reconcile(box.graph, path, files, remove_others=known)
            if pictures:
                ours = {i.content_id.lower() for i in draft.inline}
                reconcile_inline(box.graph, path, list(draft.inline),
                                 keep_others=bool(cid_refs(draft.body) - ours))

        def job():
            # Attachments and pictures go on before attendees hear about it, so the one
            # invitation or update they get has them: an existing event gets them first, a
            # new meeting is created without attendees, given them, then invited.
            if row is not None:
                if extra:
                    upload(row["id"])
                item = box.graph.save_event(fields, row["id"])
            elif meeting and extra:
                item = box.graph.save_event({k: v for k, v in fields.items()
                                             if k != "attendees"}, None, calendar_id)
                upload(item["id"])
                item = box.graph.save_event({"attendees": fields["attendees"]}, item["id"])
            else:
                item = box.graph.save_event(fields, None, calendar_id)
                if extra:
                    upload(item["id"])
            if not series:
                self.store.upsert_event(calendar_event_row(item, box.account_id, calendar_id))
            return item["id"]

        def done(event_id: str):
            self.calendar_page.selected = None if series else event_id
            self.calendar_page.reload()
            if series:
                self.refresh_calendar()
            what = "Meeting sent" if meeting and row is None else (
                "Update sent" if meeting else "Event saved")
            self.statusBar().showMessage(what, 4000)

        self._run(job, done, activity="Saving event…", on_failed=lambda msg: QMessageBox.warning(
            self, "Calendar", f"Couldn't save the event.\n\n{msg}"))

    def delete_event(self, event_id: str):
        row = self.store.event_row(event_id)
        box = self._calendar_box(row["account_id"] if row else None)
        if row is None or box is None:
            return
        choice = self._series_choice(row, "delete")
        if choice is None:
            return
        target = row["series_id"] if choice == "series" else event_id
        what = "the whole series " if choice == "series" else ""
        attendees = json.loads(row["attendees"] or "[]")
        if choice == "series":
            q = (f"Delete {what}\"{row['subject']}\"?"
                 + (f"\n\nThe {len(attendees)} attendee(s) are sent a cancellation."
                    if attendees and row["is_organizer"] else ""))
        elif attendees and row["is_organizer"]:
            q = (f"Cancel \"{row['subject']}\"?\n\nThe {len(attendees)} attendee(s) are sent "
                 "a cancellation.")
        elif attendees:
            q = (f"Delete \"{row['subject']}\" from your calendar?\n\nThe organizer isn't "
                 "told; to let them know, use Decline instead.")
        else:
            q = f"Delete \"{row['subject']}\"?"
        if QMessageBox.question(self, "Calendar", q) != QMessageBox.StandardButton.Yes:
            return

        def job():
            box.graph.delete_event(target)
            self.store.delete_event(event_id)

        def done(_):
            self.calendar_page.reload()
            self.statusBar().showMessage("Deleted", 3000)
            if choice == "series":
                self.refresh_calendar()  # the other occurrences go too

        self._run(job, done, activity="Deleting event…", on_failed=lambda msg: QMessageBox.warning(
            self, "Calendar", f"Couldn't delete the event.\n\n{msg}"))

    def respond_event(self, event_id: str, response: str):
        row = self.store.event_row(event_id)
        box = self._calendar_box(row["account_id"] if row else None)
        if row is None or box is None:
            return
        words = {"accept": "Accepted", "tentativelyAccept": "Tentatively accepted",
                 "decline": "Declined"}

        def job():
            box.graph.respond_event(event_id, response)

        def done(_):
            self.statusBar().showMessage(f"{words[response]}: {row['subject']}", 4000)
            self.refresh_calendar()  # the server may move a declined meeting out

        self._run(job, done, activity="Sending response…",
                  on_failed=lambda msg: QMessageBox.warning(
                      self, "Calendar", f"Couldn't send the response.\n\n{msg}"))

    # -- preferences ----------------------------------------------------
    def show_preferences(self):
        dlg = PreferencesDialog(self.settings, self._clear_cache, self, store=self.store,
                                accounts=self._compose_accounts())
        if dlg.exec():
            self._apply_settings()
            self._no_older.clear()
            self._refresh_messages()
            self.statusBar().showMessage("Preferences saved", 3000)
            self.sync_current()  # a longer sync period fetches the extra mail now

    def _retheme(self):
        """The theme changed while running: what was drawn in the old colours, again."""
        iconset.load_colored.cache_clear()
        self.msg_list.model_.refresh_palette()
        self.msg_list.viewport().update()
        self._populate_folders()
        self.tray._redraw()

    def _apply_settings(self):
        s = self.settings
        theme.apply(s.get("view/theme"), s.get("view/accent"))  # (-> _retheme, if it changed)
        self.mailboxes.configure(s.download_days() or 36500,
                                 s.get("cache/max_mb") * 1024 * 1024)
        self.timer.setInterval(s.get("sync/interval_min") * 60_000)
        self.tray.set_mode(s.get("tray/icon"))
        self.tray.setVisible(s.get("tray/show") and QSystemTrayIcon.isSystemTrayAvailable())
        # With close-to-tray, closing the window mustn't end the program.
        QApplication.instance().setQuitOnLastWindowClosed(not self.close_to_tray())

    def _list_cutoff(self) -> str | None:
        days = self.settings.get("list/window_days")
        if not days:
            return None
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
        return cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")

    def _clear_cache(self):
        self.store.clear_bodies()
        self.statusBar().showMessage("Cached message bodies cleared", 3000)
