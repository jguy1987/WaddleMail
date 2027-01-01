# WaddleMail

A Linux mail client for Microsoft 365 / Outlook.com built on Microsoft Graph.

Disclaimer: This app is built using Claude Code. Claude consists of roughly 90% of the codebase, while the human touch
is responsible for 10%. I am a Python developer so I was able to audit the codebase and smoke test the entire way. 
I didn't find a simple Microsoft 365 mail client for my Fedora 45 install so I dialed up 
Claude to help me build one.

## What works

- Sign-in with MSAL (public client, system browser + PKCE, no client secret). Tokens are kept in the
  system keyring, or a 0600 file if no keyring is available.
  When a stored sign-in stops working, the status indicator says "Sign-in needed" and requests
  fail at once; click it to sign in again in the browser (nothing opens a page by itself, and
  an unfinished sign-in is given up after 5 minutes).
- **Adding an account**: the first run opens a welcome wizard that asks for your first account;
  File > Add account… asks the same. Choose the kind (Microsoft 365 / Exchange Online; IMAP /
  SMTP is listed for a later version) and type your address: the browser's sign-in page opens
  with it filled in (leave it empty to pick the account there). Cancelling the wizard leaves
  WaddleMail open, empty, until you add one.
- **Several accounts and shared mailboxes** in one folder pane (File > Add account… / Add shared
  mailbox…, or right-click the pane). Each mailbox is a heading with its folders below; right-click
  a heading to move the account up or down, remove a shared mailbox or sign out of an account. A shared mailbox can be a full
  mailbox (e.g. support@) or a person who shared only some folders with you: if the mailbox
  itself can't be listed, WaddleMail shows whichever default folders (Inbox, Sent Items, ...) you
  can open, with their subfolders.
