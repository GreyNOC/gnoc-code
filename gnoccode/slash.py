"""Which of gnoc chat's slash commands the window runs, and which stay in the terminal.

gnoc chat has two kinds of slash command. Most are ordinary: they show something (/usage, /changes), change how
this conversation works (/model, /effort, /plan on) or start work that still goes through every approval
(/work, /deep). A few WIDEN what the agent may do without asking, or act on the identity of a line typed at gnoc
chat's own keyboard: /auto, /skipperms, /permissions, /approve, /file, /send, /schedule, /skills, /plugins,
/hooks, /sandbox. gnoc chat checks those against the exact string its terminal read (agent._typed_line), which
a window cannot supply, and gnoc code keeps the rule on its own side as well: the list here is an ALLOW list.
A command that is not on it is refused before the agent sees it, whatever a later gnoc chat adds.

This module is pure (no gnoc chat import, no I/O) because two processes read it: the supervisor, to refuse a
command without starting a worker and to keep an API key out of the session's event log, and the worker, which
checks again before it runs anything (the worker never trusts the pipe more than the server trusts a request).
"""
import re

MAX_LINE = 4000          # a command line; a message can be longer, a command cannot

# The cloud commands: /claude api <key>, /claude on [model], /claude off, /cloud add ..., /cloud list.
PROVIDERS = ("cloud", "claude", "anthropic", "openai", "gpt", "chatgpt", "gemini", "google", "xai", "grok", "meta",
             "llama", "mistral", "deepseek", "moonshot", "kimi", "qwen", "alibaba")

# name -> (group, usage, what it does). The window's /help and its command menu are built from this table.
WINDOW = {
    "help": ("Help", "/help", "The commands this window runs"),
    "model": ("Models", "/model [name]", "Show which model answers, or switch to another"),
    "lead": ("Models", "/lead [name]", "The model you talk to"),
    "worker": ("Models", "/worker [name]", "The model that helps the lead"),
    "cloud": ("Models", "/cloud list | add <name> <url> <model> [key] | <name> on|off",
              "Cloud model services, including any OpenAI-compatible one"),
    "claude": ("Models", "/claude api <key> | on [model] | off | models | check",
               "Anthropic Claude. The same words work for /gpt, /gemini, /grok, /llama, /mistral, /deepseek, "
               "/kimi and /qwen"),
    "effort": ("Models", "/effort [low|medium|high|ultra]", "How hard the model works on each message"),
    "reasoning": ("Models", "/reasoning [low|med|high|ultra]", "How hard the model thinks"),
    "offline": ("Models", "/offline [on|off]", "Keep everything on this computer: no web, no cloud model"),
    "gpus": ("Models", "/gpus", "What each graphics card is doing"),
    "tools": ("Models", "/tools [words]", "The tools loaded for the next message"),
    "usage": ("Models", "/usage", "Tokens used and how full the context is"),
    "plan": ("Work", "/plan [request] | on | off | show | next | go | clear",
             "Plan before changing anything. /plan on plans every message first"),
    "work": ("Work", "/work [task] [--turns N]", "Work a long task across turns until it is done"),
    "deep": ("Work", "/deep <request>", "One message with the deepest reasoning"),
    "goal": ("Work", "/goal [objective] | show | done | clear", "A standing objective gnoc keeps working toward"),
    "tasks": ("Work", "/tasks [add <text> | done <id> | note <id> <text>]", "This conversation's to-do list"),
    "todo": ("Work", "/todo", "The same as /tasks"),
    "mode": ("Work", "/mode [auto|swe|design|review|hunt|chain|prod]", "The kind of job gnoc is doing"),
    "review": ("Work", "/review [files]", "A second model reviews your uncommitted changes"),
    "init": ("Work", "/init", "Write GNOC.md, the notes gnoc reads at the start of every turn here"),
    "changes": ("Changes", "/changes [short]", "What gnoc changed in this conversation"),
    "diff": ("Changes", "/diff [short]", "The same as /changes"),
    "undo": ("Changes", "/undo [n]", "Revert gnoc's last n file writes"),
    "new": ("Conversation", "/new", "Start a new conversation in this session (the old one is kept)"),
    "reset": ("Conversation", "/reset", "The same as /new"),
    "clear": ("Conversation", "/clear", "The same as /new"),
    "sessions": ("Conversation", "/sessions [n]", "This session's saved conversations"),
    "resume": ("Conversation", "/resume [n]", "Go back to a saved conversation"),
    "fork": ("Conversation", "/fork [n]", "Copy a conversation into a new one"),
    "continue": ("Conversation", "/continue", "Carry on with the last conversation"),
    "compact": ("Conversation", "/compact", "Fold older messages into a summary to free up context"),
    "export": ("Conversation", "/export", "Save this conversation as a file"),
    "agents": ("While it works", "/agents", "The helper agents gnoc started"),
    "jobs": ("While it works", "/jobs", "Background jobs"),
    "bg": ("While it works", "/bg [list] | output <name> | stop <name>", "Background processes gnoc started"),
    "lessons": ("Learning", "/lessons [words]", "What gnoc has learnt"),
    "ledger": ("Hunting", "/ledger", "The hunt's evidence ledger"),
    "chains": ("Hunting", "/chains", "Findings that chain together"),
    "brief": ("Hunting", "/brief", "The program brief"),
    "report": ("Hunting", "/report", "The draft report"),
    "econ": ("Hunting", "/econ", "What the hunt has cost and earned"),
    "program": ("Hunting", "/program [handle|clear]", "The bug bounty program in scope"),
    "hunt": ("Hunting", "/hunt [program] [goal]", "Start a hunt. Scope and approvals stay in force"),
    "privacy": ("Help", "/privacy", "What may leave this computer"),
    "mcp": ("Help", "/mcp refresh", "List your configured MCP servers' tools again"),
    "commands": ("Help", "/commands", "Your own command files"),
    "doctor": ("Help", "/doctor", "Check gnoc chat's installation"),
}
for _p in PROVIDERS:
    WINDOW.setdefault(_p, ("Models", f"/{_p} api <key> | on [model] | off", "A cloud model service"))

