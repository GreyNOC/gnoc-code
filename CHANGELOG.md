# Changelog

## 0.5.1, 2026-12-03

Releases are signed twice.

- **A post-quantum signature beside the Ed25519 one.** Every gnoc code and gnoc chat release now also carries
  `manifest-mldsa.sig`, an ML-DSA-65 signature (FIPS 204) over the same manifest. Ed25519 can be forged by a large
  quantum computer and ML-DSA cannot, so forging a release now needs both broken.
- The first run takes a gnoc chat download only when both signatures check. A download address that serves a
  release without the second signature is refused with "not signed with both GreyNOC release keys".
- `release.py verify` refuses a folder whose `manifest-mldsa.sig` is missing or wrong.
- The ML-DSA code is plain Python (`gnoccode/mldsa.py`), with no new dependency, and is held to two other
  implementations byte for byte.

## 0.5.0, 2026-12-01

The coding-window pass: review gnoc's changes hunk by hunk and commit them, watch the answer as it is written, find
any session, and see what a session costs in tokens.

- **Review changes.** The Changes tab opens a review of every changed file in the session's folder, hunk by hunk.
  Keep stages a hunk for the next commit, Undo puts it back as it was, Unkeep takes a kept hunk back out; whole
  files can be kept, undone or unkept too, and a new file git does not track is deleted by Undo after a
  confirmation. Commit commits what you kept with your message (or everything, with one tick) and never pushes.
  Files gnoc wrote in this conversation are marked from gnoc chat's own record, and Undo gnoc's last write runs its
  `/undo`, which works without git as well.
- The review runs git with everything a repository's own config could make it run switched off: hooks, content
  filters, diff drivers, the signing program, background maintenance and fetching. Paths must be ones git reports as
  changed, are opened one folder at a time without following a link, and are passed after `--` as literal paths; the
  commit message goes in on stdin. Keep, Undo and Commit work only where the session's folder is the repository's
  top folder (not a folder inside a bigger repository, not one whose `core.worktree` points elsewhere), and wait
  while gnoc is working in the folder. New routes: `GET /api/sessions/<id>/review`, `POST .../review`,
  `POST .../commit`, all behind the same launch cookie, Host, Origin and header checks as every other request.
- **The answer streams.** With gnoc chat 2026.12.01.1 or later the answer appears as the model writes it, in a draft
  that the finished answer replaces. Pieces are batched (about twelve a second), pass through gnoc chat's secret
  redaction over the whole text so far, and hold back the last word until it is complete, so a key split across two
  pieces never shows. Drafts stay in memory and never reach the session's log on disk. An older gnoc chat shows the
  answer at the end, as before.
- **Search, rename and pin.** A search box above the session list looks through every open session's name, folder,
  messages and answers, shows where each matched, and opens the session at that message. The ⋯ beside a session
  renames it or pins it to the top.
- **Usage meter.** The bar under the message box shows the tokens the session has used and a meter of how full the
  context is, from gnoc chat's own `/usage`, refreshed between the model calls of a long turn. The Session tab adds
  the context window's size, cached tokens and a row per model. No cost is shown: gnoc chat reports tokens, not money.
- **Notifications.** Turned on in Settings, a desktop notification says when gnoc is waiting for your yes or no (in
  any open session) or has finished an answer that took 20 seconds or more, while the window is in the background.
- The read-only git plumbing moved from `server.py` to `gnoccode/gitsafe.py`; `server.py` still names it.
- Fixed from 0.4.0: `ruff check` failed (S110 in the model picker), so `ci/check.sh` did not pass; the connection
  banner had an em dash. The README said the window reconnects when the server is back: a restarted server needs
  the launcher again, and the README now says so. It also called the launch link one-time (it lasts as long as the
  server) and named the Windows setup program without its version.

Fixed in the production-readiness pass before release (`ci/PRODUCTION-READINESS.md` has each finding, how it was
reproduced and the test that pins it):

- A `.git` that is a file or a link, or a `.git/commondir`, naming another repository made Keep and Commit write into
  that other repository. Keep, Undo and Commit now need the folder's own `.git` directory; such a folder is shown
  read only.
- An approval reached the window cut at 1500 characters with nothing to say so, which dropped gnoc chat's own
  "TRUNCATED" line: a command padded past that length hid its tail (`; rm -f ...`). The window now takes 20,000
  characters and 400 diff rows, and says when a question was cut.
- Bidi controls and zero-width characters in an approval, a file name, a branch or a diff are drawn as codes
  (`[U+202E]`); a session name drops them.
- An approval moved the keyboard's focus to Allow once, so a Space or Enter typed for the next message answered it
  yes. It no longer takes the focus.
- `/api` reads (the model picker, which starts a worker, the event stream, the review) now refuse another site and
  another local port, as writes already did.
