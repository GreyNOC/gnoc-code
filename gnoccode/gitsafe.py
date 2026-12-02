"""git, run on a session folder that may have arrived with its own .git: the Changes view (read only) and the
review panel's Keep, Undo and Commit.

A repository is untrusted input. Its configuration can name programs git runs on its own: an fsmonitor, hooks, a
diff driver, a textconv, a content filter, a signing program, a background maintenance task that fetches. Every one
is switched off on the command line, which outranks the repository's own config, and nothing here may fetch. Paths
are passed after `--` with literal pathspecs, a commit message goes in on stdin, and no argument is ever built into
a shell string, so nothing a file or a person types can be read as an option.

Writes (Keep, Undo, Commit) happen only when the session folder is the repository's own top folder: a folder inside a
bigger repository, or a repository whose core.worktree points somewhere else, is shown and never changed.
"""
import hashlib
import os
import re
import signal
import stat
import subprocess
import tempfile
import threading

GIT_TIMEOUT_S = 10
GIT_OUT_MAX = 2 << 20


class GitRefused(Exception):
    pass


def _run_capped(cmd, cap, timeout, env):
    """stdout of a command, at most `cap` bytes: past that, or past `timeout`, it is killed. None on failure.
    (subprocess's own capture reads everything into memory before any limit can apply.)"""
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env=env, start_new_session=True)
    except OSError:
        return None

    def kill():
        # the whole group: a child the command started holds the pipe open, and reading would wait for it
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            p.kill()

    killer = threading.Timer(timeout, kill)
    killer.daemon = True
    killer.start()
    try:
        out = p.stdout.read(cap + 1)
        cut = len(out) > cap
        if cut:
            kill()
        p.stdout.close()
        code = p.wait()
    except OSError:
        kill()
        p.wait()
        return None
    finally:
        killer.cancel()
    if cut:
        return out[:cap]
    return out if code == 0 else None


def _filter_overrides(repo, env):
    """-c options that switch off every content filter this repository's own configuration defines.

    `git status` and `git diff` run a file's clean filter to compare it, and a filter is a program named in
    configuration: a folder that arrives with its own .git (an unpacked archive, a copied tree) can name any
    program and have .gitattributes send every file through it. So each filter defined outside your own
    configuration (the repository's config, its worktree config, anything those include) is set to nothing on the
    command line, which outranks the repository. A filter from your own ~/.gitconfig or the system's (git-lfs) is
    yours and stays, unless the repository redefines it. A filter name that cannot be written on a command line
    is not worked around: git is not run on that repository at all."""
    base = ["git", "-C", repo, "config", "--includes", "--name-only", "--get-regexp", r"^filter\."]
    scoped = _run_capped(base[:4] + ["--show-scope"] + base[4:], 1 << 20, GIT_TIMEOUT_S, env)
    names = set()
    if scoped is not None:
        # split on "\n" alone: str.splitlines() also cuts at U+2028, U+0085, VT and FS, which a filter's name may
        # hold, and a name cut in two is overridden under neither half
        for line in scoped.decode("utf-8", "replace").split("\n"):
            scope, _, key = line.partition("\t")
            if scope not in ("global", "system") and key.startswith("filter.") and "." in key[7:]:
                names.add(key[7:].rsplit(".", 1)[0])
    else:
        # no --show-scope (git before 2.26), or no filters at all (exit 1): without scopes, every filter goes
        plain = _run_capped(base, 1 << 20, GIT_TIMEOUT_S, env)
        for key in (plain or b"").decode("utf-8", "replace").split("\n"):
            if key.startswith("filter.") and "." in key[7:]:
                names.add(key[7:].rsplit(".", 1)[0])
    out = []
    for name in sorted(names):
        if not name or re.search(r"[=\x00-\x1f\x7f-\x9f\u2028\u2029]", name) or len(name) > 200:
            raise GitRefused("this repository's git configuration defines a content filter gnoc code cannot "
                             "switch off, so gnoc code does not read it with git")
        for part, value in (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false")):
            out += ["-c", f"filter.{name}.{part}={value}"]
    return out


def _parse_status(status):
    """`git status --porcelain=v1 -z`: 'XY path', and for a rename or a copy the old path as the next field."""
    files, fields, i = [], status.split("\0"), 0
    while i < len(fields):
        entry = fields[i]
        i += 1
        if len(entry) <= 3:
            continue
        row = {"state": entry[:2], "path": entry[3:]}
        if entry[0] in "RC" or entry[1] in "RC":
            if i < len(fields):
                row["from"] = fields[i]
            i += 1
        files.append(row)
    return files


# Switched off for every git this module runs; see the module's docstring. protocol.allow=never (with
# GIT_NO_LAZY_FETCH in git_env): a repository marked as a partial clone fetches a missing object while it diffs, and
# the fetch runs the program its remote's uploadpack names.
GIT_SAFE = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "diff.external=",
            "-c", "protocol.allow=never")
