# gnoc code

gnoc code is the desktop window for [gnoc chat](https://chat.grey-noc.com/gnoc-chat), GreyNOC's AI agent. You
pick a project folder and type what you want done. gnoc reads the code, shows each step it takes, and asks
before it changes anything. Approving an action is one click.

It runs on Linux and on Windows 10 and 11 (through WSL, Windows' built-in Linux). Everything runs on your own
computer. Version: see `VERSION`. Released under the MIT license.

## What you need

- **Linux** with Python 3.10 or newer, or **Windows 10 (2004 or newer) or Windows 11**.
- **gnoc chat** and a model for it. You do not need to install gnoc chat first: gnoc code's first run offers
  to install the current signed release for you.
- A Chromium-family browser (Microsoft Edge, Chrome, Chromium or Brave) gives gnoc code a window of its own.
  Without one it opens in your default browser.

## Install

Download the current release from <https://chat.grey-noc.com/gnoc-code>. Every package there is covered by a
signature from the GreyNOC release key, and the page says how to check one by hand.

### Linux, any distribution: `gnoc-code-<version>-linux.tar.gz`

```bash
tar xzf gnoc-code-*-linux.tar.gz
cd gnoc-code-*/
./install.sh
```

It installs for your user only (`~/.local/share/gnoc-code-app`, the `gnoc-code` command in `~/.local/bin`, an
entry in your apps menu) and needs no root. `GNOC_CODE_INSTALL_DRY_RUN=1 ./install.sh` lists every change it
would make and makes none.

### Debian, Ubuntu, Mint, Pop!_OS, Kali, Parrot: `gnoc-code_<version>_all.deb`

```bash
sudo apt install ./gnoc-code_*_all.deb
```

### Windows 10 and 11: `gnoc-code-<version>-windows-setup.exe`

Download it and double-click it. It installs gnoc code for your Windows user only and adds it to the Start menu
and to Settings > Apps.

- gnoc code runs inside WSL, the Linux that is built into Windows. Setup uses the WSL you have. If there is none,
  it asks once and lets Windows install it with Ubuntu; Windows asks for administrator permission and may need a
  restart, and setup then carries on by itself the next time you sign in.
- Windows may say "Windows protected your PC", because the file is not code-signed yet: choose **More info**,
  then **Run anyway**. Check your download first (below).
- A record of each run is in `%LOCALAPPDATA%\Programs\gnoc-code\setup\install-log.txt`.
- `gnoc-code-<version>-windows-setup.exe /S` installs with no window at all (it does not install WSL in that mode).

### Windows 10 and 11, as a zip of scripts: `gnoc-code-<version>-windows.zip`

The same install, as plain scripts you can read first.

Right-click the zip, choose **Extract All**, open the folder and double-click **Install gnoc code.cmd**. (If you
double-click it inside the zip without extracting, it says so and offers to extract the zip for you.)

- With no WSL yet, it offers to install WSL with Ubuntu. Windows asks for administrator permission. Restart
  when it finishes, open **Ubuntu** from the Start menu once to pick a Linux user name and password, and run
  **Install gnoc code.cmd** again.
- It then installs gnoc code in the WSL distribution gnoc chat is in (else Ubuntu), runs the first-run setup,
  and adds **gnoc code** to the Start menu and to Settings > Apps, for your Windows user only.
- The window stays open at the end so you can read what happened, and each run writes `install-log.txt`
  next to the installer.
- If gnoc code does not open from the Start menu, its message names the launcher's log,
  `%LOCALAPPDATA%\Programs\gnoc-code\launcher-log.txt`. The server's own log is
  `~/.local/share/gnoc-code/logs/server.log` inside WSL.
- Windows may warn that the file came from the internet. The scripts are plain text: open
  `install-windows.ps1` in Notepad to read exactly what it does.

### Windows 10 and 11, portable: `gnoc-code-<version>-windows-portable.zip`

Nothing is installed on Windows: no Start menu entry, no registry key, no files outside the folder. Extract the
zip anywhere (a folder under `C:\Users` works best) and double-click **gnoc code.cmd** in it each time.

- gnoc code runs from the `app` folder inside the extracted folder, through WSL. The portable package does not
  install WSL: if it is missing, the message says how (`wsl --install -d Ubuntu`, restart, open Ubuntu once).
  The installer package above does that for you.
- It needs Python 3.10 or newer inside WSL (Ubuntu 22.04 and newer have it). The first time it opens, the
  first-run setup runs in a window and asks before it installs anything inside WSL.
- It uses the WSL distribution gnoc chat is in (else Ubuntu) and remembers the choice in `distro.txt` in its
  folder. `launcher-log.txt` there records each launch.
- Your sessions are kept inside WSL (`~/.local/share/gnoc-code`), not in the folder. To remove gnoc code, delete
  the folder; `wsl rm -rf ~/.local/share/gnoc-code` deletes the sessions too.
- A folder whose path has a quote, a `$` or a `!` in it is refused with a message:
  move the folder.

### Check your download first

Every release comes with `SHA256SUMS.txt`. On Linux: `sha256sum -c SHA256SUMS.txt --ignore-missing`. On
Windows, in PowerShell: `Get-FileHash .\gnoc-code-*-windows.zip` and compare the result with the file.

## The first run

The first time it starts (or `gnoc-code setup` at any time), gnoc code checks what it needs and installs what is
missing. **It asks before it installs anything.**

1. **Python's venv module and git.** If one is missing, it offers to install it with your system's package
   manager (`apt`, `dnf`, `zypper` or `pacman`), which may ask for your password. It never installs a system
   package without asking. When there is nobody at a terminal to ask, it prints the command instead.
2. **gnoc chat.** If gnoc chat is not installed, it offers to download the current release from the GreyNOC
   download page. Nothing is installed unless the release's manifest carries a valid signature from the
   GreyNOC release key (its public half is built into gnoc code), and the package matches the size and SHA-256
   that the signed manifest gives it. Then gnoc chat's own installer runs.
3. **gnoc chat's Python environment.** It builds it once (about a minute) and checks that gnoc chat loads.
4. **A model.** That is gnoc chat's own setup: if gnoc chat has no model yet, run `gnoc setup` in a terminal.

`gnoc-code doctor` shows what is installed and what is not.

## Using it

- **New session**: pick a project folder. Each session has its own history, so it keeps your place between
  runs. The box takes:
  - **a name**, such as `landing page`: that folder in your Downloads folder, made if it is not there. On Windows
    this is the Downloads folder Explorer shows (asked of Windows, so a Downloads folder moved elsewhere or into
    OneDrive is found), not one inside Linux;
  - **nothing**: a new folder in Downloads named after the time, such as `gnoc-2026-11-29-1530`;
  - **a full path**, such as `~/projects/site` (or `C:\Users\you\projects\site` on Windows): that folder. If it
    is not there, the window says so and the button becomes **Create folder and start**.

  Or press **Browse** to pick a folder: click a folder to go into it, and **Use** (or **Use this folder** for the
  one you are in) to pick it. Git repos are marked. Downloads, Home, your recent folders and, on Windows, your
  Desktop and Documents are one click away, and **New folder here** makes a folder where you are and starts in it.
  The picker lists folders only, never files.

  Under the box the window says what Start will do before you press it. gnoc code never creates a folder inside a system folder (/etc, /usr and the like, /home itself, or a
  whole drive such as /mnt/c), never more than four new folders at a time, and never with a name Windows cannot
  hold (`< > : " / \ | ? *`, or a trailing dot). `GNOC_CODE_DOWNLOADS` sets a different folder for new projects.
- **Sessions** stay in the sidebar. The **⋯** beside one renames it or pins it to the top (pinned sessions have a
  group of their own). The **×** archives it: the conversation and its folder stay on disk, and a confirmation is
  asked first. Archived sessions no longer appear in the list.
- **Search**: the box above the list searches every open session's name, folder, your messages and gnoc's answers
  (not tool output), in any case. Each result shows where it matched; click it to open that session at that
  message. Escape clears it.
- **Type what you want done**. Enter sends, Shift+Enter starts a new line. The answer appears as the model writes
  it, and the finished answer replaces that draft (this needs gnoc chat 2026.12.01.1 or later; with an older one the
  answer appears whole when it is done). Each tool call gnoc makes shows as a card. Click a card to see its output.
  The full terminal text of every turn is under **Terminal output**.
  An `@path` in your message attaches that file, as it does in gnoc chat (never a secrets file).
- **Import files**: the **+** link under the box opens your system's file picker. Pick one or more files and
  they are copied into the session's folder and named in your message as `@name`, so gnoc reads them. A file is
  never replaced (a taken name becomes `name (2).ext`), hidden files are not imported, and one file can be up to
  32 MB. On Windows the picker is Explorer's, so files anywhere on the PC can be imported.
- **Commands**: type `/` for the list. The window runs gnoc chat's own commands through gnoc chat itself:
  - `/model`, `/claude api <key>`, `/claude on` (and `/gpt`, `/gemini`, `/grok`, `/llama`, `/mistral`,
    `/deepseek`, `/kimi`, `/qwen`, `/cloud add ...`) choose which model answers. An API key you type is stored
    by gnoc chat in `~/.config/gnoc`; the window shows it as `••••` and never writes it to a session log.
    The model choice is gnoc chat's own setting, so it is the terminal's too.
  - `/plan <request>`, `/work <task>`, `/deep <request>`, `/goal <objective>`, `/tasks` and `/review` plan and
    run longer work. Every action in them still asks.
  - `/new`, `/sessions`, `/resume`, `/fork`, `/compact`, `/export`, `/usage`, `/changes`, `/undo`, `/effort`,
    `/offline`, `/tools`, `/agents`, `/jobs`, `/bg`, `/doctor` and the rest are in `/help`.
  - Your own command files (`~/.gnoc/commands/<name>.md`) run as `/<name>`.
- **Plan first**: gnoc proposes a plan for each message and waits. The **Plan** tab shows the plan and its
  progress, and **Work the plan** starts it.
- **The bar under the box** shows the tokens this session has used, a meter of how full the model's context is,
  and the model that answers. The numbers are gnoc chat's own (`/usage`) and follow a long turn as it runs; hover
  for in and out per model, click for the **Session** tab, which also has the context window's size. gnoc chat
  counts tokens, not money, so no cost is shown. Click the model to open the picker: every model gnoc chat can see
  on this computer and your connected computers, plus the cloud providers, with the current one marked. The choice
  is gnoc chat's own setting.
- **Approvals**: when gnoc wants to change something, it stops and shows exactly what: the whole command (up to
  20,000 characters; a longer one says it was cut, and is best denied), and up to 400 rows of an edit's diff.
  Characters that would draw a line in another order or not at all (bidi controls, zero-width spaces) are shown
  as codes such as `[U+202E]`. **Allow once** or **Deny**, with a click: the question never takes the keyboard,
  so a key you were typing cannot answer it. Nothing runs until you choose, and no answer within 5 minutes
  counts as a no.
- **Modes**: **Ask** (the default) asks before every change. **Auto-accept edits** lets file edits inside the
  session's folder go ahead, while shell commands, commits and everything else still ask.
- **Stop** ends the current step, like Ctrl-C in gnoc chat.
- **Connection**: if the local server stops answering, a banner says it is retrying, and the window keeps the
  conversation it already has on screen. If the same server answers again, the window picks up where it was. A
  server that was stopped or restarted has a new address and a new launch link, which a window cannot learn by
  itself (that is what keeps other pages out), so after about 12 seconds the banner says so: open gnoc code again
  from its launcher, and the new window shows every session as it was.
- **Review changes** (the **Changes** tab, then **Review: keep, undo, commit**): every changed file in the
  session's folder, hunk by hunk. **Keep** marks a hunk for the next commit (it stages it), **Undo** puts it back
  as it was, and **Unkeep** takes a kept hunk back out. Whole files can be kept or undone too; a new file git does
  not track yet is deleted by Undo, after a confirmation. **Commit** commits what you kept with your message
  (**Keep everything first** takes all of it), and never pushes. Files gnoc wrote in this conversation are marked
  **gnoc**, and **Undo gnoc's last write** runs gnoc chat's own `/undo`, which works in a folder without git too.
  These are your own clicks, not gnoc's actions, so they do not ask; they wait while gnoc is working in the
  folder. A file with a merge conflict can be kept as a whole once no conflict marker is left in it, which marks
  it resolved. Keep, Undo and Commit are offered only when the session's folder is the repository's top folder
  and holds its own `.git` folder (not a worktree, a submodule, or a `.git` that points somewhere else).
- **Notifications** (Settings): when the window is in the background, a desktop notification says gnoc is waiting
  for your yes or no, in any open session, or has finished an answer that took 20 seconds or more. Off until you
  turn it on; the browser asks too.
- **Settings**: your standing permission rules, read from gnoc chat's `~/.gnoc/permissions.json`.

## How it keeps you safe

gnoc code does not make its own safety decisions. Every turn goes through gnoc chat's own checks: the
approval engine, your deny rules, the scope gate and secret redaction. It uses the same path gnoc chat's
messenger gateway uses, so an approval only counts when you click **Allow once**. On top of that:

- The window talks only to a server on `127.0.0.1`. That server shows nothing of yours without the launch link,
  which is made new each time the server starts and opened by the launcher; it refuses requests, reads as well as
  changes, that name another host or come from another site or another local port, and it shows the page under a
  strict Content Security Policy.
- Text from a model, a tool or a file is always shown as text, never run as page code.
- The window runs only the slash commands on its own list (`gnoccode/slash.py`). The commands that widen what
  gnoc may do without asking, or that only count when typed at gnoc chat's own keyboard, stay in the terminal:
  `/auto`, `/skipperms`, `/permissions`, `/approve`, `/file`, `/send`, `/schedule`, `/skills`, `/plugins`,
  `/hooks`, `/sandbox` and `/defender`. A command gnoc code does not know is refused, not passed through, and
  a command that starts work runs under the same approvals as a message.
- Skip-permissions and auto-approve are not offered in gnoc code.
- The review panel runs git on the session's folder with everything a repository's own configuration could make
  it run switched off (hooks, filters, diff drivers, signing programs, background maintenance, fetching). Paths are
  checked against the folder and never followed through a link, a commit message is never read as an option, and
  nothing is pushed.
- A session's worker, and everything its tools started (a dev server started with `&` included), ends when the
  session is archived or sits idle, and when gnoc code's server stops or is killed.

`SECURITY.md` covers the details and how to report a problem. `PRIVACY.md` lists what leaves your computer.

## What this version does not do yet

- Subagent and background-process panels. `/agents`, `/jobs` and `/bg` show them as text; live panels need gnoc
  chat to report its steps as structured events. Until then, gnoc code reads tool calls from gnoc chat's own
  output.
- The commands listed under "How it keeps you safe", which stay in gnoc chat's terminal on purpose, and a few
  that drive its screen (`/thoughts`, `/copy`, `/top`).
- Sharing sessions with `gnoc chat -r`. Each gnoc code session keeps its own gnoc chat conversations, so it
  never changes the goal of a chat open in your terminal. (`/resume` and `/sessions` work inside a session.)
- Asking another model the same question and showing the two answers side by side.
- A cost in money: gnoc chat reports tokens, not prices.
- Phone access over your network.

## Cutting a release

For maintainers. One command builds the four packages, signs the manifest with the GreyNOC release key (the one
that signs gnoc chat; its passphrase is asked for at the terminal, so nothing unattended can sign) and publishes:

```bash
python3 release.py --site --github --notes "one line about what changed"
```

`--site` swaps the folder the website serves `/gnoc-code` from (`GNOC_CODE_SITE_DIR`); the website checks the
signature and every hash itself before it offers anything. `--github` attaches the same files to the GitHub
release `v<version>`. A version that is not newer than the published one is refused, so raise `VERSION` and add
a `CHANGELOG.md` entry first. `python3 release.py verify` checks a signed folder.

## Uninstall

- **Linux, user install**: `~/.local/share/gnoc-code-app/current/uninstall.sh` (add `--purge` to delete your
  sessions too).
- **.deb**: `sudo apt remove gnoc-code`.
- **Windows**: Settings > Apps > gnoc code > Uninstall.
- **Windows, portable**: delete the folder.

Uninstalling gnoc code never removes gnoc chat, its workspace (`~/.gnoc`) or its keys (`~/.config/gnoc`).

## Files gnoc code keeps

`~/.local/share/gnoc-code/`: `setup.json` (what the first run found), `server.json` (the running server's
port and launch link, readable only by you), `sessions/` (each session's event log and gnoc chat state) and
`logs/`. Set `GNOC_CODE_HOME` to move it.
