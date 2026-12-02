# gnoc code 0.5.0: production-readiness review

An independent review of the 0.5.0 tree before release: first an audit with reproductions, then fixes. Every
HIGH and MEDIUM finding that is FIXED has a regression test that fails on the code as it was before its fix (each
was run against a copy of the tree with only that fix taken out). Paths are relative to the repository.

Counts: 4 HIGH, 6 MEDIUM, 12 LOW (22 in all). Fixed: all 4 HIGH, all 6 MEDIUM, 8 LOW. Open: 4 LOW, each with the
reason.

## Findings

| id | bar line | severity | what was observed, and how to reproduce it | status |
|---|---|---|---|---|
| R-01 | 3 | HIGH | Keep and Commit wrote into ANOTHER repository. A session folder whose `.git` is a file (`gitdir: /path/to/other/.git`), a link to another `.git`, or a real `.git` holding a `commondir` file that names another repository: Commit with "Keep everything" put a commit on the other repository's branch (`git log` there showed "planted commit"). The agent can write such a file in the folder; the person's next Commit then lands elsewhere. | FIXED: writes need the folder's own `.git` directory (`--absolute-git-dir` and `--git-common-dir` both resolve to it, and it is not a link); such a folder is shown read only. `tests/test_readiness.py` GitData (3 cases plus a positive control) |
| R-02 | 5 | HIGH | An approval did not show what would run. The worker cut every question at 1500 characters with no mark, which also removed gnoc chat's own "TRUNCATED" line. With the stand-in model asked for `echo AAAA...(3000) ; rm -f precious.txt`, the approval event's detail was 1500 characters of `A` and the window showed no `rm`. | FIXED: the approver carries `detail_limit` 20,000 and `preview_rows` 400 (the limits gnoc chat's own desktop window uses), the worker adds no silent cut, and a longer question says it was cut. `test_readiness.Approvals`, and `test_gui.Window.test_markup_and_hidden_characters_stay_text_and_a_keypress_never_answers` (the tail is on screen) |
| R-03 | 2, 5 | HIGH | Bidi controls and zero-width characters reached the page as they were. An approval for `rm -f precious.txt ‮# txt.eman-elif-ruoy wohs‬ ​` was drawn with the words after U+202E in reverse order; a file named `evil‮txt.py` was drawn as `evilyp.txt`. A session name could carry the same. | FIXED: the page draws these characters as codes (`[U+202E]`) in approvals, paths, branches, diffs, commit lines and names; a session name drops them on the server. The browser test above, and `test_readiness.Inputs.test_a_session_name_keeps_no_invisible_or_reordering_characters` |
| R-04 | 5 | HIGH | Something other than a click could answer an approval. The approval card moved the keyboard's focus to Allow once. Someone typing their next message when the question arrived answered it yes with the next Space or Enter. Reproduced in Chromium: after the approval, `document.activeElement` was the Allow button. | FIXED: the card leaves the focus where it was. The browser test above (focus stays in the message box, Space and typing leave the question open, the file is untouched) |
| R-05 | 1 | MEDIUM | `/api` reads did not check where the request came from. With the cookie, `GET /api/state`, `/settings`, `/browse`, `/folder`, `/search`, `/sessions/<id>/changes`, `/review`, `/models` and the event stream all answered with `Origin: http://127.0.0.1:1` or `Sec-Fetch-Site: same-site` or `cross-site`. Every port on 127.0.0.1 is the same site, so the `SameSite=Strict` cookie is sent by a page on any other local server (a dev server the agent started). The answers are not readable to such a page, but the model picker's read starts a worker. | FIXED: every `/api` read refuses an `Origin` other than the server's and a `Sec-Fetch-Site` other than `same-origin` or `none`; the launcher's health check (neither header) still answers. `test_readiness.ServerGates.test_reads_from_another_site_are_refused` |
| R-06 | 6 | MEDIUM | `gnoc-code serve --port N` on a port another program holds ended in a Python traceback (`OSError: [Errno 98] Address already in use`). | FIXED: a sentence and exit code 5. `test_readiness.TakenPort` |
| R-07 | 9 | MEDIUM | A restarted server left an open window saying "Connection lost. Retrying..." forever: a restarted server has a new port and a new launch link, which the window cannot learn, so it never comes back. With no session open, nothing was shown at all. | FIXED (the behaviour, not only the README): the banner shows on any failed refresh, and after 12 seconds says the server was stopped or restarted and to open gnoc code again from its launcher; a server that answers again on the same port is picked up as before. Automatic reconnection to a new server is not possible by design (it would need the launch link). `test_gui.Window.test_the_window_says_when_the_server_went_away` (extended) |
| R-08 | 8 | LOW | The model picker's read waits up to 25 s on the worker. Measured: it holds only its own request (the server runs a thread per request; `/api/state` and a rename answered at once while it waited), and its worker ends with the server. But each reopening of the picker while a model server was down added another waiting request, and a browser gives a host 6 connections, which the event stream and the approval buttons share. | FIXED: closing the picker aborts its request. The server side is pinned by `test_readiness.SlowModelList`; the abort itself has no automated test |
| R-09 | 6, 11 | MEDIUM | A merge conflict could never be kept. The panel said "Resolve it, then keep it", but git lists a file as conflicted until it is staged, and every Keep of a conflicted file was refused, so a merge could not be finished from the panel. | FIXED: a whole-file Keep of a conflicted file is allowed once no `<<<<<<<` or `>>>>>>>` line is left (hunks, Undo and Unkeep stay refused); the commit is a real merge commit. `test_readiness.Conflicts` |
| R-10 | 6 | LOW | A commit message holding half of a character pair (JSON `"\ud800"`) gave HTTP 500 "gnoc code could not do that (UnicodeEncodeError: ...)". | FIXED: refused in words. `test_readiness.Inputs.test_a_commit_message_that_is_not_text_is_refused_in_words`, `ServerGates.test_a_commit_message_that_is_not_text_is_a_sentence_not_a_500` |
| R-11 | 1 | LOW | HEAD, TRACE and made-up methods were answered by the standard library's HTML error page, without the CSP or the other security headers. | FIXED: JSON with the same headers, connection closed. `test_readiness.ServerGates.test_unknown_methods_are_answered_with_the_security_headers` |
| R-12 | 6 | LOW | A new file swapped for a named pipe after git listed it made the review's preview wait for a writer forever (a blocking open), holding the request. | FIXED: opened non-blocking. `test_readiness.Inputs.test_a_pipe_swapped_in_for_a_new_file_does_not_hang_the_review` |
| R-13 | 7 | LOW | The session index was renamed into place without being synced, so a power cut could leave it empty. | FIXED: synced before the rename (a file system that cannot sync still gets the write). No test: it needs a power cut |
| R-14 | 10 | LOW | `ruff check .` failed (E501 in `release.py`, an unused import in `tests/test_windows_scripts.py`), so `ci/check.sh` did not pass. | FIXED: `ci/check.sh` passes |
| R-15 | 10, 12 | MEDIUM | `ci/check.sh`, "everything CI runs, in one command", ran `python3 build.py` with no `GNOC_CODE_DIST`, and `build.py` starts by deleting its output folder. On a maintainer's machine `dist/` holds the signed release. | FIXED: it builds into a scratch folder unless `GNOC_CODE_DIST` names one; the CI workflow names `dist/`, which it uploads. `test_readiness.CheckScript` |
| R-16 | 7 | MEDIUM | What a tool left running outlived everything. gnoc chat runs a shell command in a session of its own, so `nohup sleep ... &` (how a dev server is started) left the worker's process group; once its shell exited its parent was init. Listed with `ps` after each step: the sleeper was still running after the session was archived, after the server exited (SIGTERM), and after the server was killed. | FIXED: the worker makes itself the subreaper of what its tools start (`PR_SET_CHILD_SUBREAPER`) and ends that whole tree as it exits; the supervisor ends the same tree again in case the worker could not. `test_readiness.LeftRunning` (archive, SIGTERM and SIGKILL of the server) |
| R-17 | 4 | LOW | PRIVACY.md said session text is redacted before it is written to the log. What the worker sends back is; the person's own messages are written as typed (only a key typed into a command such as `/claude api` is masked). A secret pasted into an ordinary message is kept in the owner-only event log. | FIXED (the document): PRIVACY.md now says exactly this. The behaviour is kept: masking free text needs gnoc chat's redaction, which only the worker has |
| R-18 | 10 | LOW | SECURITY.md said Auto-accept edits reads the first line of the request; it reads the tool call's real path argument through gnoc chat's own resolver (its later bullet said so). It also described the read checks and the review's write rule as they were before R-01 and R-05. | FIXED: corrected |
| R-19 | 6 | LOW | A file whose name is not UTF-8 shows with a replacement character, and Keep or Undo on it answers with git's own "pathspec did not match" or "No such file or directory". A sentence, not a crash. | OPEN: acting on such a name needs its bytes carried through JSON and back to git, a larger change than this pass should make. Rename the file |
| R-20 | 7 | LOW | A worker that is killed outright (SIGKILL, the out-of-memory killer) cannot run its clean-up, and when it dies on its own the supervisor's backstop does not run either, so what it started is left to the system. | OPEN: covering it needs the server itself to be a subreaper, and then to reap children in a process that also runs git through `subprocess`, which would race `subprocess`'s own waits |
| R-21 | 7 | LOW | Stop ends the running step, not a background process a tool started (a dev server keeps running until the session ends). Closing the window leaves a launcher-started server running until it has had no window for 15 minutes, then everything ends. | OPEN, by design, and now written in the README |
| R-22 | 6 | LOW | With 5,000 changed files the review answers in 0.8 s: 150 shown hunk by hunk, 1,850 listed by name, and 3,000 counted but not listed. Those can only be committed with "Keep everything". | OPEN, by design: one answer the window can take |

## The bar, line by line

1. **Every route is behind the same checks.** Listed by probing each route without a cookie, from another origin,
   from `Sec-Fetch-Site: same-site`, without the custom header, and with a wrong `Host`. Writes (`/api/sessions`,
   `message`, `approve`, `interrupt`, `mode`, `rename`, `pin`, `review`, `commit`, `archive`, `files`): 401, 403,
   403, 403, 421. Reads (`state`, `settings`, `browse`, `folder`, `search`, `changes`, `review`, `models`,
   `events`): 401 without the cookie, 421 with a wrong host, and 403 from another site after R-05. The static files
   (`/`, `/app.js`, `/app.css`, the icons) are public by design: they hold nothing of yours and are served with
   `Cross-Origin-Resource-Policy: same-origin`. `/api/health` answers without a cookie (the launcher needs it) but
   not to another site. Tests: `test_server_security.py`, `test_review.py`
   (`test_every_new_route_needs_the_sign_in_and_the_write_checks`), `test_readiness.ServerGates`.
2. **Nothing reaches the page as markup.** Through the real server and engine in Chromium: a file named
   `<img data-x=1 src=x onerror=...>.py`, a diff line `</pre><script>...</script>`, a branch `<b>branch</b>` and a
   session renamed to markup are all drawn as text; no element carries the marker attribute, no script ran, and the
   console stayed clean. Bidi and zero-width characters: R-03. CSP served on `/`: `default-src 'none';
   script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; font-src 'self'; base-uri 'none';
   form-action 'none'; frame-ancestors 'none'`. Test: the browser test named under R-02.
3. **Review, undo and commit stay in the folder.** A repository configured with `core.fsmonitor`, `core.pager`,
   `core.sshCommand`, `core.editor`, `core.askPass`, `core.hooksPath` (and executable hooks in `.git/hooks`),
   `diff.external`, a diff driver with `command` and `textconv`, a content filter (`clean`, `smudge`, `process`)
   selected by `.gitattributes`, `merge.<driver>.driver`, `gpg.program` with `commit.gpgSign=true`,
   `credential.helper`, `status.submoduleSummary`, pager and alias overrides, and an `ext::` remote: every review,
   whole-file and hunk Keep, Undo and Unkeep, and three Commits (one with the message `--amend\n\nbody`, which became
   the subject `--amend`) left no marker file, so none of those programs ran. A file named `-rf` is kept as a file.
   `../`, absolute paths and `.git` parts are refused (`test_review.py`). A link on the way and a link swapped in
   after the check are not followed (`test_review.py`). A submodule's files are not listed and a Keep of
   `inner/s.txt` or `inner` is refused; a submodule checkout opened as the session folder is read only (R-01).
   A repository mid-merge or mid-rebase: conflicted files are refused except as in R-09, and a Commit with unmerged
   files is refused with git's own sentence.
4. **No secret where it should not be.** After a session that ran `/claude api sk-ant-...` and a turn, every file in
   the data folder was searched: the key appears nowhere (shown and logged as `••••`), the session cookie nowhere,
   and the launch token only in `server.json`, which is owner-only. The server log holds the port, not the link
   (`test_qaqc.OneServer`). The page keeps one item in `localStorage`, the notification switch. Error text carries
   no token. R-17 for what you type yourself.
5. **Approvals.** R-02, R-03, R-04. Only the literal `true` from the approve route answers yes
   (`test_engine_e2e.test_anything_but_true_is_no`); streaming events and notifications carry no answer path (a
   notification's click only brings the window and the session forward).
6. **No traceback or hung request.** Engine missing: 409 "gnoc code is not set up yet". Engine older than the
   stream hook: no draft, the answer at the end (`test_review.py`). Engine killed mid-turn (SIGKILL of the worker
   while it streamed): the turn ended with "gnoc stopped during this turn", the session said stopped, and the next
   message started a fresh worker and was answered. Port taken: R-06. Folder deleted mid-turn: a sentence
   (`test_qaqc`). Not a repository, no commit yet, mid-merge, mid-rebase, a binary file, a 38 MB file (shown as too
   large), invalid UTF-8 content, 5,000 changed files: all answered (R-19, R-22). Malformed JSON, a JSON array,
   bad UTF-8 and the wrong content type: 400. A 70 KiB body: 413 and close. `Content-Length` of `-1`, `abc`,
   `1e3` or twenty digits: 413 and close. Ten clients that never finish their headers: other requests answered at
   once, and each slow client was cut off after 30 s.
7. **Processes and writes.** R-16, with R-20 and R-21 open. Two windows share one server; a second launch is the
   same server (`test_qaqc.OneServer`, a lock file); the index is written whole and renamed into place under one
   lock (R-13), and event lines are appended under the session's lock.
8. **The model picker.** R-08: it does not block the server; the window now drops a request it no longer needs.
9. **A restarted server under an open window.** R-07, made good rather than only documented.
10. **Suite, ci/check.sh, documents.** Results below. README, SECURITY.md and PRIVACY.md were read against the code:
    R-17 and R-18 corrected, and the README's approval, connection, review and safety paragraphs updated for the
    fixes above.
11. **Each 0.5.0 feature end to end** against the real server, the real engine and its stand-in model, in Chromium
    through Playwright: the review panel (Keep a hunk, Undo a hunk, Commit), streaming and Stop, the usage meter,
    search and opening the hit, rename, pin, and a notification raised for a waiting approval
    (`test_gui.Window.test_review_search_rename_pin_stream_meter_and_notify`). Unkeep, whole-file actions and the
    streaming fallback are covered through the API and unit tests (`test_review.py`).
12. **Packages.** Built into a scratch `GNOC_CODE_DIST`. With a scratch `HOME`: the signed 0.4.0 tarball installed
    (`gnoc-code version` printed 0.4.0), 0.5.0 installed over it (0.5.0; both version folders kept, `current`
    pointing at 0.5.0), `gnoc-code doctor` ran, and `uninstall.sh` removed the program and the command and kept the
    data folder. Windows could not be run here: its scripts were read, and the existing tests parse and check them
    (`test_windows_scripts.py`, `test_windows_launcher.py`).

## Results after the fixes

- `cd tests && GNOC_CHAT_APP=<gnoc chat> python3 -m unittest -q`: `Ran 240 tests`, `OK (skipped=4)` (the four
  are Windows-only). It was 223 before this pass; the 17 new tests are in `tests/test_readiness.py` (16) and
  `tests/test_gui.py` (1), and one browser test was extended.
- `ci/check.sh` as one run, with gnoc chat's source and the system Python: ruff "All checks passed!", mypy "no
  issues found in 13 source files", shellcheck silent, the suite as above, and the five packages built into a
  scratch folder; exit 0. (Run with a Python that lacks Playwright or gnoc chat's requirements, the engine and
  browser tests are skipped rather than failed: check the skip count, which must be 4.)
- `python3 release.py verify`: "dist: signatures and hashes check out". The signed 0.4.0 files in `dist/` were not
  touched (their times are unchanged).

## What this pass could not verify

- Windows itself (the setup program, the PowerShell scripts, WSL's relay), the `.deb` installed through the system
  package manager (it needs root), and the peer-user check under WSL, where it is switched off by design.
- A real model: every turn ran against the stand-in model in `tests/fake_ollama.py`.
- Desktop notifications from a real desktop: the browser test replaces the Notification API with a stand-in.
- Durability across a power cut (R-13 is a code change without a test).