# Added for the commands that write. A commit signs with whatever program gpg.program or gpg.ssh.program names, and
# after it git may start background maintenance, whose prefetch task fetches from the remotes: both off.
GIT_WRITE_SAFE = ("-c", "commit.gpgSign=false", "-c", "gc.auto=0", "-c", "maintenance.auto=false",
                  "-c", "core.pager=cat")


# Who a commit is by may come from the shell as well as from ~/.gitconfig; these name a person and run nothing.
GIT_IDENTITY = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")


def git_env():
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_PAGER="cat")
    keep = ("GIT_TERMINAL_PROMPT", "GIT_OPTIONAL_LOCKS", "GIT_NO_LAZY_FETCH", "GIT_PAGER", *GIT_IDENTITY)
    for k in [k for k in env if k.startswith("GIT_") and k not in keep]:
        env.pop(k)      # GIT_DIR, GIT_WORK_TREE, GIT_CONFIG_*: this is about the folder, not the caller's shell
    return env


def git_changes(repo):
    """The session folder's changes against HEAD, read-only. A repo is untrusted input: its config can name
    an fsmonitor or a hook that runs a program, a diff driver or textconv that runs another, and a content filter
    that runs a third. All are switched off on the command line, which outranks the repo's own config, and
    submodules are not entered (git would run inside each with that submodule's own configuration)."""
    env = git_env()
    base = ["git", *GIT_SAFE, "--no-optional-locks", "-C", repo]

    def run(*args, extra=()):
        out = _run_capped(base[:1] + list(extra) + base[1:] + list(args), GIT_OUT_MAX, GIT_TIMEOUT_S, env)
        return None if out is None else out.decode("utf-8", "replace")

    inside = run("rev-parse", "--is-inside-work-tree")
    if not inside or inside.strip() != "true":
        return {"git": False, "files": [], "diff": ""}
    try:
        off = _filter_overrides(repo, env)
    except GitRefused as e:
        return {"git": True, "branch": "", "files": [], "diff": "", "note": str(e)}
    head = run("rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if head:
        branch = (run("rev-parse", "--abbrev-ref", "HEAD") or "").strip()
        against = "HEAD"
    else:
        # no commit yet, the usual state of a folder gnoc just made: the branch is still named, and the diff is
        # against the empty tree, so what has been added shows
        branch = (run("symbolic-ref", "--short", "-q", "HEAD") or "").strip()
        against = (run("hash-object", "-t", "tree", "/dev/null") or "").strip()
    status = run("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=all",
                 extra=off) or ""
    files = _parse_status(status)
    diff = ""
    if against:
        diff = run("diff", against, "--no-color", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all",
                   "-M", "--stat", "-p", extra=off) or ""
    return {"git": True, "branch": branch, "files": files[:2000], "diff": diff}


# ---------------------------------------------------------------------------------------------- the review panel
REVIEW_FILES_MAX = 150      # files shown hunk by hunk; a bigger change set lists the rest by name only
FILE_DIFF_MAX = 512 << 10   # one file's diff; past this it is kept or undone as a whole file
PREVIEW_MAX = 256 << 10     # bytes of a new (untracked) file shown
REVIEW_BYTES_MAX = 8 << 20  # diff text in one review answer; files past it are listed by name only
MESSAGE_MAX = 10_000        # characters in a commit message


class ReviewError(Exception):
    """A Keep, Undo or Commit that was not done. str() is the sentence the window shows."""


def _run_git(cmd, env, stdin=b"", cap=GIT_OUT_MAX, timeout=GIT_TIMEOUT_S):
    """(exit code, stdout, stderr text) of one git command. The code is None when it could not start or was killed
    at its time limit. stdout is read up to `cap` bytes and the command is killed past that, as in _run_capped;
    stdin and stderr go through temporary files, so a large message or a chatty error cannot fill a pipe and hang."""
    with tempfile.TemporaryFile() as fin, tempfile.TemporaryFile() as ferr:
        fin.write(stdin)
        fin.seek(0)
        try:
            p = subprocess.Popen(cmd, stdin=fin, stdout=subprocess.PIPE, stderr=ferr, env=env,
                                 start_new_session=True)
        except OSError as e:
            return None, b"", str(e)
        killed = []

        def kill():
            killed.append(True)
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                p.kill()

        killer = threading.Timer(timeout, kill)
        killer.daemon = True
        killer.start()
        try:
            out = p.stdout.read(cap + 1)
            if len(out) > cap:
                kill()
            p.stdout.close()
            code = p.wait()
        except OSError:
            kill()
            p.wait()
            code = None
        finally:
            killer.cancel()
        ferr.seek(0)
        err = ferr.read(4000).decode("utf-8", "replace")
    return (None if killed else code), out[:cap], err


class _Repo:
    """One review request's view of the session folder: who git says the top folder is, and the filter overrides
    for this repository, worked out once."""

    def __init__(self, folder):
        self.folder = os.path.realpath(folder)
        self.env = git_env()
        self.off = []
        self.editable = False
        self.head = False

    def run(self, *args, write=False, stdin=b"", cap=GIT_OUT_MAX, check=False):
        # --literal-pathspecs: a file named ":(top)x" or "*" is that file, never a pattern. --work-tree on a write:
        # the files git changes are the session folder's, whatever core.worktree the repository sets.
        cmd = ["git", *self.off, *GIT_SAFE]
        cmd += [*GIT_WRITE_SAFE, "--work-tree", self.folder] if write else ["--no-optional-locks"]
        cmd += ["--literal-pathspecs", "-C", self.folder, *args]
        code, out, err = _run_git(cmd, self.env, stdin=stdin, cap=cap)
        if check and code != 0:
            raise ReviewError(_git_said(err) or "git could not do that.")
        return code, out, err

    def text(self, *args, cap=GIT_OUT_MAX):
        code, out, _ = self.run(*args, cap=cap)
        return out.decode("utf-8", "replace") if code == 0 else None

    def open(self):
        """False when the folder is not in a git work tree. Raises GitRefused for a filter that cannot be
        switched off (nothing more is run on such a repository)."""
        inside = self.text("rev-parse", "--is-inside-work-tree")
        if not inside or inside.strip() != "true":
            return False
        self.off = _filter_overrides(self.folder, self.env)
        top = (self.text("rev-parse", "--show-toplevel") or "").strip()
        # writes only where the session folder IS the repository's top folder: anything else would reach files
        # outside it (a parent repository's other folders, or a core.worktree somewhere else)
        self.editable = bool(top) and os.path.realpath(top) == self.folder and self._own_git_dir()
        self.head = self.run("rev-parse", "--verify", "--quiet", "HEAD^{commit}")[0] == 0
        return True

    def _own_git_dir(self):
        """True when the repository's data (its index, objects, refs, config) is the folder's own .git directory.
        A .git that is a file ("gitdir: /elsewhere"), a link, or a .git/commondir naming another repository makes a
        Keep or a Commit write into that other repository: a folder the agent can write to could plant one and turn
        the person's next Commit into a commit on another project. A worktree or a submodule checkout has its data
        elsewhere for the same reason, so it is shown and not changed."""
        own = os.path.join(self.folder, ".git")
        if os.path.islink(own) or not os.path.isdir(own):
            return False
        for flag in ("--absolute-git-dir", "--git-common-dir"):
            got = (self.text("rev-parse", flag) or "").strip()
            if not got or os.path.realpath(os.path.join(self.folder, got)) != os.path.realpath(own):
                return False
        return True


def _git_said(err):
    """git's own error, as one or two plain lines for the window."""
    lines = [ln.strip() for ln in (err or "").splitlines() if ln.strip() and not ln.startswith("hint:")]
    text = " ".join(lines)[:400]
    if "Please tell me who you are" in text or "empty ident" in text or "unable to auto-detect email" in text:
        return ("git does not know who you are yet. Set it once in a terminal: git config --global user.name "
                "\"Your Name\" and git config --global user.email you@example.test")
    return text


def _hunks(diff, path, side):
    """A file's diff as its header lines and its hunks, each hunk with a stable id: a hash of what it says, so a
    Keep or Undo sent from a window that was showing an older diff finds nothing instead of the wrong hunk."""
    lines = diff.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    head, hunks = [], []
    for ln in lines:
        if ln.startswith("@@"):
            hunks.append([ln])
        elif hunks:
            hunks[-1].append(ln)
        else:
            head.append(ln)
    seen, out = {}, []
    for h in hunks:
        body = "\n".join(h)
        n = seen.get(body, 0)
        seen[body] = n + 1
        hid = hashlib.sha256(f"{side}\0{path}\0{n}\0{body}".encode("utf-8", "surrogateescape")).hexdigest()[:16]
        out.append({"id": hid, "lines": h})
    binary = any(ln.startswith("Binary files ") or ln == "GIT binary patch" for ln in head)
    return head, out, binary


def _file_diff(repo, path, cached):
    args = ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all", "--no-renames",
            "-U3"] + (["--cached"] if cached else []) + ["--", path]
    code, out, _ = repo.run(*args, cap=FILE_DIFF_MAX)
    if code is None or len(out) >= FILE_DIFF_MAX:
        return {"big": True, "hunks": [], "binary": False}, None
    if code != 0:
        return None, None
    text = out.decode("utf-8", "surrogateescape")
    head, hunks, binary = _hunks(text, path, "kept" if cached else "unkept")
    return {"big": False, "hunks": hunks, "binary": binary,
            "mode": [ln for ln in head if ln.startswith(("old mode", "new mode", "new file", "deleted file"))]}, \
        (text, head, hunks)