_TYPED = "it only counts when typed at gnoc chat's own keyboard"
_WIDENS = "it widens what gnoc may do without asking, so gnoc code does not offer it"
_SCREEN = "it drives gnoc chat's terminal screen"
# name -> why not. Everything else that is not in WINDOW is refused too, with a general sentence.
TERMINAL_ONLY = {
    "auto": _WIDENS, "skipperms": _WIDENS, "permissions": _WIDENS, "approve": _WIDENS, "deny": _WIDENS,
    "approvals": _WIDENS, "sandbox": _WIDENS, "skills": _WIDENS, "plugins": _WIDENS, "hooks": _WIDENS,
    "defender": _WIDENS,
    "file": _TYPED, "send": _TYPED, "outbox": _TYPED, "schedule": _TYPED, "edit": _TYPED, "discard": _TYPED,
    "save": _TYPED, "files": _TYPED, "download": _TYPED, "open": _TYPED,
    "cd": "a gnoc code session stays in its own folder: start a new session for another one",
    "dir": "a gnoc code session stays in its own folder: start a new session for another one",
    "repo": "a gnoc code session stays in its own folder: start a new session for another one",
    "setup": "it asks questions in a terminal: run  gnoc setup  there",
    "exit": "close the window instead", "quit": "close the window instead",
    "btw": "the window sends one message at a time: press Stop, then send it",
    "thoughts": _SCREEN, "raw": _SCREEN, "plain": _SCREEN, "top": _SCREEN, "bottom": _SCREEN, "copy": _SCREEN,
    "keys": _SCREEN, "simple": _SCREEN,
}

_NAME = re.compile(r"^[a-z0-9?][a-z0-9?_-]{0,39}$")
_KEY_SUBS = ("api", "key", "set")
# What an API key looks like when it is pasted without the word "api" in front of it (/claude sk-ant-...): the
# providers' own prefixes. gnoc chat would answer that line with the provider's status, and the line would be
# logged as typed; a word shaped like a key is hidden wherever it stands in a cloud command.
_KEYLIKE = re.compile(r"^(sk|pk|rk|xai|gsk|key|pplx|or)[-_][A-Za-z0-9_\-]{12,}$|^AIza[0-9A-Za-z_\-]{20,}$|"
                      r"^(?=[A-Za-z0-9_\-]*[0-9])(?=[A-Za-z0-9_\-]*[a-z])(?=[A-Za-z0-9_\-]*[A-Z])[A-Za-z0-9_\-]{40,}$")


class Refused(Exception):
    """A command the window does not run. str() is the sentence shown to the person."""


def is_command(text):
    return isinstance(text, str) and text.lstrip().startswith("/")


def parse(line):
    """('model', 'qwen3:8b') for '/model qwen3:8b'. The name is lower-cased; the rest keeps its case."""
    body = str(line).strip()[1:]
    parts = body.split(maxsplit=1)
    if not parts:
        return "help", ""
    return parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")


def _terminal(cmd, why):
    return Refused(f"/{cmd} runs in gnoc chat's terminal, not in this window: {why}.")