- What a tool's shell left running with `&` (it runs in a session of its own) outlived an archived session and the
  server, even a killed one. The worker is now the subreaper of its tools and ends them as it exits.
- `serve --port N` on a port in use ended in a traceback; a merge conflict could never be kept once resolved; a commit
  message holding half of a character pair answered with a Python error name; HEAD, TRACE and unknown methods got
  an HTML page without the security headers; a new file swapped for a named pipe could hang the review.
- The window said "Retrying" forever once its server was restarted (a new port and link it cannot learn); after 12
  seconds the banner now says to open gnoc code from its launcher. Closing the model picker drops its request.
- `ci/check.sh` built into `dist/`, which `build.py` deletes first: run on a maintainer's machine it destroyed the
  signed release. It now builds into a scratch folder unless `GNOC_CODE_DIST` names one (CI names `dist/`).
- The session index is synced to disk before it replaces the old one. SECURITY.md said Auto-accept edits read the
  first line of the request (it reads the call's real path), and PRIVACY.md said your own messages are redacted
  before they are logged (they are kept as typed; only a key typed into a command is masked). Both corrected.

## 0.4.0, 2026-11-30

The daily-driver pass: the window now chooses models like a GUI, manages its session list, and says
when it has lost the server. QA/QC ran the whole matrix against the real gnoc chat engine: 181
tests, 4 Windows-only skips.

- **A real model picker.** Click the model under the message box to see every model gnoc chat can
  reach on this computer and your connected computers, plus the cloud providers, with the current
  one marked. Choosing a row runs gnoc chat's own `/model`, so the name is validated and the choice
  is the same one the terminal sees. The catalogue is read off the turn thread: a slow or missing
  model server costs the picker a wait, never a frozen message.
- **Archive a session.** The × beside a sidebar session archives it after a confirmation. The
  conversation and its folder stay on disk; the session leaves the list.
- **Connection state.** If the local server goes away, a banner says it is retrying instead of the
  window silently looking idle. It clears when the stream is back.
- The model list marks the current model by gnoc chat's short label (`qwen3:8b` reads `qwen3`), so a
  tagged model is still the highlighted one.
- `README.md` documents all three, and the model table now says the chat asks for 10 minutes, matching
  `gnoc_core/llm.py`.

## 0.3.0, 2026-11-30

A Windows setup program: download one file, double-click, done.

- `gnoc-code-<version>-windows-setup.exe`. It adds gnoc code to the Start menu and to Settings > Apps for your
  Windows user, with no console window and nothing to extract. gnoc code still runs inside WSL (Windows' built-in
  Linux, where gnoc chat runs), and setup does that part for you: it uses the WSL you have, and installs the Linux
  packages gnoc code needs without asking for a Linux password. If WSL or a Linux distribution is missing it asks
  once, lets Windows install it (the one step that needs administrator permission) and carries on by itself the
  next time you sign in after the restart Windows may need. The setup program itself never asks for administrator
  rights.
- The zip installer and the portable zip are unchanged, for people who would rather read the scripts first or
  install nothing.
- CI now runs the setup program on a Windows runner with WSL: it installs, the launcher scripts parse on Windows
  PowerShell 5.1, and Windows reaches the server inside WSL. Not yet run anywhere: the path through a PC with no
  WSL at all (install, restart, resume).
- The setup program is not code-signed, so Windows SmartScreen shows "Windows protected your PC" the first time:
  More info, then Run anyway. Check the download against the signed manifest first.

## 0.2.0, 2026-11-30

The window can now do what gnoc chat's terminal does: commands, plan mode, the model and cloud switches, and a
live view of the model, the context and the plan. A portable Windows package joins the installer.

Commands, plan mode and status:

- Slash commands. Type `/` in the message box for the list. The window runs gnoc chat's own commands through gnoc
  chat's own dispatcher: `/model`, `/claude` and the other cloud providers (`/gpt`, `/gemini`, `/grok`, `/llama`,
  `/mistral`, `/deepseek`, `/kimi`, `/qwen`, `/cloud add`), `/plan`, `/work`, `/deep`, `/goal`, `/tasks`, `/review`,
  `/new`, `/sessions`, `/resume`, `/fork`, `/compact`, `/export`, `/usage`, `/changes`, `/undo`, `/effort`,
  `/reasoning`, `/offline`, `/tools`, `/agents`, `/jobs`, `/bg`, `/mode`, `/init`, `/doctor`, the hunt views and your
  own command files. `/help` lists them.
- The commands that widen what gnoc may do without asking, or that only count when typed at gnoc chat's own
  keyboard, are still refused: `/auto`, `/skipperms`, `/permissions`, `/approve`, `/file`, `/send`, `/schedule`,
  `/skills`, `/plugins`, `/hooks`, `/sandbox`, `/defender`. The list is an allow list, checked by the server and
  again by the session's worker, so a command gnoc code does not know is refused, not passed through.