def _show(side):
    """A side of a file as the window gets it: hunk lines as text (a path or a line that is not UTF-8 shows
    with a replacement character; the bytes on disk are only ever touched by git)."""
    if side is None:
        return None
    shown = dict(side)
    shown["hunks"] = [{"id": h["id"], "lines": [ln.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
                                                for ln in h["lines"]]} for h in side.get("hunks", [])]
    return shown


def _has_conflict_markers(folder, rel):
    """True while a conflicted file still holds a line git wrote to mark the conflict. A file that is not there (one
    side deleted it) holds none. Read without following a link and without waiting on a pipe."""
    try:
        fd = _open_inside(folder, rel, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    except OSError as e:
        raise ReviewError(f"Could not read it: {e.strerror or e}.") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ReviewError("Only a regular file can be kept after a conflict.")
        tail = b""
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                return False
            text = tail + chunk
            if re.search(rb"(?m)^(<<<<<<<|>>>>>>>)( |$)", text):
                return True
            tail = text[-16:]
    finally:
        os.close(fd)


def _preview(folder, rel):
    """A new file's text as an all-added hunk, read without following a link and only up to PREVIEW_MAX."""
    try:
        # O_NONBLOCK: git lists only regular files, but one swapped for a named pipe after the listing would make a
        # blocking open wait for a writer forever, and hold the request with it
        fd = _open_inside(folder, rel, os.O_RDONLY | os.O_NONBLOCK)
    except (OSError, ReviewError):
        return {"big": False, "hunks": [], "binary": False, "note": "not a regular file"}
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return {"big": False, "hunks": [], "binary": False, "note": "not a regular file"}
        data = os.read(fd, PREVIEW_MAX + 1)
    finally:
        os.close(fd)
    if b"\0" in data[:8192]:
        return {"big": False, "hunks": [], "binary": True}
    if len(data) > PREVIEW_MAX:
        return {"big": True, "hunks": [], "binary": False}
    lines = data.decode("utf-8", "replace").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return {"big": False, "binary": False, "new": True,
            "hunks": [{"id": "", "lines": [f"@@ new file, {len(lines)} lines @@"] + ["+" + ln for ln in lines]}]}


def _size(side):
    return sum(len(ln) + 1 for h in (side or {}).get("hunks", []) for ln in h["lines"])


def review(folder, files_max=REVIEW_FILES_MAX, bytes_max=REVIEW_BYTES_MAX):
    """What the review panel shows: every changed file, its changes not yet kept (working tree against the index)
    and its kept ones (index against HEAD), hunk by hunk. Read only."""
    repo = _Repo(folder)
    try:
        if not repo.open():
            return {"git": False, "files": []}
    except GitRefused as e:
        return {"git": True, "editable": False, "files": [], "note": str(e)}
    branch = (repo.text("rev-parse", "--abbrev-ref", "HEAD") if repo.head
              else repo.text("symbolic-ref", "--short", "-q", "HEAD")) or ""
    status = repo.text("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=all",
                       "--no-renames") or ""
    rows = _parse_status(status)
    files, spent = [], 0
    for i, row in enumerate(rows):
        xy, path = row["state"], row["path"]
        conflict = "U" in xy or xy in ("AA", "DD")
        f = {"path": path.encode("utf-8", "surrogateescape").decode("utf-8", "replace"), "state": xy,
             "untracked": xy == "??", "conflict": conflict}
        if i < files_max and spent < bytes_max and not conflict:
            # every file shown hunk by hunk counts toward one answer's budget, so a repository full of large
            # changes is still one answer the window can take; the rest are listed and kept or undone whole
            if xy == "??":
                f["unkept"] = _preview(repo.folder, path)
            else:
                if xy[1] != " ":
                    f["unkept"] = _show(_file_diff(repo, path, False)[0])
                if xy[0] != " ":
                    f["kept"] = _show(_file_diff(repo, path, True)[0])
            spent += _size(f.get("unkept")) + _size(f.get("kept"))
        elif not conflict:
            f["listed"] = True
        files.append(f)
    out = {"git": True, "editable": repo.editable, "branch": branch.strip(), "head": repo.head,
           "files": files[:2000], "more": max(0, len(files) - 2000)}
    if not repo.editable:
        out["note"] = ("This folder is inside a bigger git repository, or its git data lives somewhere else (a "
                       "worktree, a submodule, or a .git that points away), so the changes are shown but Keep, Undo "
                       "and Commit are off: they work when the session's folder is the repository's top folder and "
                       "holds its own .git folder")
    return out


# ---------------------------------------------------------------------------------------------- acting on it
def _check_rel(rel):
    """A path as git status gives it: relative, no empty, '.' or '..' part, nothing inside .git."""
    if not isinstance(rel, str) or not rel or len(rel) > 4096 or "\0" in rel or rel.startswith("/"):
        raise ReviewError("That is not a file in this folder.")
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts) or any(p.lower() == ".git" for p in parts):
        raise ReviewError("That is not a file in this folder.")
    return rel