def check(line, custom=()):
    """(cmd, rest, line to run) for a command the window runs, else Refused. `custom` is the names of the person's
    own command files (~/.gnoc/commands/<name>.md), which run as an ordinary message with every approval. With
    custom=None (the supervisor, which cannot know them) an unknown name passes and the worker decides."""
    if not is_command(line):
        raise Refused("That is not a command.")
    line = str(line).strip()
    if len(line) > MAX_LINE or "\x00" in line or "\n" in line or "\r" in line:
        raise Refused(f"A command is one line of at most {MAX_LINE} characters.")
    cmd, rest = parse(line)
    if not _NAME.match(cmd):
        raise Refused("That is not a command name. /help lists the commands this window runs.")
    if cmd == "?":
        cmd = "help"
    if cmd in TERMINAL_ONLY:
        raise _terminal(cmd, TERMINAL_ONLY[cmd])
    if cmd not in WINDOW:
        if custom is None or cmd in custom:
            return cmd, rest, f"/{cmd} {rest}".rstrip()
        raise Refused(f"/{cmd} is not a command this window runs. /help lists the ones it does; the rest are typed "
                      "in gnoc chat's terminal.")
    low = rest.lower().split()
    first = low[0] if low else ""
    if cmd == "hunt" and rest and ("/" in rest.split()[0] or rest.split()[0].startswith("~")):
        # /hunt <folder> moves the conversation to that folder, which is what /cd and /repo are refused for
        raise _terminal("hunt <folder>", TERMINAL_ONLY["repo"])
    if cmd == "model" and not rest:
        cmd = "lead"                                  # the bare /model opens an arrow-key picker in a terminal
    elif cmd == "mode" and first == "defender":
        raise _terminal("mode defender", _WIDENS)     # auto-defense acts on the machine without asking
    elif cmd == "init" and first in ("project", "new"):
        raise _terminal("init project", TERMINAL_ONLY["repo"])
    elif cmd == "export" and rest:
        raise Refused("/export takes no file name here: it saves to gnoc chat's own export folder and says where.")
    elif cmd == "privacy" and rest:
        raise _terminal("privacy " + first, _TYPED)   # the view is here; switches are changed in the terminal
    elif cmd == "mcp" and first not in ("refresh", "reload"):
        raise Refused("usage: /mcp refresh   (servers are configured with  gnoc mcp add  in a terminal)")
    elif cmd == "agents" and rest:
        raise _terminal("agents " + first, _SCREEN)
    elif cmd == "bg" and first not in ("", "list", "stop", "output", "log"):
        raise Refused("usage: /bg [list] | /bg output <name> | /bg log <name> | /bg stop <name>")
    return cmd, rest, f"/{cmd} {rest}".rstrip()


def mask(line):
    """The command as it is shown and logged: an API key typed into it is replaced. gnoc chat stores the key in
    ~/.config/gnoc with owner-only permissions; the session's event log and the page must never hold a copy.

        /claude api sk-ant-abc...        -> /claude api ••••
        /cloud openrouter api sk-or-...  -> /cloud openrouter api ••••
        /cloud add or https://x/v1 gpt-4o-mini sk-or-...  -> ... gpt-4o-mini ••••
    """
    if not is_command(line):
        return line
    # read the way check() and gnoc chat read it: "/ claude api <key>" is /claude, and must be masked as it
    cmd, rest = parse(line)
    if cmd not in PROVIDERS:
        return str(line).strip()
    words = [f"/{cmd}"] + rest.split()
    out, i = [words[0]], 1
    if cmd == "cloud" and "add" in [w.lower() for w in words[1:3]] and words[1].lower() != "add":
        # /cloud <name> add ...: not a form gnoc chat has, and nothing after it can be told from a key
        return " ".join(words[:3] + ["••••"])
    if cmd == "cloud" and len(words) > 1 and words[1].lower() == "add":
        shown, positional = [], 0
        for w in words[1:]:
            if w.lower().startswith("wire="):
                shown.append(w)
                continue
            positional += 1
            # add, name, base-url, model are shown; anything after them is the key
            shown.append(w if positional <= 4 or w == "-" else None)
        tail = [w for w in shown if w is not None]
        if any(w is None for w in shown):
            tail.append("••••")
        return " ".join(out + tail)
    while i < len(words):
        w = words[i]
        if _KEYLIKE.match(w):
            out.append("••••")
            i += 1
            continue
        out.append(w)
        if w.lower() in _KEY_SUBS:
            if i + 1 < len(words):
                out.append("••••")
            break
        i += 1
    return " ".join(out)


def has_secret(line):
    return mask(line) != str(line).strip()


def catalog():
    """The window's command menu: [{name, group, usage, about}], in the table's order, aliases left out."""
    skip = {"todo", "diff", "reset", "clear", "lead"} | (set(PROVIDERS) - {"cloud", "claude"})
    return [{"name": n, "group": g, "usage": u, "about": a} for n, (g, u, a) in WINDOW.items() if n not in skip]


def help_text():
    lines = ["Commands this window runs (everything else is typed in gnoc chat's terminal):", ""]
    group = None
    for row in catalog():
        if row["group"] != group:
            group = row["group"]
            if len(lines) > 2:
                lines.append("")
            lines.append(group)
        lines.append(f"  {row['usage']}")
        lines.append(f"      {row['about']}")
    lines += ["", "Not here, on purpose: /auto, /skipperms, /permissions, /approve, /file, /send, /schedule, "
              "/skills, /plugins, /hooks and /sandbox. They widen what gnoc may do without asking, or only count "
              "when typed at gnoc chat's own keyboard."]
    return "\n".join(lines)