- An API key typed into a command (`/claude api <key>`) is shown and logged as `••••`. gnoc chat keeps the key
  in `~/.config/gnoc`; the session's event log never holds it.
- Plan first: a button beside the modes. gnoc proposes a plan for each message and waits; the new Plan tab shows
  the plan, its progress and a standing goal, and Work the plan starts it. Plan mode is gnoc chat's own, so a
  plan-mode turn is under the same approvals as any other.
- The bar under the message box shows the model that answers (click it to see or change it) and how full its
  context is. The Session tab adds token counts, effort and offline mode. The server keeps the last status, so a
  window opened later shows it at once.
- Import files: a + link under the message box opens the system's file picker. The files you pick are copied into
  the session's folder (never over a file that is there: a taken name becomes `name (2).ext`), up to 32 MB each,
  and named in your message as `@name`. The upload is checked like every other change (launch cookie, Host,
  Origin) before a byte of the file is read, and is written straight to disk.
- `@path` in a message attaches that file, as in the terminal (never a secrets file), and a live `/goal` picks
  itself back up after your message.

Packages:

- `gnoc-code-<version>-windows-portable.zip`: extract and double-click "gnoc code.cmd". Nothing is installed on
  Windows (no Start menu entry, no registry key, no files outside the folder); gnoc code runs from the folder's
  own `app` folder through WSL. The one launcher script serves both the installed and the portable layout.
- `release.py`: one command builds the packages, signs the manifest with the GreyNOC release key (Ed25519, and an
  OpenSSH signature in the namespace `gnoc-code-release` for checking by hand) and publishes them to the download
  page at chat.grey-noc.com/gnoc-code and to the GitHub release. The passphrase is asked for at a terminal only.
- The launcher is now run in CI under PowerShell 7 with a stand-in wsl.exe: it really starts a server from a
  portable folder with a space in its path, and refuses a folder whose path it could not quote safely.

Fixes:

- A command or a very short turn could finish before the request that sent it returned, which left the window
  saying Working with Send disabled until the next reload.

Found by a review of the 0.1.4 backend, each with a test in `tests/test_qaqc.py`:

- Auto-accept edits could approve a write outside the session folder. It joined the path onto the folder itself,
  while gnoc chat resolves `~`, `home/...` and `tmp/...` its own way and can reach `~/Downloads`: an edit to
  `~/Downloads/other-project/main.py` looked inside the folder and went ahead unasked. The question is now put to
  gnoc chat's own resolver and the answer held to the session folder. It is also decided from the tool call's
  real path, not the text an approval shows: a path holding a line break, or long enough to be cut off in that
  text, could show an inside-the-folder first line for a write somewhere else.
