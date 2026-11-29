# Changelog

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
