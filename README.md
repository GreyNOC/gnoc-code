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

### Windows 10 and 11: `gnoc-code-<version>-windows.zip`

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
- **Type what you want done**. Enter sends, Shift+Enter starts a new line. Each tool call gnoc makes shows as
  a card. Click a card to see its output. The full terminal text of every turn is under **Terminal output**.
- **Approvals**: when gnoc wants to change something, it stops and shows exactly what. **Allow once** or
  **Deny**. Nothing runs until you choose, and no answer within 5 minutes counts as a no.
- **Modes**: **Ask** (the default) asks before every change. **Auto-accept edits** lets file edits inside the
  session's folder go ahead, while shell commands, commits and everything else still ask.
- **Stop** ends the current step, like Ctrl-C in gnoc chat.
- **Changes**: the session folder's changes against the last commit, as a read-only diff.
- **Settings**: your standing permission rules, read from gnoc chat's `~/.gnoc/permissions.json`.

## How it keeps you safe

gnoc code does not make its own safety decisions. Every turn goes through gnoc chat's own checks: the
approval engine, your deny rules, the scope gate and secret redaction. It uses the same path gnoc chat's
messenger gateway uses, so an approval only counts when you click **Allow once**. On top of that:

- The window talks only to a server on `127.0.0.1`. That server answers nobody without the one-time link the
  launcher opens, it refuses requests that name another host or come from another site, and it shows the page
  under a strict Content Security Policy.
- Text from a model, a tool or a file is always shown as text, never run as page code.
- Slash commands stay in gnoc chat's terminal for now. Commands such as `/file` and `/permissions` only count
  when typed at gnoc chat's own keyboard, and gnoc code keeps that rule.
- Skip-permissions is not offered in gnoc code.

`SECURITY.md` covers the details and how to report a problem. `PRIVACY.md` lists what leaves your computer.

## What this version does not do yet

gnoc code 0.1 is the first release. These are planned:

- Plan mode, subagent and background-process panels, and live token counts. They need gnoc chat to report
  its steps as structured events. Until then, gnoc code reads tool calls from gnoc chat's own output.
- Slash commands from the window.
- Sharing sessions with `gnoc chat -r`. Each gnoc code session keeps its own gnoc chat state, so it never
  changes the goal or settings of a chat open in your terminal.
- Keep or revert per hunk in the Changes view (it is read-only today).
- Phone access over your network.

## Uninstall

- **Linux, user install**: `~/.local/share/gnoc-code-app/current/uninstall.sh` (add `--purge` to delete your
  sessions too).
- **.deb**: `sudo apt remove gnoc-code`.
- **Windows**: Settings > Apps > gnoc code > Uninstall.

Uninstalling gnoc code never removes gnoc chat, its workspace (`~/.gnoc`) or its keys (`~/.config/gnoc`).

## Files gnoc code keeps

`~/.local/share/gnoc-code/`: `setup.json` (what the first run found), `server.json` (the running server's
port and launch link, readable only by you), `sessions/` (each session's event log and gnoc chat state) and
`logs/`. Set `GNOC_CODE_HOME` to move it.