def _open_inside(folder, rel, flags):
    """Open folder/rel one part at a time without following a symbolic link anywhere on the way, so a link that
    appears (or is swapped in) after a check cannot lead outside the folder. Returns the file's descriptor."""
    _check_rel(rel)
    parts = rel.split("/")
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        return os.open(parts[-1], flags | os.O_NOFOLLOW, dir_fd=fd)
    finally:
        os.close(fd)


def _parent_inside(folder, rel):
    """git itself refuses to write through a symbolic link, but a link among the folders on the way would still
    name a file elsewhere: refused here before git is asked."""
    parent = os.path.dirname(os.path.join(folder, rel))
    if os.path.realpath(parent) != os.path.normpath(parent):
        raise ReviewError("That file is reached through a link to another folder, so gnoc code leaves it alone.")


def _remove_new_file(folder, rel):
    """Undo of a file git does not track yet: delete it, only if it is a regular file, never through a link."""
    _check_rel(rel)
    parts = rel.split("/")
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        st = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode):
            raise ReviewError("Only a regular file is removed. Delete that one yourself if you mean to.")
        os.unlink(parts[-1], dir_fd=fd)
    except OSError as e:
        raise ReviewError(f"Could not remove it: {e.strerror or e}.") from None
    finally:
        os.close(fd)