- **Favorites** in a box of their own above the folder pane: right-click any folder > Add to
  Favorites, or drag a folder (Inbox too) into the box. They work like the folder itself (open
  it, drop mail on it, counts), from every mailbox, with the mailbox's name dimmed beside them
  when there are several (shortened first when space runs out; the folder's name always shows).
  Right-click a favorite to move it up or down or remove it; Del removes it from the Favorites
  (the folder stays). Drag the line between the box and the folders to make it taller or
  shorter, and the line beside them to make both wider; both are remembered.
  WaddleMail opens on the top favorite (the first in the box), or the Inbox when there are none.
- Folder pane in Outlook order: Inbox, Drafts, Sent Items, Deleted Items, Junk Email, Archive,
  Outbox, then other folders A-Z (subfolders A-Z). Each default folder has its own icon; unread
  counts are right-aligned (Drafts/Outbox show how many items they hold), and a collapsed folder
  adds up the unread mail in the subfolders it hides. Collapsed/expanded state is remembered.
- **Folder management**: right-click a folder for New subfolder, Rename (F2) and Delete (Del),
  or a mailbox heading for New folder; also File > New > Folder. Names are typed in place, as in
  Outlook (Enter saves, Esc cancels); a name already used next to it is refused. Delete moves
  the folder and everything in it to Deleted Items; deleting a folder that is already in Deleted
  Items removes it for good (after a warning). Default folders (Inbox, Sent Items, ...) and
  Exchange's system folders (Sync Issues and its Conflicts / Local Failures / Server Failures)
  can't be renamed, moved or deleted, and Outbox and the Sync Issues folders can't have
  subfolders (not by New folder, nor by moving a folder into them).
- **Moving folders**: drag a folder onto another folder, or onto the mailbox heading for the top
  level (the folder under the pointer is highlighted; hovering opens a closed folder), or
  right-click > Move folder….
- **Moving and copying mail**: drag messages from the list onto a folder (hold Ctrl to copy), or
  Message menu / right-click > Move to folder… (Ctrl+Shift+V) or Copy to folder…. The message
  window has the same Move and Copy buttons and a Message menu. The folder chooser has a
  filter box: type part of a name and press Enter. It starts on the folder you used last.
  - A move shows at once (the next message is selected, counts update) and goes through the
    same change queue as read/flag, so it also works offline and is undone if the server
    refuses it. A copy needs the server, which creates the new message.
- **Deleting mail**: Delete (Del; toolbar, Message menu, right-click, and the message window)
  moves messages to Deleted Items, as Outlook does, with no question; the next message is
  selected. In Deleted Items (or a folder in it), or with **Delete permanently** (Shift+Del),
  they're deleted for good after asking; Outlook's "Recover deleted items" can still bring them
  back for a while. Both go through the change queue, so they show at once and work offline;
  one the server refuses (a read-only shared mailbox) comes back.
  - **Empty Deleted Items**: right-click Deleted Items, or File > Empty Deleted Items…. After
    asking, it deletes every message in it on the server (not only those kept here), 20 per
    request with progress in the status bar, and the folders in it.
  - Moves and copies work within one mailbox; Graph can't move mail between mailboxes.
- Message list served from a local SQLite store, kept current with Graph **delta queries** (one
  cursor per folder). If the first sync fails (offline), the stored mail is still shown.
  - Opening a folder shows it from the store at once and syncs just that folder; the full
    sync (every account's Inbox, every mailbox's folders and counts) runs on the timer and
    Send/Receive. The list is rebuilt after a sync only if something in it changed.
  - Big folders stay quick: sorting happens in the model (not a Qt sort proxy asking Python
    for every comparison), and keeping open conversations and the selection looks those rows
    up directly. About a second for 36,000 messages, half that for 20,000.
  - Columns: read dot, replied/forwarded, attachment, importance, From (To in Sent Items, Drafts
    and Outbox), Subject, Received, flag; To and Size can be switched on. Click a header to sort
    by it, drag headers to reorder, right-click the header to show/hide columns. Order, widths
    and sort are remembered.
  - Unread mail is bold. Click the dot (or press **M**) to toggle read, click the flag column
    (or press **S**) to toggle the flag; both work on the whole selection. Message menu and
    right-click menu: Open in new window, Mark as read/unread (Ctrl+U), flag, Mark flag complete.
  - **Conversations** (View > Group by conversation): messages sharing a conversation fold
    into one row showing the participants, the subject without `RE:`/`FW:`, the message count
    and the newest date; it is bold while any message in it is unread. Click its arrow (or
    double-click, or press Enter / Right) to expand. Selecting it shows the newest message;
    marking read or flagging it applies to every message in it.
  - **Date headings** (View > Show date headings): Today, Yesterday, This week, Last week, This
    month, Last month, Older, while sorted by Received. Click a heading to fold it.
  - **Quick filter bar** (Thunderbird style, Ctrl+Shift+K): Unread / Flagged / Attachment
    toggles and a search box; every word typed must appear in the sender, recipients, subject,
    preview or **message text**. Esc clears. The filter resets when you change folder.
    - Mail stored locally is searched at once: metadata by substring, downloaded bodies through
      a full-text index (word prefixes, accent-insensitive).
    - A moment after you stop typing, the server is searched too (Graph `$search`, current
      folder, up to 250 hits). It finds mail whose body was never downloaded and mail older
      than the sync window; those hits are stored and merged into the list. The count shows
      how many came from the server.
- **Received attachments** (and your own, in Sent Items) are listed under the message header,
  in the reading pane and the message window. Double-click one to download it to a private
  temporary folder and open it with the desktop's app; right-click to save it (Save as), the
  selected ones or all of them (into a folder; names already there get " (2)"). An attached
  message saves as `.eml`. Pictures in the body (inline) aren't listed. An attached message
  (`.eml` or `.msg`) opens in a window of its own instead of in another program.
- **Opening `.eml` and `.msg` files**: File > Open message file… (Ctrl+O), `waddlemail
  message.eml`, or double-click one in the file manager (the menu entry from Help > Add to
  application menu offers WaddleMail for both types; a second start hands its files to the
  WaddleMail already running). Each opens read-only in a message window with its header, body
  (pictures the message carries are shown), and attachments, which open and save as usual;
  messages attached inside it open in turn. **Reply, Reply all and Forward** work from there
  too (a message opened from disk or from an attachment): as there is nothing on the server to
  answer, each makes a new message with the recipients, subject and quoted text filled in
  (a forward carries the message's files), from the account it was sent to, which you can change. `.msg` (Outlook's own format) is read without
  Outlook: HTML, or the HTML Outlook hides in RTF, or text. Nothing is added to a mailbox.
- **Pictures in the body** (inline `cid:` attachments, such as logos in signatures and pasted
  screenshots) show in the reader even with remote images off: they're fetched once, stored
  beside the cached body (counting toward the cache size) and work offline.
    - While searching, the "Show in message list" period is ignored, so old mail is found.
    - **Search operators**, typed in the box or set with the **Advanced** button (a form that
      reads and writes the same text): `from:` `to:` `cc:` `bcc:` `subject:` `body:`
      `category:`, `after:` `before:` `on:` (a date such as `2026-03-14`, `2026-03`, `2026`,
      `today`, `yesterday`, or `7d` / `2w` ago), `has:attachment`, `is:unread` / `is:read` /
      `is:flagged`, `importance:high`. Quote values with spaces (`from:"Alice Smith"`), put a
      `-` in front to exclude (`-from:newsletter`), and use `me` for yourself (`to:me`,
      `cc:me`, `from:me`). All terms must match; plain words still match anywhere.
    - **Where to look**: `in:folder` (the default), `in:mailbox` (every folder of this
      mailbox) or `in:all` (every mailbox), or "Search in" in the Advanced form. The server is
      searched the same way (a folder, the whole mailbox, or each mailbox in turn). Results
      from several folders can be read, flagged, categorized, moved and deleted as usual; a
      move or delete takes messages from one mailbox at a time.
    - **Bcc**: Exchange only reports the Bcc list of mail you sent. `bcc:alice` finds your
      sent mail she was Bcc'd on; `bcc:me` on mail you received means you're in neither To nor
      Cc, which is what a Bcc looks like (a mailing list you belong to looks the same).
    - The server understands from/to/cc/bcc/subject/body, dates, attachments and importance;
      exclusions, categories, read/flagged state and `bcc:me` are checked on the stored copy of
      each hit. The server matches a quoted phrase as its words, so it may return a few extra
      hits; header terms (`from:`, `subject:` ...) are always checked locally.
- **Reading pane** (View > Reading pane): Right, Bottom or Off. On the right the list switches to
  compact two-line rows with a Sort button. The pane shows a header (subject, sender, To/Cc,
  date) above the body. Mail shown there is marked read, immediately or after a delay
  (Preferences > Mail), or not at all. With the pane off, selecting doesn't mark anything read.
- **Categories** (Edit > Categories…): your Outlook colour categories, shared by mail, meetings
  and tasks. Add, recolour (the 25 Outlook colours), rename and delete them there. Right-click
  mail > Categorize (or the Message menu) ticks a category on or off for the selected messages;
  they show as coloured tags in the list, are searched by the quick filter, and are sent to the
  server like read/flag changes (offline too). Tasks have the same in their right-click menu, and
  the event and task editors pick from them; meetings are coloured by their first category.
  Outlook can't rename a category, so a rename makes the new one, moves the mail, meetings and
  tasks WaddleMail has downloaded into it and removes the old one. Changing the list asks for
  the `MailboxSettings.ReadWrite` permission the first time (the browser's consent page).
- **Double-click** (or Enter) opens a message in its own window and marks it read; Esc closes it.
- Read/flag changes show at once and are queued locally, then sent to the server (also when
  offline: they go out on the next successful sync). If the server refuses one, for example in a
  shared mailbox you can only read, it is undone locally.
- Window size, pane layout and splitter positions are remembered.
- **Writing mail** (New Mail, Reply Ctrl+R, Reply all Ctrl+Shift+R, Forward Ctrl+F, in the
  main window and in a message's own window) opens a compose window:
  - From (with several accounts), To, Cc and Bcc (shown on demand; a reply all shows Cc when
    it has some), Subject, all completing names like the contacts. The list puts names or
    addresses that start with what you typed first, and within them the people you write to
    most (what you sent, replies counting double); **Tab** fills in the highlighted one, or the
    first.
  - A WYSIWYG body on a white page: font, size, bold/italic/underline/strikethrough, colour,
    highlight, bullets and numbering, indent, alignment, link (Ctrl+K), clear formatting.
    Web addresses typed or pasted (http://, https://, www.) become links when the word ends.
    **Plain text** switches the message to text only (formatting is dropped).
  - **Pictures in the body**: Insert picture on the formatting bar, paste one (a screenshot,
    say), or drop picture files on the body (other files dropped there are attached).
    Pictures wider than 640 px go in at that width; up to 10 MB each. Click a picture to
    select it (Delete removes it), then drag a corner handle to resize it, keeping its
    proportions (one undo puts a whole drag back); right-click it for **Picture size**:
    original, three quarters, half, quarter, fit the page, or a width you type. They're sent as inline
    attachments the body links to, as Outlook does; a quoted message's pictures go along
    with a reply or forward. Signatures can have pictures too.
  - Replies and forwards: RE:/FW: subjects (no stacking), reply all leaves you out, and the
    body starts with the cursor at the top, then your signature, then a line and Outlook's
    From / Sent / To / Cc / Subject block over the original.
  - **Signatures**, one per account (Preferences > Signatures, rich text), added
    automatically to new messages and/or replies and forwards; **Insert signature** adds it
    just above the quoted text (or at the end of a new message).
  - **Attachments**: Attach (Ctrl+Shift+A) or drop files anywhere on the window (dropping on
    the body attaches rather than pasting the path); **drag messages from the message list**
    into the window to attach them as `.eml` files, as in Outlook (the list keeps them); the strip under the subject shows each
    with its size, Delete or × takes one out, and the total is shown. A forward lists the
    original's attachments so you can leave some out. Files up to 150 MB each (Graph's
    limit: under 3 MB in one request, larger ones through an upload session in pieces under
    4 MB); a total over 35 MB asks first, as most servers refuse bigger messages. Mail with
    attachments goes out as a draft (create, attach, send); a saved draft keeps them, and
    later saves or the send only upload or remove the differences.
  - Send (Ctrl+Enter). New mail without attachments is sent directly; replies and forwards go through Exchange's
    reply/forward draft, so they stay in the conversation and a forward keeps the original's
    attachments. Save draft (Ctrl+S) keeps it in Drafts; closing an unsent message asks (only when
    something would be lost). Double-click (or Enter on) a message in Drafts to go on writing
    it: it is read from the server, so changes made in another client show, and Save draft or
    Send updates that same draft. A draft's text is never kept from before a change: one edited
    or sent from Outlook on the web shows as it is now.
  - **Outbox**: when the server can't be reached (offline, timing out, busy), the message
    waits in the Outbox, with copies of its files, and the window closes. The account's
    Outbox folder counts and lists it (the reader shows it as it will go out); it goes out
    after the next successful sync, or on Send/Receive (F5). Each try carries on where the
    last stopped (same draft, files not uploaded twice). A message the server refuses (an
    address it won't take) stays there, you're told, and it isn't retried by itself: open it
    (double-click) to fix it, which takes it out of the Outbox, or delete it. A refusal while
    you're sending is shown straight away, with the window kept open.
  - Never twice: sending uses a fresh connection (a request written into one that died with
    the network could still reach the server later) and isn't repeated after a server error.
    Each message carries a hidden mark; a retry first looks for it in Sent Items and stops if
    it's there. After a send that may have got through (the answer timed out or the
    connection broke mid-way), the retry waits two minutes so the first copy can show up.
  - Preferences > Compose: write new mail in HTML or plain text; default font, size and
    colour (a font that isn't installed, such as Calibri on Linux, is shown as its stand-in
    but mail keeps naming it).
- **Meeting invitations**: a message that invites you to a meeting shows a card above its text
  with the time, place, who invited you and your answer, and **Accept**, **Tentative** and
  **Decline** buttons (the organizer is told; the meeting appears on, or leaves, your
  calendar). You can change your answer later. An update to a meeting says what changed
  (the time or place it had before); a cancelled meeting says so. Not shown for shared
  mailboxes or meetings you organized. In the message list, the first column shows an
  envelope for mail and a calendar for meeting messages, heavy and blue while unread, light
  once read (compact rows put the calendar where the unread dot goes).
- **Calendar** (the rail, or Ctrl+2):
  - Day, Work week, Week and Month views; Today and back/forward; a mini month and your
    calendars (tick to show/hide) on the left; the selected event's details on the right.
    With several accounts the calendars are grouped under each account, whose box shows or
    hides all of its calendars at once (so each tenant's calendar can be seen on its own).
    New events go to a calendar you're showing.
  - Events are coloured by their first category (your Outlook categories and colours), else
    by their calendar. The bar on an event's left shows its Show as, as Outlook draws it:
    solid Busy, hatched Tentative, purple Out of office, dotted Working elsewhere, outline
    Free. All-day events run across the top; a red line marks the time now.
  - Drag across empty time to pick a period, then double-click or Enter (or New event) to
    make an event there; double-click the all-day strip or a month cell for an all-day one.
    Double-click an event to edit it; Delete removes it.
  - Event editor: title, attendees (required and optional, completed like To), location,
    start/end or All day, **Teams meeting** (Graph creates it and its join link; offered when
    your account can), **Show as** (Free, Working elsewhere, Tentative, Busy, Out of office),
    categories, reminder, calendar, private, **attachments** (an existing event's are
    listed, so you can add or remove), and **notes** with the same formatting bar as mail:
    pictures can be inserted, pasted, dropped and resized there too (saved as inline
    attachments, shown again when the event is opened). With attendees it is a meeting: Save
    becomes Send and Exchange sends the invitations; changes send updates. Attachments and
    pictures go on first, so the invitation or update carries them: a new meeting is created,
    given its files, then its attendees are invited.
  - **Rooms**: the Rooms… button beside Location lists the organization's rooms (by room list
    or all), with seats, building and floor, equipment, and whether each is free at the
    meeting's time; filter by words and size, or show only the free ones, pick one or more and
    Book. A room is invited as a resource (it accepts or declines like a person), is put in the
    Location, shows in the Scheduling grid, and is kept when the event is opened again.
    Needs the `Place.Read.All` permission, asked for the first time you open the list (work
    and school accounts only).
  - **Scheduling**: everyone's free/busy for the day (getSchedule) in a grid next to the
    meeting; click a time to move the meeting there, or **Find next free time** for the
    first slot (weekdays 8:00-18:00) all attendees are free, optionally avoiding tentative.
  - Invitations show Accept / Tentative / Decline (the organizer is told) and **Join Teams**.
    Deleting a meeting you organised cancels it for the attendees.
  - **Repeating events**: Repeat offers Outlook's choices for the event's date (daily, every
    weekday, weekly on that day, monthly on that date or on its Nth weekday, yearly) and
    **Custom…**: every N days / weeks (choose the weekdays) / months / years, ending never,
    on a date or after a number of times. Opening or deleting a repeating event asks "just
    this one, or the whole series?"; the series editor can change or stop the pattern.
  - Times are sent in your own time zone (by its Windows name, e.g. Central Standard Time),
    so a weekly 9:00 meeting stays at 9:00 across daylight saving changes.
  - **Reminders**: a window that stays on top lists what is due (soonest first, "in 10
    min"), with Join Teams, Open item, Dismiss, Dismiss all and Snooze (5 minutes to a day),
    plus a desktop notification (alarm sound, stays until dealt with). Dismiss and snooze are
    sent to Exchange too, so Outlook elsewhere agrees. The coming week is kept cached, so
    reminders also work offline. Preferences > General can turn them off.
  - The period shown is fetched when you go to it, and refreshed every 5 minutes.
- **Tasks** (the rail, or Ctrl+4): your **Microsoft To Do** lists and tasks, the same ones
  Outlook and the To Do app show, laid out like Outlook 2010's To-Do List.
  - Lists on the left with how many tasks are open (and overdue), "To-Do List" for all of
    them; mail flagged in Outlook appears in To Do's **Flagged email** list. Tasks are grouped
    Overdue, Today, Tomorrow, This week, Next week, Later, No date (Completed when shown).
    **Overdue tasks are red**, and the rail shows how many there are. Search, Show completed.
  - Type a task in the box at the top and press Enter: it's added due today. Tick one to
    complete it. Right-click: Follow up (Today, Tomorrow, This week, Next week, No date),
    Mark complete, Open email, Delete (Del). Double-click or Enter opens it. A repeating task
    has a repeat icon by its due date; completing it makes To Do create the next one, which
    is fetched straight away.
  - The task editor (New > Task, Ctrl+Shift+T): subject, list (moving it to another list
    works), start and due dates (with the Follow up dates), **Repeat** (as for events: Daily,
    Every weekday, Weekly, Monthly, Yearly on the due date, or Custom…; it repeats from the
    due date, so choosing one without a due date makes it due today), status (Not started, In progress,
    Waiting on someone else, Deferred, Completed), priority, **reminder** (8:00 on the due
    date by default), categories, notes.
  - **Create task from message** (Message menu, right-click, the message window's Task
    button): the subject, the message's text as notes, due today, and a link back to the
    email; the task's Open email shows it here (or in Outlook on the web if it isn't kept
    here). Flagged-email tasks open their email the same way.
  - **Reminders** show in the reminder window with events (Snooze moves the reminder on in To
    Do, Dismiss turns it off), with one notification when they go off. Once a day (after 8:00)
    a notification says how many tasks are overdue and due today, if any.
  - Kept in step with delta queries every 10 minutes (and when you click refresh); changes
    show at once and go to the server, and are put back if it refuses.
- **Contacts** (the rail, or Ctrl+3; Ctrl+1 is Mail):
  - Sources: all personal contacts and each contact folder, **contact groups**, the
    **organization directory**, and **recent recipients** (people you send to, from Sent
    Items, and people whose mail you replied to; most used first).
  - With several accounts, **Contacts from** above the sources picks whose: one account's
    contacts, groups, directory (its organization) and recipients, or All accounts. The choice
    is remembered; new contacts and groups go to that account. Name completion when writing
    mail still offers everyone.
  - Search by name, address, company, title or department; a details card with avatar,
    addresses (click to write), phones and notes; "Email everyone in this group".
  - Personal contacts can be created, edited and deleted: names, up to three addresses,
    company/title/department, phones, work and home postal addresses, nickname, birthday,
    website, notes and a **photo** (any image; scaled down and saved as JPEG). Directory
    people and recent recipients can be added to your contacts.
  - **Contact groups** can be created, renamed, annotated and deleted, and members added or
    removed in the group editor (typing completes names like the To field). "Add to group"
    adds whoever is selected in any list, or starts a new group with them. Your contacts join
    a group as contacts, directory people as mailboxes, other addresses as plain addresses (if
    the server refuses a typed member, everyone in that batch is added as plain addresses).
  - **Photos** of your contacts and directory people show in the details card. Each is
    downloaded the first time that person is shown and then kept; people without one are
    checked again after a week.
  - Refreshed at start-up, hourly and with Refresh. A source that can't be loaded (no
    directory for personal Microsoft accounts; contact groups if the preview API is missing)
    is named in a note instead of breaking the rest.
  - **Autocomplete** in To and Cc of a new message: any part of a name, address or company;
    people you write to most come first, then contacts, groups (choosing one inserts all its
    members) and the directory.
  - Contact groups come from Microsoft Graph's **beta** `distributionLists` API (added in
    2026; there was no Graph API for them before, and EWS is being retired), so they may
    change or break without notice.
- **Status indicator** (bottom right): a dot for the connection (green: the server answered the
  last request; red: it couldn't be reached; amber: connecting or sign-in needed), what is
  running now with a spinner ("Syncing with server…", "Sending changes…", "Searching
  server…", ...), and otherwise "Up to date · 14:32" or "Offline · 3 changes waiting". Hover
  for details; click to sync now. The connection state comes from the requests themselves
  (`graph.status_hook`), not from a separate check.
- **Desktop integration**
  - App icon (the courier penguin, `waddlemail/resources/`) for the window, task manager and
    application menu; a splash screen while starting (Preferences > General to turn it off).
  - **Help > Add to application menu** (or `waddlemail --install-desktop`) puts a launcher and
    the icons in `~/.local/share` for this user; Help > Remove from application menu (or
    `--uninstall-desktop`) takes them out. The launcher remembers the `WADDLEMAIL_CLIENT_ID` /
    `WADDLEMAIL_TENANT` you started with, since a menu launch has no shell environment.
  - **Notifications** for new mail in each signed-in account's Inbox (not shared mailboxes):
    one per message, or a summary when several arrive together; mail older than a day (a
    catch-up after being offline) is left out, as is mail in the Inbox you're looking at.
    Clicking one opens the message. On Linux they go through the freedesktop notification
    service (KDE, GNOME, ...) with the app icon, a sound and, on KDE, the mailbox name; on
    Windows/macOS through the tray icon. Every account's Inbox is checked on each sync.
  - **Tray icon**: the penguin, light on a dark theme and dark on a light one (it changes
    when you switch theme; Preferences > General > Tray icon can force light or dark, or hand
    the choice to the desktop's icon theme), with a red dot while there is unread
    Inbox mail; left-click shows or hides the window; menu: Open, Check for new mail, Quit.
    Optionally keep running in the tray when the window is closed (Preferences > General).
  - **Unread badge** on the task manager icon (KDE Plasma, and docks that support the Unity
    LauncherEntry API).
- **Hybrid reader**: headers and previews are synced; a message body is fetched from the server the
  first time you open it, then cached (LRU). Nothing has to be downloaded up front.
- Sandboxed reader: JavaScript off, HTML sanitized (nh3), a Content-Security-Policy blocks remote
  images unless enabled, links open in your default browser.
- Menus: **File** (New > Mail message / Event, Send/Receive F5, Quit), **Edit** (Cut, Copy, Paste,
  Select all, Preferences), **View** (Load remote images for this session, folder pane), **Help**
  (About, shows the version).
- Toolbar: **New** follows the page you're on (New Mail, New Event, New Contact); its arrow
  offers Mail message (Ctrl+N), Event (Ctrl+Shift+E), Contact (Ctrl+Shift+C) and Folder from
  anywhere.
  The toolbar also has **Send/Receive**, **Cut / Copy /
  Paste**, and Reply / Reply all / Forward / Delete.
  Toolbar and menus share the same actions. Cut/Copy/Paste act on whichever field has focus (the
  reader is read-only, so Copy/Select all work there and Cut/Paste enable once compose is a window
  of its own). Icons are bundled [Lucide](https://lucide.dev) SVGs (ISC licence, copy in
  `waddlemail/ui/icons/LICENSE-lucide.txt`), tinted to your theme's text colour at startup, so they
  work in light and dark themes (restart after switching theme). A missing icon falls back to text.
  To add one, copy `<name>.svg` from the `lucide-static` npm package (or
  `https://api.iconify.design/lucide/<name>.svg`) into `waddlemail/ui/icons/` and pass its name
  to `_themed(...)` in `ui/main_window.py`.
- **Preferences** (Edit > Preferences, Ctrl+,), saved to `~/.config/WaddleMail/WaddleMail.conf`:
  - Load remote images by default
  - Check for new mail every N minutes
  - Keep mail locally for N days/months/all (sync window). Making it longer downloads the
    extra mail on the next sync. Older mail stays on the server: when a folder has more there
    than here, a bar under the message list offers **Download older mail** (500 at a time).
    Mail fetched that way (and server-search hits) isn't kept up to date by sync, but isn't
    thrown away by it either.
  - Show in message list: last N days/months/all. Mail is downloaded for the longer of the
    two periods (headers only; message text comes when you open a message), so "all" really
    shows everything; a shorter period only hides older mail (nothing is deleted). Folders
    have no size cap in the list.
  - Data location (applies after restart; existing data is not moved)
  - Body cache size limit, discard cached bodies not opened for N days/months, Clear cache button

## Not yet

Emptying Junk
Email, moving or copying between mailboxes. Conversations only group messages within the current
folder (your replies in Sent Items are not pulled in, as Outlook does).

## Register the app (one time)

In the Entra admin center (entra.microsoft.com) > App registrations > New registration:

1. Supported account types: *Accounts in any organizational directory and personal Microsoft
   accounts* (or single tenant if it is only for your organization).
2. Redirect URI: platform **Mobile and desktop applications**, value `http://localhost`.
3. Under **Authentication**, set "Allow public client flows" to **Yes**.
4. **API permissions** > Microsoft Graph > Delegated: `Mail.ReadWrite` (mark read, flag, move),
   `Mail.ReadWrite.Shared` (shared mailboxes and folders), `Mail.Send` (sending), `Contacts.ReadWrite` (contacts and
   contact groups), `User.ReadBasic.All` (the organization directory), `Calendars.ReadWrite`
   (calendar, meetings, free/busy), `MailboxSettings.Read` (your categories and colours) and
   `Tasks.ReadWrite` (Microsoft To Do); two more are asked for only when used (add them to the
   registration too): `MailboxSettings.ReadWrite` (changing categories) and `Place.Read.All`
   (listing rooms);
   none needs admin consent. Existing users are asked to consent once more after upgrading. Sending and events will
   need `Mail.Send` and `Calendars.ReadWrite` (add them to `SCOPES` in `config.py` as well). In your
   own tenant you can click "Grant admin consent" so users never see a prompt.
5. Copy the **Application (client) ID**.

## Run

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
# optional: use your own Entra app registration instead of the built-in one
#   export WADDLEMAIL_CLIENT_ID=<your client id> WADDLEMAIL_TENANT=<tenant id>
waddlemail            # or: python -m waddlemail   or: python run.py
```

Do not run `waddlemail/__main__.py` directly as a script: it uses package-relative imports. In
PyCharm use a run configuration with **Module name** `waddlemail`, or use **Script path** `run.py`;
you can set `WADDLEMAIL_CLIENT_ID` under Environment variables to use your own app registration.

To get WaddleMail in your application menu (Linux), run `waddlemail --install-desktop` once
(or use Help > Add to application menu). GNOME shows tray icons only with the AppIndicator
extension; notifications work without it.

The first launch asks for your account (a short wizard), then opens your browser to sign in.
Mail data lives in `~/.local/share/waddlemail/`
unless you change the data location in Preferences.

## Tests

```bash
pytest                                   # sync, cache, Graph client, renderer, settings (no network)
QT_QPA_PLATFORM=offscreen QTWEBENGINE_CHROMIUM_FLAGS="--no-sandbox --disable-gpu" python tests/smoke_ui.py
```

## Layout

```
run.py                     launcher for IDEs
waddlemail/__init__.py     __version__ (single source; pyproject reads it)
waddlemail/auth.py         MSAL sign-in (several accounts) + token persistence
waddlemail/mailboxes.py    own + shared mailboxes; one Graph client/sync/body service per mailbox
waddlemail/graph.py        Graph client: paging, 429/503 retry, delta, bodies (ImmutableId ids)
waddlemail/store.py        SQLite: folders, messages, body cache (LRU), delta cursors
waddlemail/sync.py         Delta sync; first sync only pulls the last N days
waddlemail/bodies.py       Cache-first body access (the hybrid mode)
waddlemail/text.py         plain text from HTML bodies, for the full-text index
waddlemail/desktop.py      app icon paths; launcher + icon install for the application menu
waddlemail/notify.py       desktop notifications and the task manager unread badge
waddlemail/contacts.py     contacts/directory/contact group sync, To/Cc suggestions
waddlemail/tasks.py        Microsoft To Do: lists and tasks, due groups, follow-up dates, sync
waddlemail/calendars.py    calendars, events, categories, free/busy, layout and free-time search
waddlemail/invites.py      meeting invitations in the mailbox: reading them, your answer
waddlemail/rooms.py        meeting rooms: parsing, filtering, availability
waddlemail/categories.py   colour categories: Outlook's presets, names, rules
waddlemail/compose.py      replies: recipients, subjects, quoted header; the message to send
waddlemail/outbox.py       sending (directly or through a draft), and the Outbox
waddlemail/attachments.py  attachments being written (reconcile an item's with the list); safe names to save
waddlemail/inline.py       pictures in bodies: cid: links to data: URIs and back
waddlemail/resources/      app icon (SVG + PNG sizes), tray icons, launcher template
waddlemail/settings.py     Preferences (QSettings) and their defaults
waddlemail/ui/             main window + menus/toolbar, preferences, new mail/event dialogs, safe rendering
waddlemail/ui/folder_pane.py  folder tree: mailbox headings, folder order, icons, unread counts
waddlemail/query.py        the search language: parsing, Graph KQL
waddlemail/ui/search_form.py  the Advanced search form
waddlemail/ui/message_list.py  message model/view (columns, sorting, compact rows), quick filter bar
waddlemail/ui/message_view.py  message header + sandboxed body; the separate message window
waddlemail/ui/folder_picker.py  "choose a folder" dialog for Move/Copy to folder and Move folder
waddlemail/ui/dnd.py       drag-and-drop data format and drag image
waddlemail/ui/splash.py    splash screen
waddlemail/ui/tray.py      system tray icon
waddlemail/ui/status_indicator.py  connection dot and activity in the status bar
waddlemail/ui/calendar_view.py  the Calendar page: day/week/month views and event details
waddlemail/ui/event_editor.py  the event/meeting editor and the scheduling assistant
waddlemail/ui/recurrence_dialog.py  the Repeat choice and the custom repeat pattern
waddlemail/ui/account_setup.py  the account type/address form, Add account and the welcome wizard
waddlemail/ui/reminders.py  reminders window and the service that raises it
waddlemail/ui/compose_window.py  the compose window (new, reply, forward)
waddlemail/ui/rich_editor.py  WYSIWYG editor with formatting bar (mail and signatures)
waddlemail/ui/attachment_bar.py  the attachments strip (compose window, event editor)
waddlemail/ui/contacts_view.py  the Contacts page
waddlemail/ui/tasks_view.py  the Tasks page (To-Do List)
waddlemail/ui/task_editor.py  the task editor
waddlemail/ui/contact_dialogs.py  contact editor (with photo), contact group editor, avatars
waddlemail/ui/recipients.py  To/Cc field with name completion (ranked; Tab fills in)
waddlemail/ui/room_picker.py  the "Book a room" dialog
waddlemail/ui/category_dialog.py  the Categories dialog
waddlemail/ui/iconset.py   loads and tints the bundled Lucide SVGs (icons/)
```

## Design notes

- The UI never calls Graph directly: it reads the store and starts background workers.
- A shared mailbox goes through the signed-in account's token with Graph rooted at
  `/users/{address}` instead of `/me`. Graph can't list which mailboxes you have access to, so
  they are added by address (Outlook's automapping uses Exchange Autodiscover, not Graph).
- Delta cursors are saved only after all pages are applied, so an interrupted sync replays safely.
- A 410 (expired cursor) triggers a full resync that prunes messages deleted server-side.
- Immutable IDs: moving a message between folders keeps its id, so cached bodies stay valid, and a
  "removed" notice from the old folder cannot delete a message already re-homed in the new one.
- Delta updates merge field by field, so a partial update never blanks a subject or sender.
- Replied/forwarded state is the MAPI property `PidTagLastVerbExecuted` (0x1081; 102 replied,
  103 replied to all, 104 forwarded) and size is `PidTagMessageSize` (0x0E08). Exchange's delta
  query accepts `$expand` for extended properties but returns nothing for it, and the filter in
  that `$expand` takes only `id eq` (one property per request). So: the replied/forwarded marks
  are back-filled once per folder (and after a full re-download) with Graph's documented
  property filter, one small query per kind of mark that returns only the marked messages;
  after that, messages a sync reports as changed (replying in Outlook changes the original)
  are looked up with a single-message `$expand`, 20 per `$batch`. Sizes come from the folder's
  message list, ids and sizes only, 500 a page, while any are missing. Replies and forwards
  sent from WaddleMail mark the original at once. None of this can fail a sync; if Exchange
  refuses it, the status bar says so.
- A queued read/flag change wins over an older value arriving in a delta page, so the list
  never flickers back to unread while the change is on its way.
- Search: the filter box's text is parsed by `query.py` (terms, dates, flags, scope);
  `Store.list_messages` turns it into SQL (header terms are always local; plain words and
  `body:` may be satisfied by server hits). `bccRecipients` is stored (`bcc_recipients`), so
  the update that added it re-downloads headers once. `body_fts` is an FTS5 table keyed by the `bodies` rowid. `put_body` adds the text and
  a trigger removes it when a body is evicted, so the index never outgrows the cache. Bodies
  cached before the index existed are indexed once on upgrade.
