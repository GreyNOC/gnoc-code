# Security policy

gnoc code drives gnoc chat, which runs commands and edits files on your computer for a language model. Its
safety is part of the product.

## Reporting a vulnerability

Please report privately, not in a public issue. Use GitHub's private reporting: the repository's **Security**
tab, then **Report a vulnerability**. Include the gnoc code version (`gnoc-code version`), your platform, and the
smallest steps that show the problem. You should get a first answer within 7 days. A confirmed issue is fixed
in a new release, and you are credited in the release notes unless you ask not to be.

Only the latest release gets fixes.

## The design, briefly

- **The engine's gates are the gates.** A session runs in its own process, under gnoc chat's own Python,
  through `gnoc_gateway.runner.AgentRunner`. That is the seam gnoc chat's messenger gateway uses, so approval
  gating, deny rules, the scope gate, secret redaction and the plugin add-only check all run unchanged. The
  only answer gnoc code gives the approval hook is the literal `True` from a click on **Allow once**. Timeouts,
  errors and Stop count as no.
- **Auto-accept edits** answers yes on your behalf only for `edit_file` and `write_file` calls whose real path
  argument resolves inside the session folder (details below). Everything else asks.
- **An approval shows what will run**: gnoc chat is told the window takes 20,000 characters of a question and
  400 diff rows, and cuts a longer one with a line that says so; the worker adds no cut of its own (0.5.0 cut at
  1500 characters, silently). The page draws bidi controls and zero-width characters in a question, a path, a
  branch or a diff as codes (`[U+202E]`), and never moves the keyboard's focus to **Allow once**.
- **Slash commands go through an allow list** (`gnoccode/slash.py`) and then through gnoc chat's own
  `handle_slash`, the function its terminal calls. The list is checked twice: by the server before a worker is
  started, and by the worker before gnoc chat sees the line. A command that is not on it is refused, whatever a
  later gnoc chat adds. Never on it: the commands that widen what the agent may do without asking (`/auto`,
  `/skipperms`, `/permissions`, `/approve`, `/sandbox`, `/skills`, `/plugins`, `/hooks`, `/defender`) and the
  ones gnoc chat ties to a line typed at its own keyboard (`/file`, `/send`, `/schedule`). gnoc chat checks
  those against the exact string its terminal read; gnoc code never sets that marker, so they would be refused
  a second time there. A command runs under the same guard a turn does: auto mode off before and after, the
  approver bound to the window for exactly that long, skip-permissions forced off afterwards.
- **An API key typed into a command** (`/claude api ...`, `/cloud add ... <key>`) reaches gnoc chat, which
  stores it owner-only in `~/.config/gnoc`. The window, the session's event log and every event sent back show
  `••••` in its place.
- **Only your own programs reach the server** (Linux): for each connection it asks the kernel which user owns
  the other end (`/proc/net/tcp`) and answers only this user and root. The launch link is in the browser's
  command line, which other local users can read, and the cookie is sent to any port on `127.0.0.1`; neither
  helps a different user. Not applied under WSL, where Windows reaches the server through a relay and the
  distribution has one user. One server runs per data folder (a lock), and its log never holds the link.
- **The local server** binds `127.0.0.1` only and requires:
  - a launch token, made new each time the server starts, that travels in the URL fragment (never sent to a
    server) and is exchanged for an `HttpOnly`, `SameSite=Strict` cookie;
  - a `Host` header naming the server, which stops DNS rebinding;
  - for every request that changes something: `Origin` equal to the server, a custom `X-Gnoc-Code` header,
    and no cross-site `Sec-Fetch-Site`. Preflights are never granted;
  - for every `/api` read as well: no `Origin` other than the server's and a `Sec-Fetch-Site` of
    `same-origin` or `none` (or none at all). Every port on `127.0.0.1` is the same site, so the
    `SameSite=Strict` cookie alone does not keep out a page served by another local server.
- **The page** runs under `default-src 'none'; script-src 'self'` with no inline script, and builds every
  element from text. Bodies are capped at 64 KiB, sockets time out, and connections are limited.
- **Importing a file** (the + link) is the one request with a large body. Every check runs before the body is
  read; the name is used only as a name (no folders, no hidden files, nothing Windows cannot hold); the file is
  created with `O_EXCL | O_NOFOLLOW` in the session folder, so it never replaces a file or follows a link.
- **The Changes view** runs git with `core.fsmonitor`, hooks, external diff, textconv and every content filter
  the repository's own configuration defines turned off, does not enter submodules, and does not pass on the
  caller's `GIT_*` environment, because a repository's own config can name programs to run. A filter it cannot
  switch off by name stops git from being run on that folder at all.
- **The review panel** (Keep, Undo, Commit; 0.5.0) runs git with the same protections, and for its writes also
  turns off commit signing (`gpg.program` names a program) and background maintenance (its prefetch fetches).
  It writes only where the session folder is the repository's top folder and its git data is the folder's own
  `.git` directory (a `.git` file or link, or a `.git/commondir`, naming another repository would make a Commit
  land there), passes `--work-tree` explicitly, and
  acts only on a path git reports as changed, relative, with no `.`, `..` or `.git` part, after `--` with literal
  pathspecs. A folder on the way that is a link is refused, and a new file is deleted by opening each folder with
  `O_NOFOLLOW` and removing only a regular file. A hunk is named by a hash of its text, so a stale click finds
  nothing rather than the wrong hunk. The commit message is passed on stdin, and nothing pushes. These actions are
  refused while gnoc is working in the folder, and a message waits while one runs.
- **Auto-accept edits** decides from the tool call's real path argument, never from the text an approval
  shows, resolves it with gnoc chat's own path resolver, and requires the result to be inside the session
  folder. A path with a control character in it always asks.
- **A repo's own command files** (`<repo>/.gnoc/commands/<name>.md`) run as an ordinary message. A file named
  after one of gnoc chat's own commands does not make that command run, and `/hunt <folder>` is refused like
  `/cd`: a session stays in its folder.
- **Known limit**: `/review` and gnoc chat's own git tool run plain git in the session folder, without the
  Changes view's protections. Do not open a folder that arrived with a `.git` you do not trust.
- **First-run install** of gnoc chat verifies an Ed25519 signature over the release manifest, using a pinned
  public key, plus the package's size and SHA-256, before anything is unpacked. Unpacking refuses links,
  devices and paths that leave the release folder.
- **Files** gnoc code writes with secrets in them (`server.json`) are created owner-only from the first byte.
- **Processes**: each worker is the "subreaper" of what its tools start (Linux `PR_SET_CHILD_SUBREAPER`), so a
  process that left the worker's group (gnoc chat runs a shell command in a session of its own) is still found
  and ended when the worker ends; the supervisor ends the same tree again in case the worker could not. Known
  limit: a worker killed outright (SIGKILL) cannot clean up, and what it started is then left to the system.

## In scope

Anything that lets an action run without your yes, lets another local user or a web page use the server, gets
script into the page, or installs something the signature check should have refused.

## Out of scope

What a model says, findings that need an attacker who already controls your user account, and the security of
model providers.