def _open_for_change(folder):
    repo = _Repo(folder)
    try:
        if not repo.open():
            raise ReviewError("This folder is not a git repository.")
    except GitRefused as e:
        raise ReviewError(str(e)) from None
    if not repo.editable:
        raise ReviewError("Keep, Undo and Commit work only when the session's folder is the repository's top folder "
                          "and holds its own .git folder.")
    return repo


def _current(repo, rel):
    """The status row git gives for `rel` now. Only a file git reports as changed can be acted on."""
    status = repo.text("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=all",
                       "--no-renames") or ""
    for row in _parse_status(status):
        if row["path"] == rel:
            return row["state"]
    raise ReviewError("That file has no changes now. The view has been refreshed.")


def act(folder, action, rel, hunk=None):
    """Keep, Undo or Unkeep one hunk (hunk = its id) or a whole file (hunk = None).
    keep: stage it, so the next commit takes it. undo: put the working tree back to the kept version (a new file
    git does not track is deleted). unkeep: take it back out of what is staged; the file itself is not touched."""
    if action not in ("keep", "undo", "unkeep"):
        raise ReviewError("Unknown action.")
    if hunk is not None and (not isinstance(hunk, str) or not re.fullmatch(r"[0-9a-f]{16}", hunk)):
        raise ReviewError("That change is no longer there. The view has been refreshed.")
    repo = _open_for_change(folder)
    rel = _check_rel(rel)
    xy = _current(repo, rel)
    _parent_inside(repo.folder, rel)
    if "U" in xy or xy in ("AA", "DD"):
        # git lists a file as conflicted until it is staged, so "resolve it, then keep it" has to be possible: a
        # whole-file Keep is that staging (git add), once no conflict marker is left in the file. Nothing else is.
        if action != "keep" or hunk is not None:
            raise ReviewError("That file has a merge conflict. Resolve it, then keep the whole file.")
        if _has_conflict_markers(repo.folder, rel):
            raise ReviewError("That file still has conflict markers (<<<<<<< or >>>>>>>). Resolve them first.")
        repo.run("add", "-A", "--", rel, write=True, check=True)
        return True
    if hunk is not None:
        return _act_hunk(repo, action, rel, hunk)
    if action == "keep":
        repo.run("add", "-A", "--", rel, write=True, check=True)
    elif action == "unkeep":
        if xy[0] in " ?":
            raise ReviewError("Nothing in that file is kept yet.")
        if repo.head:
            repo.run("reset", "-q", "--", rel, write=True, check=True)
        else:
            repo.run("rm", "--cached", "-q", "-f", "--", rel, write=True, check=True)
    elif xy == "??":
        _remove_new_file(repo.folder, rel)
    elif xy[1] == " ":
        raise ReviewError("Everything in that file is kept. Unkeep it first to undo it.")
    else:
        repo.run("checkout", "-q", "--", rel, write=True, check=True)
    return True


