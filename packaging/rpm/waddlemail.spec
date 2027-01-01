Name:           waddlemail
Version:        1.5.0
Release:        1%{?dist}
Summary:        Linux mail client for Microsoft 365

License:        MIT
URL:            https://github.com/jguy1987/WaddleMail
Source0:        WaddleMail-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  python3-devel
BuildRequires:  pyproject-rpm-macros
BuildRequires:  desktop-file-utils
Requires:       hicolor-icon-theme
Recommends:     hunspell-en-US

%description
WaddleMail is a mail, calendar, contacts and tasks client for Microsoft 365 and
Outlook.com built on Microsoft Graph. It supports several accounts and shared
mailboxes, favorites, folder management, an outbox, and desktop notifications.

%prep
%autosetup -n WaddleMail-%{version}

%generate_buildrequires
%pyproject_buildrequires

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files waddlemail
packaging/install-data.sh %{buildroot}

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/waddlemail.desktop
%pyproject_check_import -e 'waddlemail.ui*' -e 'waddlemail.__main__'

%files -f %{pyproject_files}
%license LICENSE
%doc README.md
%{_bindir}/waddlemail
%{_datadir}/applications/waddlemail.desktop
%{_datadir}/icons/hicolor/*/apps/waddlemail*

%changelog
* Thu Dec 31 2026 John Mish <jmish1987@gmail.com> - 1.5.0-1
- A new look: rounded corners and soft glass-like panels throughout (toolbar, lists, tabs, menus, buttons, fields, scroll bars)
- Light and dark themes: Preferences > General > Theme, either of the two or Match the system (it follows the desktop live); it changes at once
- The empty reading pane follows the theme; message bodies stay on white, as the senders wrote them
- View > List density: Compact (as before), Spaced (more room round each row) or Informative (the start of each message under its subject)
- Delay sending: Preferences > General > Delay sending keeps each message in the Outbox for 5 to 60 seconds, with a countdown and Undo in the status bar, before it goes out
- Send later: a toolbar button in the message window picks a date and time; the server holds the message and sends it then, even with WaddleMail closed (it shows in the Outbox folder until it goes; delete it there to cancel)
- Messages waiting for a send time (Send later) are marked in the list: a clock icon and "[Scheduled Fri 8:00 AM]" before the subject, in the Outbox while WaddleMail holds them and once the server does
- In the dark theme the message editor is dark too, and still sends as it did: black text on the recipient's background (your default colour); black text and white backgrounds in quoted replies, signatures and pasted text are handled the same way
- The dark theme has a deep navy to indigo to black-purple gradient, with blue-violet glass panels and accents
- Spell checking in the message window: misspelled words are underlined as you type, right-click for corrections, Add to dictionary or Ignore; Preferences > Compose picks the dictionary (uses the system's Hunspell dictionaries through pyenchant)
- One more blank line between where you start writing and the signature
- Remind me: Message > Remind me… (Ctrl+Alt+R) brings a message back up at a time you pick, in the reminders window with Dismiss and Snooze; messages with a reminder show a bell in the list
- Undo for moves and deletes: an Undo button in the status bar for a few seconds (Ctrl+Z in the message list)
- Asks before sending a message that mentions an attachment ("see attached") with nothing attached (Preferences > Compose turns it off)
- Switching the theme recolours the icons and lists at once; no restart
- Accent colour: Preferences > General > Accent colour (blue, violet, teal, green, orange, rose) for selection, buttons and links, in both themes, changing at once
- Fixed: a message taken out of the Outbox to edit was lost if its window was closed; it now asks, and can put it back
- A log file (waddlemail.log in the data folder), and a scheduled message reports where the server put it

* Mon Dec 28 2026 John Mish <jmish1987@gmail.com> - 1.3.1-1
- Fixed: a sign-in that no longer works (expired or revoked) used to open a browser page from a background thread and hold every other request behind it, so message windows sat on "Loading…" for as long as that page was open; background requests now fail at once and the status indicator says "Sign-in needed"
- Click the status indicator when it says so to sign in again; nothing opens a browser page by itself, and a sign-in page that isn't finished in 5 minutes is given up on

* Mon Dec 28 2026 John Mish <jmish1987@gmail.com> - 1.3.0-1
- Search operators in the quick filter: from:, to:, cc:, bcc:, subject:, body:, category:, after:, before:, on:, has:attachment, is:unread/read/flagged, importance:; quote values, - excludes, me is you
- Advanced button next to the filter box: a form that reads and writes the same operator text
- Search a folder, a whole mailbox (in:mailbox) or every mailbox (in:all), locally and on the server; results from several folders can be read, flagged, moved and deleted
- Bcc recipients are stored (mail you sent); bcc:me on received mail means you were in neither To nor Cc. The first start re-downloads message headers once

* Sun Dec 27 2026 John Mish <jmish1987@gmail.com> - 1.2.1-1
- Fixed: a message could show twice in a folder when the server reported it under both kinds of id; they are merged as they arrive, and copies already stored are cleaned up on first start
- Sending no longer holds the window: a send still going after a couple of seconds waits in the Outbox while it finishes (a refusal stays there with the reason)
- Sending has threads of its own, so it doesn't queue behind syncing; each step of a send is timed in the log
- A draft's attachments are listed once, not twice, when it is sent

* Fri Dec 18 2026 John Mish <jmish1987@gmail.com> - 1.2.0-1
- Open .eml and .msg files: File > Open message file… (Ctrl+O), from the command line, or from the file manager; a second start hands its files to the running WaddleMail
- Attached .eml and .msg messages open in a window of their own
- Reply, Reply all and Forward work on a message opened from a file or an attachment
- Drag messages from the message list into a new message to attach them as .eml files

* Thu Dec 03 2026 John Mish <jmish1987@gmail.com> - 1.1.0-1
- Tab completes the address being typed in To, Cc and Bcc; the list is ranked, best match and most contacted first
- Rooms: book a meeting room from the event editor (seats, building, equipment, free at that time)
- Colour categories on mail, meetings and tasks: add, recolour, rename and delete them (Edit > Categories)
- The view starts on the top favorite
- Web addresses become links as you type or paste them
- Fixed: a long conversation whose pictures repeat in every reply no longer shows a blank message
- Fixed: turning bold (or italic, underline) off after typing no longer changes the word just typed
* Thu Nov 19 2026 John Mish <jmish1987@gmail.com> - 1.0.3-1
- A draft opens for editing (double-click or Enter in Drafts); saving or sending updates it (#4)
- A draft changed or sent from another client no longer shows its old text (#5)

* Tue Nov 17 2026 John Mish <jmish1987@gmail.com> - 1.0.2-1
- Forwarded messages keep their attachments (#1)
- Meeting invitations can be accepted, tentatively accepted or declined from the message (#2)
- A meeting update says what changed; meeting messages have a calendar icon in the list
- The tray icon is light on a dark theme and dark on a light one
- The status bar says how far a long first sync has got instead of only "Connecting…"

* Mon Nov 16 2026 John Mish <jmish1987@gmail.com> - 1.0.1-1
- Web addresses in messages you read or send become links
- Choosing a contact in To/Cc no longer inserts it twice
- Task lists show the account's address instead of its internal id

* Mon Nov 16 2026 John Mish <jmish1987@gmail.com> - 1.0.0-1
- First stable release