- The Changes view could run a program named by the folder's own git configuration: a content filter
  (`.gitattributes` plus `filter.<name>.clean`) in a folder that arrived with its own `.git`. Filters the
  repository defines are switched off on the command line (a filter whose name cannot be written there stops git
  from being run at all), submodules are not entered, nothing may fetch (a repository marked as a partial clone
  could otherwise run its remote's upload-pack program), and the caller's `GIT_*` environment is not passed on.
- Another user of the same computer could read the launch link from the browser's command line and use the
  server. On Linux the server now asks the kernel who owns each connection and answers only this user's own; a
  connection the kernel does not list as established (a client that sent its request and hung up) is refused.
- Two launches at once started two servers over the same sessions. One server per data folder now (a lock).
- The server's log held the launch link, and logs and the sessions folder could be readable by others under a
  loose umask. The link is no longer logged; logs are owner-only and every folder gnoc code makes is 0700.
- Stop pressed while the model was being started was forgotten, and the turn ran.
- A session could stay "working" for good: when the worker answered before the send returned, when the session
  index could not be written (a full disk ended the session's reader), or when gnoc chat never finished starting
  (it is now stopped after 3 minutes and the session says why).
- Two messages sent at the same moment were both accepted; the idle-worker reaper could stop a worker a message
  had just reached; background processes outlived a worker that exited by itself.
- More than 4,000,000 characters of output in one turn were silently dropped.
- A home folder outside /home (Fedora Silverblue's /var/home), a removable drive under /run/media, and projects a
  few levels into /opt or /srv were refused as system folders.
- A folder whose name is not UTF-8 broke the folder picker; a session whose folder had been deleted, and a few
  malformed requests, dropped the connection instead of answering.
- Changes: a rename showed as two broken rows, a folder with no commit yet showed no branch and no diff, and a
  very large diff was read whole into memory before it was cut.
- Uninstall now honours `GNOC_CODE_HOME`, only stops a process that really is a gnoc code server and waits for it,
  and takes its PATH line back out of your shell's start-up file. The menu entry works from a path with a space.
- The Windows installer no longer takes WSL's "no distributions" sentence for a distribution name, and a second
  launch beside another uses the first one's server instead of saying gnoc code did not start.
- First-run setup refuses a signed gnoc chat release older than the oldest one gnoc code works with.

## 0.1.4, 2026-11-29

New session can make the project folder.

- A name in the New session box makes that folder in your Downloads folder (or opens it if it is there), and an
  empty box makes a new dated one there (gnoc-2026-11-29-1530). On WSL this is the Windows Downloads folder,
  asked of Windows so a moved or OneDrive Downloads folder is found; on Linux, the desktop's Downloads folder.
  GNOC_CODE_DOWNLOADS sets another place.
- A full path that is not there is no longer an error: the window says so and offers Create folder and start.
  Nothing is created until then.
- Browse: a folder picker in the New session dialog. Click a folder to go into it, Use to pick it, New folder here
  to make one where you are. Git repos are marked; Downloads, Home, recent folders and (on Windows) Desktop and
  Documents are one click away. It lists folders only, never files (read-only GET /api/browse).
- The window says what Start will do as you type (read-only GET /api/folder), and offers your recent folders.
- On Windows, a path pasted from Explorer (C:\Users\you\...) works.
- Never created: anything in a system folder (or /home itself, or a whole drive such as /mnt/c), more than four new
  folders at once, or a name Windows cannot hold. Opening /home, /mnt or a whole drive as a project is refused too,
  as gnoc chat refuses /home.

## 0.1.3, 2026-11-29

Checked against the gnoc chat a real PC runs (2026.11.27.1, the release before the one 0.1.2 was tested with): every
end-to-end test passes on both, and a real turn on the PC's own model (a 35B GGUF on gnoc's engine, CUDA) answered.

- gnoc code now runs gnoc chat's own start-up model check before each turn (gnoc_setup.usable, the one gnoc chat's
  terminal runs before its first prompt). That check also starts gnoc's engine when nothing is listening, after a
  reboot or once WSL has stopped. The gateway seam gnoc code uses does not run it, so a turn on a PC whose engine
  had stopped answered "gnoc returned no answer", with `Connection refused` buried in the progress. Now the engine
  is woken, and when no model can answer the turn says why and to run `gnoc setup`.
- Upgrading while gnoc code is running: the installer no longer deletes the version a running server serves from,
  and the next launch replaces a server of another version, but only while it is idle (a turn in progress keeps
  it). /api/health now says whether the server is busy.
- The check that a server is alive ignores http_proxy settings: it only ever talks to 127.0.0.1.

## 0.1.2, 2026-11-29

Fixes opening gnoc code from the Windows Start menu, found by running 0.1.1 on a Windows 11 PC.

- The launcher put the WSL distribution's name in quotes (`-d "Ubuntu"`). wsl.exe keeps the quotes as part of the
  name, found no such distribution and exited at once, so the server never started and Windows said only "gnoc
  code did not start". The name now goes unquoted, after a check that it is a valid distribution name.
- The server now runs under a wsl.exe of its own in a hidden console, so closing some other window can no longer
  stop it, and its output goes to ~/.local/share/gnoc-code/logs/server.log inside WSL.
- Each launch writes launcher-log.txt beside the launcher (%LOCALAPPDATA%\Programs\gnoc-code), with the launch
  token redacted, and an error message now points to it and shows the end of the server's log.

## 0.1.1, 2026-11-29

Fixes the Windows installer, which could close without a word.

- Opened from inside the zip (Explorer copies out only the file you double-click), the installer now says so
  and offers to extract the zip from Downloads or the Desktop and carry on. Its window always stays open at
  the end, and every run writes install-log.txt beside the installer.
- Windows PowerShell 5.1 turned a WSL message on stderr into a fatal error; native commands no longer stop the
  installer or the launcher that way.
- gnoc code now installs into the WSL distribution gnoc chat is in (else Ubuntu, else the first one) and the
  Start menu entry uses that distribution, instead of whichever one is WSL's default (which can be
  docker-desktop).
- First-run setup also finds gnoc chat where its Windows installer puts it (~/.local/share/gnoc-chat/app).

## 0.1.0, 2026-11-29

First release.

- A desktop window for gnoc chat on Linux and on Windows 10 and 11 (through WSL), built from the gnoc code
  design.
- Sessions by project folder, with history kept between runs. Tool calls show as cards, the full terminal
  output of each turn is kept, and answers are rendered as Markdown.
- One-click approvals through gnoc chat's own approval engine. Modes: Ask, and Auto-accept edits inside the
  session folder.
- A Changes view (read-only diff against HEAD) and a Settings view showing your permission rules.
- First-run setup that checks for and installs what is missing, asking first, including gnoc chat's signed
  release.
- Packages: Linux tarball, Debian package and Windows installer, with SHA-256 checksums.