def _act_hunk(repo, action, rel, hid):
    side, detail = _file_diff(repo, rel, cached=(action == "unkeep"))
    if side is None or detail is None or side.get("big") or side.get("binary"):
        raise ReviewError("That change is no longer there. The view has been refreshed.")
    _text, head, hunks = detail
    found = next((h for h in hunks if h["id"] == hid), None)
    if found is None:
        raise ReviewError("That change is no longer there. The view has been refreshed.")
    patch = ("\n".join(head + found["lines"]) + "\n").encode("utf-8", "surrogateescape")
    args = {"keep": ["apply", "--cached"], "undo": ["apply", "-R"], "unkeep": ["apply", "-R", "--cached"]}[action]
    repo.run(*args, "--whitespace=nowarn", "-", write=True, stdin=patch, check=True)
    return True


def commit(folder, message, everything=False):
    """Commit what is kept, with the person's message. everything=True keeps every change first (git add -A at the
    top folder). Never pushes. Returns {commit, subject}."""
    if not isinstance(message, str):
        raise ReviewError("Write a commit message first.")
    message = message.replace("\r\n", "\n").replace("\r", "\n")
    if not message.strip():
        raise ReviewError("Write a commit message first.")
    if len(message) > MESSAGE_MAX or "\0" in message:
        raise ReviewError(f"A commit message is at most {MESSAGE_MAX:,} characters.")
    try:
        data = message.encode("utf-8")
    except UnicodeEncodeError:
        # JSON can carry half of a character pair ("\ud800"); git cannot store it, and 0.5.0 answered with the
        # Python error's own name
        raise ReviewError("That commit message holds a character that is not valid text.") from None
    repo = _open_for_change(folder)
    if everything:
        repo.run("add", "-A", "--", ".", write=True, check=True)
    if repo.run("diff", "--cached", "--quiet", "--ignore-submodules=all")[0] == 0:
        raise ReviewError("Nothing is kept yet. Keep the changes you want in this commit, or tick Keep everything.")
    # the message on stdin (-F -): never an argument, so no text can be read as an option
    repo.run("commit", "-q", "--no-verify", "--no-gpg-sign", "-F", "-", write=True, stdin=data, check=True)
    short = (repo.text("rev-parse", "--short", "HEAD") or "").strip()
    return {"commit": short, "subject": message.strip().split("\n", 1)[0][:200]}
