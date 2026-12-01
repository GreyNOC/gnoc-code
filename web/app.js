/* gnoc code's window. Plain JavaScript, no framework, no build step, no network beyond this server.
 *
 * One rule runs through all of it: text that came from a model, a tool, a file or a repo is only ever set with
 * textContent. Nothing here parses HTML, so a tool output that contains markup shows as the markup, and the
 * page's CSP (script-src 'self', no inline) is the second lock behind that. */
"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  };
  const S = { sessions: [], current: null, es: null, seq: 0, view: "empty", tab: "changes", state: null,
              turn: null, asks: new Map(), status: "idle", turnStarted: 0, timer: null, mode: "ask", home: "",
              plan: null, browse: null, recentCount: 0, commands: [], info: {}, menu: [], menuAt: 0,
              ended: new Set() };

  // ------------------------------------------------------------------ the API
  async function api(method, path, body) {
    const res = await fetch(path, {
      method, credentials: "same-origin", cache: "no-store",
      headers: { "X-Gnoc-Code": "1", "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    let data = {};
    try { data = await res.json(); } catch { data = {}; }
    if (res.status === 401) { showGate(data.error); throw new Error(data.error || "signed out"); }
    if (!res.ok) {
      const err = new Error(data.error || `request failed (${res.status})`);
      err.data = data;
      throw err;
    }
    return data;
  }

  function showGate(text) {
    $("app").hidden = true;
    $("gate").hidden = false;
    if (text) $("gateText").textContent = `${text}.`;
  }

  async function signIn() {
    const m = /(?:^|[#&])t=([A-Za-z0-9_-]{20,})/.exec(location.hash);
    if (!m) return;
    // The token is in the fragment so it never reaches a server log or a Referer. Trade it once for an
    // HttpOnly cookie, then take it out of the address bar and the history.
    history.replaceState(null, "", location.pathname);
    const res = await fetch("/api/auth", {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "X-Gnoc-Code": "1", "Content-Type": "application/json", Authorization: `Bearer ${m[1]}` },
      body: "{}",
    });
    if (!res.ok) {
      let msg = "";
      try { msg = (await res.json()).error; } catch { msg = ""; }
      showGate(msg || "that launch link has expired: open gnoc code again");
      throw new Error("auth");
    }
  }

  // ------------------------------------------------------------------ views
  function show(view) {
    S.view = view;
    for (const v of ["Empty", "Session", "Changes", "Settings"]) $(`view${v}`).hidden = view !== v.toLowerCase();
    $("panel").hidden = view !== "session";
  }

  const ago = (ts) => {
    if (!ts) return "";
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 60) return "now";
    if (s < 3600) return `${Math.floor(s / 60)} min`;
    if (s < 86400) return `${Math.floor(s / 3600)} h`;
    return new Date(ts * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  };
  const base = (p) => String(p || "").replace(/\/+$/, "").split("/").pop() || p;
  const tilde = (p) => (S.home && String(p).startsWith(S.home) ? `~${String(p).slice(S.home.length)}` : String(p));
  // A folder on a Windows drive, as Windows shows it (/mnt/c/Users/me/Downloads -> C:\Users\me\Downloads).
  const pretty = (p) => {
    const m = /^\/mnt\/([a-z])(\/.*)?$/.exec(String(p || ""));
    return m ? `${m[1].toUpperCase()}:${(m[2] || "/").replace(/\//g, "\\")}` : tilde(p);
  };

  function renderSessions() {
    const list = $("sessionList");
    list.replaceChildren();
    const groups = new Map();
    for (const s of S.sessions) {
      if (!groups.has(s.repo)) groups.set(s.repo, []);
      groups.get(s.repo).push(s);
    }
    for (const [repo, rows] of groups) {
      const g = el("div", "group");
      const label = el("span", null, base(repo));
      label.title = tilde(repo);
      g.append(label);
      for (const s of rows) {
        const b = el("button", "sess");
        b.type = "button";
        b.setAttribute("aria-current", String(S.current === s.id));
        b.append(el("span", "t", s.title));
        const st = s.status === "working" || s.status === "starting" ? ["Working", "working"]
          : s.status === "waiting" ? ["Waiting for you", "waiting"]
          : s.status === "error" ? ["Needs attention", "error"] : [ago(s.updated), ""];
        b.append(el("span", `s ${st[1]}`, st[0]));
        b.addEventListener("click", () => openSession(s.id));
        const row = el("div", "sessrow");
        const x = el("button", "sessx", "×");
        x.type = "button";
        x.title = "Archive this session";
        x.setAttribute("aria-label", `Archive ${s.title}`);
        x.addEventListener("click", (e) => { void archiveSession(s, e); });
        row.append(b, x);
        g.append(row);
      }
      list.append(g);
    }
  }

  async function archiveSession(s, ev) {
    if (ev) { ev.preventDefault(); ev.stopPropagation(); }
    if (!window.confirm(`Archive "${s.title}"? The conversation stays on disk, but it leaves this list.`)) return;
    $("sideError").hidden = true;
    try {
      await api("POST", `/api/sessions/${s.id}/archive`, {});
    } catch (e) {
      $("sideError").hidden = false;
      $("sideError").textContent = e.message || "Could not archive that session.";
      return;
    }
    const wasCurrent = S.current === s.id;
    if (wasCurrent) {
      if (S.es) { S.es.close(); S.es = null; }
      S.current = null;
      S.seq = 0;
      S.turn = null;
    }
    await refreshState();
    if (wasCurrent) show("empty");      // after the list refreshes, so the sidebar and the view agree
  }

  async function refreshState() {
    try {
      S.state = await api("GET", "/api/state");
    } catch { return; }
    S.sessions = S.state.sessions || [];
    S.home = S.state.home || "";
    S.commands = Array.isArray(S.state.commands) ? S.state.commands : [];
    $("appVersion").textContent = S.state.version;
    $("engineNote").textContent = S.state.engine && S.state.engine.gnoc_chat ? `gnoc chat ${S.state.engine.gnoc_chat}` : "";
    renderSessions();
  }

  // ------------------------------------------------------------------ a session
  function openSession(id) {
    const s = S.sessions.find((x) => x.id === id);
    if (!s) return;
    if (S.es) { S.es.close(); S.es = null; }
    S.current = id;
    S.seq = 0;
    S.turn = null;
    S.asks.clear();
    S.ended.clear();
    S.status = s.status === "starting" ? "working" : s.status;
    $("transcript").replaceChildren();
    setMode(s.mode || "ask", false);
    applyInfo(Object.assign({ model: s.model || "" }, s.info || {}));
    const where = $("where");
    where.replaceChildren(el("span", "repo", base(s.repo)));
    renderSessions();
    show("session");
    renderInfo(s);
    loadChanges();
    $("netBanner").hidden = true;
    const es = new EventSource(`/api/sessions/${id}/events?after=0`);
    S.es = es;
    es.onopen = () => { if (S.es === es) $("netBanner").hidden = true; };
    es.onerror = () => { if (S.es === es) $("netBanner").hidden = false; };
    es.onmessage = (m) => {
      let ev;
      try { ev = JSON.parse(m.data); } catch { return; }
      if (typeof ev.seq !== "number" || ev.seq <= S.seq) return;
      S.seq = ev.seq;
      onEvent(ev);
    };
    updateStatus();
    $("input").focus();
  }

  const scroller = () => $("transcript");
  function append(node) {
    const t = scroller();
    const pinned = t.scrollHeight - t.scrollTop - t.clientHeight < 80;
    t.append(node);
    if (pinned) t.scrollTop = t.scrollHeight;
  }

  function promptLine() {
    const s = S.sessions.find((x) => x.id === S.current);
    const p = el("span", "prompt");
    p.append(el("span", "b", "┌─["), el("span", "g", "gnoc"), el("span", "b", "]─["),
      el("span", "r", base(s ? s.repo : "")), el("span", "b", "]"));
    return p;
  }

  function newTurn() {
    const box = el("div", "turn");
    const cards = el("div", "cards");
    const raw = el("details", "raw");
    raw.append(el("summary", null, "Terminal output"));
    const pre = el("pre");
    raw.append(pre);
    box.append(cards, raw);
    append(box);
    S.turn = { box, cards, raw, pre, partial: "", card: null, all: [] };
    return S.turn;
  }

  // gnoc chat prints each tool call as "● name(args)" and its result under "⎿". Until gnoc chat emits typed
  // events (see the engineering brief, phase 13), those two markers are read back into cards here; the full
  // text is always one click away under "Terminal output", so nothing a heuristic misses is lost.
  const TOOL_RE = /^\s*● ([a-z_][a-z0-9_]*)\((.*)\)\s*$/;
  function feedProgress(turn, text) {
    turn.pre.append(document.createTextNode(text));
    const lines = (turn.partial + text).split("\n");
    turn.partial = lines.pop();
    for (const line of lines) {
      const m = TOOL_RE.exec(line);
      if (m) {
        if (turn.card) closeCard(turn.card);
        const card = el("div", "card");
        const head = el("button", "head");
        head.type = "button";
        head.setAttribute("aria-expanded", "false");
        const dot = el("span", "dot run");
        head.append(dot, el("span", "tool", m[1]), el("span", "args", m[2]));
        const out = el("pre", "out");
        out.hidden = true;
        head.addEventListener("click", () => {
          out.hidden = !out.hidden;
          head.setAttribute("aria-expanded", String(!out.hidden));
        });
        card.append(head, out);
        turn.cards.append(card);
        turn.card = { card, dot, out, bad: false };
        continue;
      }
      if (turn.card && /^\s{2,}\S/.test(line)) {
        const clean = line.replace(/^\s{4}⎿\s{0,2}/, "").replace(/^\s{4}/, "");
        turn.card.out.append(document.createTextNode(`${clean}\n`));
        if (/\b(refused|denied|error|failed|not allowed|blocked)\b/i.test(line)) turn.card.bad = true;
        continue;
      }
      if (turn.card && line.trim()) closeCard(turn.card), (turn.card = null);
    }
    const t = scroller();
    if (t.scrollHeight - t.scrollTop - t.clientHeight < 160) t.scrollTop = t.scrollHeight;
  }
  function closeCard(c) { c.dot.className = `dot ${c.bad ? "bad" : ""}`; }

  function onEvent(ev) {
    switch (ev.t) {
      case "user": {
        const box = el("div", ev.cmd ? "you cmd" : "you");
        box.append(promptLine(), el("p", null, ev.text));
        append(box);
        break;
      }
      case "turn_start":
        newTurn().cmd = Boolean(ev.cmd);
        S.turnStarted = ev.ts || Date.now() / 1000;
        S.status = "working";
        break;
      case "progress":
        feedProgress(S.turn || newTurn(), String(ev.text || ""));
        break;
      case "approval": approvalCard(ev); S.status = "waiting"; break;
      case "approval_done": approvalDone(ev); S.status = "working"; break;
      case "approval_auto": {
        const first = String(ev.detail || "").split("\n")[0];
        append(lineNode(`Auto-accepted ${ev.tool}: ${first}`));
        break;
      }
      case "answer": {
        const a = el("div", "answer");
        renderMarkdown(a, String(ev.text || ""));
        append(a);
        break;
      }
      case "output": {
        // What a slash command printed, as text. It is the same text as the turn's terminal output, so that
        // fold is hidden unless the command also ran tools.
        append(el("pre", "output", String(ev.text || "")));
        if (S.turn) S.turn.quiet = true;
        break;
      }
      case "status": applyInfo(ev); break;
      case "import":
        append(lineNode(`Imported ${ev.name} (${size(ev.bytes)}) into this session's folder.`));
        loadChanges();
        break;
      case "turn_end":
        S.ended.add(ev.id);
        if (S.turn) {
          if (S.turn.card) closeCard(S.turn.card);
          if (!S.turn.pre.textContent || (S.turn.quiet && !S.turn.cards.childElementCount)) S.turn.raw.hidden = true;
        }
        if (ev.note) append(lineNode(ev.note));
        S.turn = null;
        S.status = "idle";
        for (const [, a] of S.asks) if (!a.done) settleAsk(a, "No longer open.");
        loadChanges();
        refreshState();
        break;
      case "error": append(lineNode(ev.text, true)); break;
      case "fatal":
        append(lineNode(`${ev.text}. Run gnoc-code doctor in a terminal to see what is missing.`, true));
        S.status = "error";
        break;
      case "worker_exit":
        if (ev.code) append(lineNode(`gnoc stopped (exit ${ev.code}). Send a message to start it again.`, true));
        S.status = "idle";
        break;
      case "ready":
        if (ev.model) applyInfo(Object.assign({}, S.info, { model: ev.model }));
        break;
      case "mode": setMode(ev.mode, false); break;
      default: break;
    }
    updateStatus();
  }

  function lineNode(text, err) {
    const n = el("div", `line${err ? " err" : ""}`);
    n.append(el("span", `dot ${err ? "bad" : ""}`), el("span", null, text));
    return n;
  }

  function approvalCard(ev) {
    const box = el("section", "ask");
    box.setAttribute("aria-label", "Approval needed");
    const h = el("h3");
    h.append(el("span", "dot bad"), el("span", null, `gnoc wants to run ${ev.tool}`));
    const pre = el("pre", null, ev.detail || "");
    const row = el("div", "row");
    const yes = el("button", "btn light", "Allow once");
    const no = el("button", "btn", "Deny");
    yes.type = no.type = "button";
    const answer = async (val) => {
      yes.disabled = no.disabled = true;
      try { await api("POST", `/api/sessions/${S.current}/approve`, { id: ev.id, yes: val }); }
      catch (e) { yes.disabled = no.disabled = false; row.append(el("span", "error", e.message)); }
    };
    yes.addEventListener("click", () => answer(true));
    no.addEventListener("click", () => answer(false));
    row.append(yes, no, el("span", "fine", "Nothing runs until you choose. No answer in 5 minutes is a no."));
    box.append(h, pre, row);
    append(box);
    S.asks.set(ev.id, { box, row, h, done: false });
    yes.focus({ preventScroll: true });
  }

  function settleAsk(a, text) {
    a.done = true;
    a.box.classList.add("done");
    a.h.querySelector(".dot").className = "dot";
    a.row.replaceChildren(el("span", "fine", text));
  }
  function approvalDone(ev) {
    const a = S.asks.get(ev.id);
    if (!a) return;
    settleAsk(a, ev.yes ? "You allowed it once." : ev.timed_out ? "No answer in 5 minutes, so it was a no." : "You said no. gnoc was told.");
  }

  function updateStatus() {
    const s = S.sessions.find((x) => x.id === S.current);
    if (s) s.status = S.status;
    const busy = S.status === "working" || S.status === "waiting";
    $("status").hidden = !busy;
    $("statusText").textContent = S.status === "waiting" ? "Waiting for you" : "Working";
    $("stopBtn").hidden = !busy;
    $("sendBtn").disabled = busy;
    clearInterval(S.timer);
    if (busy) {
      const tick = () => { $("statusTime").textContent = `${Math.max(0, Math.round(Date.now() / 1000 - S.turnStarted))} s`; };
      tick();
      S.timer = setInterval(tick, 1000);
    }
    renderSessions();
  }

  function setMode(mode, send = true) {
    S.mode = mode === "edits" ? "edits" : "ask";
    for (const b of document.querySelectorAll(".mode")) b.setAttribute("aria-pressed", String(b.dataset.mode === S.mode));
    $("modeNote").hidden = S.mode !== "edits";
    if (send && S.current) api("POST", `/api/sessions/${S.current}/mode`, { mode: S.mode }).catch((e) => append(lineNode(e.message, true)));
  }

  // ------------------------------------------------------------------ markdown, safely
  function inline(parent, text) {
    const re = /(`[^`\n]+`|\*\*[^*\n]+\*\*)/g;
    let last = 0;
    for (const m of text.matchAll(re)) {
      if (m.index > last) parent.append(document.createTextNode(text.slice(last, m.index)));
      const tok = m[0];
      parent.append(tok.startsWith("`") ? el("code", null, tok.slice(1, -1)) : el("strong", null, tok.slice(2, -2)));
      last = m.index + tok.length;
    }
    if (last < text.length) parent.append(document.createTextNode(text.slice(last)));
  }
  function renderMarkdown(root, src) {
    const lines = src.replace(/\r\n/g, "\n").split("\n");
    let i = 0;
    let para = [];
    const flush = () => {
      if (para.length) { const p = el("p"); inline(p, para.join(" ")); root.append(p); para = []; }
    };
    while (i < lines.length) {
      const line = lines[i];
      const fence = /^```\s*([\w+-]*)\s*$/.exec(line);
      if (fence) {
        flush();
        const body = [];
        i += 1;
        while (i < lines.length && !/^```\s*$/.test(lines[i])) body.push(lines[i++]);
        i += 1;
        const pre = el("pre");
        pre.append(el("code", null, body.join("\n")));
        root.append(pre);
        continue;
      }
      const h = /^(#{1,3})\s+(.*)$/.exec(line);
      if (h) { flush(); const n = el(`h${h[1].length}`); inline(n, h[2]); root.append(n); i += 1; continue; }
      if (/^\s*([-*]|\d+\.)\s+/.test(line)) {
        flush();
        const ordered = /^\s*\d+\./.test(line);
        const list = el(ordered ? "ol" : "ul");
        while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) {
          const li = el("li");
          inline(li, lines[i].replace(/^\s*([-*]|\d+\.)\s+/, ""));
          list.append(li);
          i += 1;
        }
        root.append(list);
        continue;
      }
      if (!line.trim()) { flush(); i += 1; continue; }
      para.push(line.trim());
      i += 1;
    }
    flush();
  }

  // ------------------------------------------------------------------ side panel, changes, settings
  const size = (n) => (n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MB` : n >= 1024 ? `${Math.round(n / 1024)} kB` : `${n} bytes`);
  const count = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : String(n));
  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);

  async function showModels() {
    const sid = S.current;
    if (!sid) return;
    const dlg = $("modelDialog");
    const list = $("modelList");
    list.replaceChildren(el("p", "fine", "Looking for models…"));
    dlg.showModal();
    let r;
    try {
      r = await api("GET", `/api/sessions/${sid}/models`);
    } catch (e) {
      if (S.current !== sid) return;
      list.replaceChildren(el("p", "error", e.message || "Could not read the model list."));
      return;
    }
    if (S.current !== sid) { dlg.close(); return; }
    list.replaceChildren();
    const rows = Array.isArray(r.rows) ? r.rows : [];
    if (!rows.length) {
      list.append(el("p", "fine", "No models were found. Set one up in gnoc chat with /model, or run gnoc setup."));
      return;
    }
    let group = "";
    for (const m of rows) {
      const host = String(m.host || "local");
      if (host !== group) {
        group = host;
        list.append(el("p", "mgroup", m.cloud ? `${host} (cloud)` : host));
      }
      const b = el("button", `mrow${m.current ? " current" : ""}`);
      b.type = "button";
      b.setAttribute("aria-current", String(Boolean(m.current)));
      b.append(el("span", "mname", String(m.name || "")));
      const meta = [m.cloud ? "cloud" : host];
      if (num(m.size)) meta.push(size(m.size));
      if (m.current) meta.push("current");
      b.append(el("span", "mmeta", meta.join(" · ")));
      b.addEventListener("click", () => {
        dlg.close();
        const spec = host === "local" ? String(m.name || "") : `${m.name}@${host}`;
        void sendText(`/model ${spec}`);
      });
      list.append(b);
    }
    if (Array.isArray(r.missing) && r.missing.length) {
      list.append(el("p", "fine", `Could not reach: ${r.missing.join(", ")}.`));
    }
  }

  // What the worker says about the conversation (a "status" event, or the copy the server kept): the model, how
  // full the context is, plan mode and the plan. Every part is optional: an older gnoc chat reports fewer.
  function applyInfo(info) {
    S.info = info && typeof info === "object" ? info : {};
    const s = S.sessions.find((x) => x.id === S.current);
    if (s && S.info.model) s.model = String(S.info.model);
    $("modelLabel").textContent = S.info.model ? String(S.info.model) : "";
    const ctx = num(S.info.ctx);
    $("ctxLabel").textContent = ctx === null ? "" : `context ${ctx}%`;
    $("planBtn").setAttribute("aria-pressed", String(S.info.plan_mode === true));
    renderPlan();
    if (s) renderInfo(s);
  }

  function renderPlan() {
    const box = $("tabPlan");
    box.replaceChildren();
    const kv = (k, v) => { const d = el("div", "kv"); d.append(el("b", null, k), el("span", null, v)); box.append(d); };
    if (S.info.plan_mode === true) box.append(el("p", "fine", "Plan mode is on: gnoc proposes a plan for each message and waits for your go-ahead."));
    if (S.info.goal) kv("Standing goal", String(S.info.goal));
    const plan = S.info.plan;
    if (!plan || !Array.isArray(plan.steps) || !plan.steps.length) {
      box.append(el("p", "fine", "No plan yet. Type /plan and what you want, or press Plan first to have every message planned before anything changes."));
      return;
    }
    kv("Plan", String(plan.goal || ""));
    const done = plan.steps.filter((x) => x.status === "done").length;
    box.append(el("p", "fine", `${done} of ${plan.steps.length} steps done`));
    const list = el("ol", "steps");
    for (const st of plan.steps) {
      const state = ["done", "doing", "skipped"].includes(st.status) ? st.status : "pending";
      const li = el("li", state);
      li.append(el("span", "box", state === "done" ? "[x]" : state === "doing" ? "[>]" : state === "skipped" ? "[-]" : "[ ]"),
        el("span", null, String(st.action || "")));
      list.append(li);
    }
    box.append(list);
    const go = el("button", "btn", "Work the plan");
    go.type = "button";
    go.addEventListener("click", () => sendText("/plan go"));
    box.append(go);
  }

  function renderInfo(s) {
    const box = $("tabInfo");
    box.replaceChildren();
    const kv = (k, v) => { const d = el("div", "kv"); d.append(el("b", null, k), el("span", null, v)); box.append(d); };
    kv("Folder", tilde(s.repo));
    kv("Model", s.model || "set when gnoc starts");
    const ctx = num(S.info.ctx);
    if (ctx !== null) {
      kv("Context", `${ctx}% full`);
      const m = el("div", `meter${ctx >= 80 ? " high" : ""}`);
      m.append(el("i", `w${Math.round(ctx / 5) * 5}`));
      box.append(m);
    }
    const u = S.info.usage;
    if (u && num(u.calls)) {
      kv("Tokens this run", `${count(num(u.in) || 0)} in, ${count(num(u.out) || 0)} out, ${u.calls} model call${u.calls === 1 ? "" : "s"}`);
    }
    if (S.info.effort) kv("Effort", String(S.info.effort));
    if (S.info.offline === true) kv("Offline", "On: nothing leaves this computer");
    if (num(S.info.messages) !== null) kv("Messages in this conversation", String(S.info.messages));
    kv("Started", s.created ? new Date(s.created * 1000).toLocaleString() : "");
    box.append(el("p", "fine", "This session has its own gnoc chat conversation and goal, so it never changes the chat open in your terminal. The model choice is gnoc chat's own setting, shared with the terminal."));
  }

  let lastChanges = null;
  async function loadChanges() {
    if (!S.current) return;
    const id = S.current;
    let c;
    try { c = await api("GET", `/api/sessions/${id}/changes`); } catch { return; }
    if (id !== S.current) return;
    lastChanges = c;
    const box = $("tabChanges");
    box.replaceChildren();
    const where = $("where");
    where.querySelector(".branch")?.remove();
    if (!c.git) { box.append(el("p", "fine", "This folder is not a git repository, so there is nothing to compare.")); return; }
    if (c.branch) where.append(el("span", "branch", c.branch));
    if (c.note) { box.append(el("p", "fine", `${c.note}.`)); return; }
    if (!c.files.length) { box.append(el("p", "fine", "No changes against the last commit.")); return; }
    box.append(el("p", "fine", `${c.files.length} file${c.files.length === 1 ? "" : "s"} changed`));
    const list = el("div", "flist");
    for (const f of c.files.slice(0, 200)) {
      const r = el("div");
      r.append(el("span", "st", f.state.trim() || "M"), el("span", null, f.from ? `${f.from} -> ${f.path}` : f.path));
      list.append(r);
    }
    const open = el("button", "btn", "Review the diff");
    open.type = "button";
    open.addEventListener("click", showChanges);
    box.append(list, open);
  }

  function showChanges() {
    const c = lastChanges;
    const body = $("changesBody");
    body.replaceChildren();
    const s = S.sessions.find((x) => x.id === S.current);
    $("changesWhere").textContent = s ? `${tilde(s.repo)}${c && c.branch ? ` · against HEAD of ${c.branch}` : ""}` : "";
    if (!c || !c.diff) {
      body.append(el("p", "fine", "No tracked changes to show. New files appear in the list once git tracks them."));
    } else {
      const pre = el("div", "diff");
      for (const line of c.diff.split("\n").slice(0, 20000)) {
        const cls = line.startsWith("diff --git") ? "f" : line.startsWith("@@") ? "h"
          : line.startsWith("+") && !line.startsWith("+++") ? "a" : line.startsWith("-") && !line.startsWith("---") ? "d" : "";
        pre.append(el("div", cls, line || " "));
      }
      body.append(pre);
    }
    body.append(el("p", "fine", "Read-only. Ask gnoc to commit or revert, and it will ask you before it does."));
    show("changes");
  }

  async function showSettings() {
    show("settings");
    let st;
    try { st = await api("GET", "/api/settings"); } catch { return; }
    $("permFile").textContent = tilde(st.file || "~/.gnoc/permissions.json");
    const box = $("permTable");
    box.replaceChildren();
    const rows = [...(st.allow || []).map((r) => ["Allow", "allow", r]), ...(st.deny || []).map((r) => ["Never", "deny", r])];
    if (!rows.length) { box.append(el("p", "lead", "No standing rules yet, so gnoc asks before every action that changes something.")); return; }
    const t = el("table");
    const head = el("tr");
    for (const h of ["Rule", "Does", "Where"]) head.append(el("th", null, h));
    const thead = el("thead"); thead.append(head);
    const tb = el("tbody");
    for (const [label, cls, r] of rows) {
      const tr = el("tr");
      tr.append(el("td", "mono", r.rule), el("td", cls, label), el("td", null, r.repo ? tilde(r.repo) : "Every repo"));
      tb.append(tr);
    }
    t.append(thead, tb);
    box.append(t);
  }

  // ------------------------------------------------------------------ actions
  // What the New session box will do, asked of the server as the person types (it alone knows what is on disk and
  // where Downloads is), and said before Start is pressed. Nothing is created until Start.
  let whereSeq = 0;
  let whereTimer = 0;
  function updateWhere() {
    clearTimeout(whereTimer);
    whereTimer = setTimeout(previewFolder, 150);
  }
  function showPlan(typed, r) {
    S.plan = { typed, action: r.action, path: r.path || "" };
    $("newGo").textContent = r.action === "ask" ? "Create folder and start" : "Start";
    $("newError").textContent = "";
    const where = $("newWhere");
    where.textContent = r.action === "open" ? `Opens ${pretty(r.path)}`
      : r.action === "make" ? `New folder: ${pretty(r.path)}`
        : r.action === "ask" ? `${pretty(r.path)} does not exist yet. Start creates it.`
          : r.error || "";
    where.classList.toggle("bad", r.action === "error");
  }
  const expandHome = (v) => (v.startsWith("~") && S.home ? S.home + v.slice(1) : v);
  async function previewFolder() {
    const typed = $("repoPath").value.trim();
    const seq = ++whereSeq;
    let r;
    try { r = await api("GET", `/api/folder?path=${encodeURIComponent(expandHome(typed))}`); } catch { return; }
    if (seq === whereSeq) showPlan(typed, r);    // an older answer arriving late is dropped
  }

  // ------------------------------------------------------------------ the folder picker
  // Folders only, listed by the server (GET /api/browse, read only). Click a folder to go in, double-click it (or
  // "Use this folder") to pick it, or make a new one where you are.
  let browseSeq = 0;
  async function browseTo(path) {
    const seq = ++browseSeq;
    let r;
    try { r = await api("GET", `/api/browse?path=${encodeURIComponent(expandHome(path || ""))}`); } catch { return; }
    if (seq !== browseSeq) return;   // a later click asked for another folder: an older answer arriving late is dropped
    S.browse = r;
    const places = $("places");
    places.replaceChildren();
    for (const pl of r.places || []) {
      const b = el("button", "chip", pl.name);
      b.type = "button";
      b.title = pretty(pl.path);
      b.addEventListener("click", () => browseTo(pl.path));
      places.append(b);
    }
    for (const repo of [...new Set(S.sessions.map((x) => x.repo))].slice(0, 3)) {
      const b = el("button", "chip", base(repo));
      b.type = "button";
      b.title = `Recent: ${pretty(repo)}`;
      b.addEventListener("click", () => browseTo(repo));
      places.append(b);
    }
    const crumbs = $("crumbs");
    crumbs.replaceChildren();
    const list = $("dirs");
    list.replaceChildren();
    if (r.error) {
      $("browseNote").textContent = r.error;
      $("useHere").disabled = $("newHere").disabled = true;
      return;
    }
    (r.crumbs || []).forEach((c, i) => {
      if (i > 0 && r.crumbs[i - 1].name !== "/") crumbs.append(el("span", "sep", "›"));
      const b = el("button", null, c.name);
      b.type = "button";
      b.addEventListener("click", () => browseTo(c.path));
      crumbs.append(b);
    });
    if (r.parent) {
      const up = el("li", null);
      const b = el("button", null);
      b.type = "button";
      b.append(el("span", "name", ".. (up one folder)"));
      b.addEventListener("click", () => browseTo(r.parent));
      up.append(b);
      list.append(up);
    }
    for (const d of r.dirs) {
      // Two buttons, never a double-click: a first click would already open the folder and redraw the list, and the
      // second would land on whatever row is under the mouse then.
      const li = el("li", null);
      const full = `${r.path.replace(/\/+$/, "")}/${d.name}`;
      const open = el("button", "open");
      open.type = "button";
      open.append(el("span", "name", d.name));
      if (d.git) open.append(el("span", "tag", "git"));
      open.addEventListener("click", () => browseTo(full));
      const use = el("button", d.git ? "use repo" : "use", "Use");
      use.type = "button";
      use.setAttribute("aria-label", `Use ${d.name}`);
      use.disabled = !r.selectable;
      use.addEventListener("click", () => useFolder(full));
      li.append(open, use);
      list.append(li);
    }
    if (!r.dirs.length) list.append(el("li", "empty", "No folders here."));
    $("browseNote").textContent = !r.selectable ? "gnoc code does not open system folders. Pick a folder inside one."
      : r.more ? "Showing the first 500 folders." : "";
    $("useHere").disabled = $("newHere").disabled = !r.selectable;
    $("useHere").textContent = r.git ? "Use this repo" : "Use this folder";
    $("newHereRow").hidden = true;
  }

  function showBrowser(open) {
    $("browser").hidden = !open;
    $("browseBtn").setAttribute("aria-expanded", String(open));
    $("newDialog").classList.toggle("wide", open);
    $("newRecent").hidden = open || !S.recentCount;    // the picker shows the recent folders itself
    if (open) {
      const v = $("repoPath").value.trim();
      browseTo(v && !isNameOnly(v) ? v : "");
    }
  }
  const isNameOnly = (v) => !/[\/\\]/.test(v) && !v.startsWith("~") && !/^[A-Za-z]:/.test(v);

  function useFolder(path) {
    $("repoPath").value = tilde(path);
    showBrowser(false);
    updateWhere();
    $("newGo").focus();
  }

  async function startSession(body) {
    const s = await api("POST", "/api/sessions", body);
    $("newDialog").close();
    await refreshState();
    openSession(s.id);
  }

  function newSessionDialog() {
    const d = $("newDialog");
    $("newError").textContent = "";
    $("newGo").textContent = "Start";
    $("newWhere").textContent = "";
    S.plan = null;
    $("repoPath").value = "";
    showBrowser(false);
    $("newHereName").value = "";
    const recent = [...new Set(S.sessions.map((s) => s.repo))].slice(0, 4);
    const box = $("newRecent");
    box.replaceChildren(el("span", "fine", "Recent"));
    for (const repo of recent) {
      const b = el("button", "chip", pretty(repo));
      b.type = "button";
      b.title = repo;
      b.addEventListener("click", () => { $("repoPath").value = tilde(repo); updateWhere(); $("repoPath").focus(); });
      box.append(b);
    }
    S.recentCount = recent.length;
    box.hidden = recent.length === 0;
    updateWhere();
    d.showModal();
    $("repoPath").focus();
  }

  // ------------------------------------------------------------------ the command menu
  // Typing "/" lists the commands this window runs (the server's list, from gnoccode/slash.py). Up and Down move,
  // Tab or Enter completes the name, Escape closes. A command is sent like a message; the server refuses the ones
  // that stay in gnoc chat's terminal and says why.
  function closeMenu() {
    S.menu = [];
    $("cmdMenu").hidden = true;
    $("cmdMenu").replaceChildren();
    $("input").removeAttribute("aria-activedescendant");
  }
  function pickCommand(c) {
    const input = $("input");
    input.value = `/${c.name} `;
    closeMenu();
    input.focus();
  }
  function updateMenu() {
    const v = $("input").value;
    const m = /^\/([a-z0-9?_-]*)$/i.exec(v);
    if (!m || !S.commands.length) { closeMenu(); return; }
    const typed = m[1].toLowerCase();
    S.menu = S.commands.filter((c) => c.name.startsWith(typed)).slice(0, 40);
    if (!S.menu.length) { closeMenu(); return; }
    S.menuAt = Math.min(S.menuAt, S.menu.length - 1);
    const box = $("cmdMenu");
    box.replaceChildren();
    S.menu.forEach((c, i) => {
      const b = el("button", "opt");
      b.type = "button";
      b.id = `cmd-${i}`;
      b.setAttribute("role", "option");
      b.setAttribute("aria-selected", String(i === S.menuAt));
      b.append(el("span", "u", c.usage), el("span", "a", c.about));
      b.addEventListener("click", () => pickCommand(c));
      box.append(b);
    });
    box.hidden = false;
    $("input").setAttribute("aria-activedescendant", `cmd-${S.menuAt}`);
    const cur = box.children[S.menuAt];
    if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: "nearest" });
  }
  function menuKey(e) {
    if (!S.menu.length) return false;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      S.menuAt = (S.menuAt + (e.key === "ArrowDown" ? 1 : S.menu.length - 1)) % S.menu.length;
      updateMenu();
      return true;
    }
    if (e.key === "Escape") { e.preventDefault(); closeMenu(); return true; }
    if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey && !e.isComposing)) {
      const c = S.menu[S.menuAt];
      // Enter on a name typed in full sends it; anything shorter is completed first
      if (e.key === "Enter" && $("input").value.trim().toLowerCase() === `/${c.name}`) return false;
      e.preventDefault();
      pickCommand(c);
      return true;
    }
    return false;
  }

  // ------------------------------------------------------------------ importing files
  // The + link opens the system's file picker. Each file picked is copied into the session's folder (the server
  // never replaces a file: a taken name gets " (2)") and named in the message box as an @mention, which is how
  // gnoc chat attaches a file to a message. One at a time, so a refusal names the file it is about.
  const IMPORT_MAX = 32 * 1024 * 1024;
  async function importFiles(files) {
    const id = S.current;
    if (!id || !files.length) return;
    const link = $("importLink");
    link.setAttribute("aria-disabled", "true");
    const done = [];
    for (const f of files) {
      if (id !== S.current) break;
      if (f.size > IMPORT_MAX) { append(lineNode(`${f.name} is larger than 32 MB, the most one import takes.`, true)); continue; }
      try {
        const res = await fetch(`/api/sessions/${id}/files?name=${encodeURIComponent(f.name)}`, {
          method: "POST", credentials: "same-origin", cache: "no-store",
          headers: { "X-Gnoc-Code": "1", "Content-Type": "application/octet-stream" }, body: f,
        });
        let data = {};
        try { data = await res.json(); } catch { data = {}; }
        if (res.status === 401) { showGate(data.error); return; }
        if (!res.ok) throw new Error(data.error || `the import failed (${res.status})`);
        done.push(data.name);
      } catch (e) {
        append(lineNode(`${f.name}: ${e.message}`, true));
      }
    }
    link.removeAttribute("aria-disabled");
    if (!done.length || id !== S.current) return;
    // a name with a space in it cannot be an @mention; it is named in words and gnoc finds it in the folder
    const mentions = done.map((n) => (/\s/.test(n) ? `"${n}"` : `@${n}`)).join(" ");
    const input = $("input");
    input.value = `${input.value}${input.value && !/\s$/.test(input.value) ? " " : ""}${mentions} `;
    input.focus();
  }

  async function sendText(text) {
    if (!S.current) return;
    try {
      markSent(await api("POST", `/api/sessions/${S.current}/message`, { text }));
    } catch (e) {
      append(lineNode(e.message, true));
    }
  }

  // A command can finish before the request that sent it returns: its turn_end is already here on the event
  // stream. Only a turn that has not ended yet makes the window say Working.
  function markSent(r) {
    if (r && S.ended.has(r.id)) { updateStatus(); refreshState(); return; }
    S.status = "working";
    S.turnStarted = Date.now() / 1000;
    updateStatus();
    refreshState();
  }

  async function send() {
    const input = $("input");
    const text = input.value;
    if (!text.trim() || !S.current) return;
    closeMenu();
    $("sendBtn").disabled = true;
    try {
      const r = await api("POST", `/api/sessions/${S.current}/message`, { text });
      input.value = "";
      markSent(r);
    } catch (e) {
      append(lineNode(e.message, true));
      $("sendBtn").disabled = false;
    }
  }

  function wire() {
    $("newSession").addEventListener("click", newSessionDialog);
    $("newSession2").addEventListener("click", newSessionDialog);
    $("newCancel").addEventListener("click", () => $("newDialog").close());
    $("repoPath").addEventListener("input", updateWhere);
    $("browseBtn").addEventListener("click", () => showBrowser($("browser").hidden));
    $("useHere").addEventListener("click", () => { if (S.browse && S.browse.path) useFolder(S.browse.path); });
    $("newHere").addEventListener("click", () => {
      $("newHereRow").hidden = false;
      $("newHereName").focus();
    });
    const createHere = async () => {
      const name = $("newHereName").value.trim();
      if (!name || !S.browse || !S.browse.path) return;
      $("newHereGo").disabled = true;
      try {   // the person typed a name for a new folder and pressed Create: that is the yes
        await startSession({ repo: `${S.browse.path.replace(/\/+$/, "")}/${name}`, create: true });
      } catch (err) { $("newError").textContent = err.message; }
      finally { $("newHereGo").disabled = false; }
    };
    $("newHereGo").addEventListener("click", createHere);
    $("newHereName").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); createHere(); }
    });
    $("newForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const go = e.target.querySelector("button[type=submit]");
      if (go.disabled) return;
      go.disabled = true;
      const typed = $("repoPath").value.trim();
      const body = { repo: expandHome(typed) };
      // "Create folder and start" was on the button for exactly this text: the person saw the path and said yes
      if (S.plan && S.plan.typed === typed && S.plan.action === "ask") body.create = true;
      try {
        await startSession(body);
      } catch (err) {
        if (err.data && err.data.missing && !body.create) {
          showPlan(typed, { action: "ask", path: err.data.missing });   // Start came before the preview did
        } else {
          $("newError").textContent = err.message;
        }
      } finally { go.disabled = false; }
    });
    $("composer").addEventListener("submit", (e) => { e.preventDefault(); send(); });
    $("input").addEventListener("keydown", (e) => {
      if (menuKey(e)) return;
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
    });
    $("input").addEventListener("input", () => { S.menuAt = 0; updateMenu(); });
    $("input").addEventListener("blur", () => setTimeout(closeMenu, 150));   // after a click on an option lands
    $("importLink").addEventListener("click", (e) => { e.preventDefault(); $("importInput").click(); });
    $("importInput").addEventListener("change", (e) => {
      const files = [...e.target.files];
      e.target.value = "";            // so picking the same file again is still a change
      importFiles(files);
    });
    $("planBtn").addEventListener("click", () => sendText(S.info.plan_mode === true ? "/plan off" : "/plan on"));
    $("modelLabel").addEventListener("click", () => { void showModels(); });
    $("modelCancel").addEventListener("click", () => $("modelDialog").close());
    $("modelDialog").addEventListener("click", (e) => { if (e.target === $("modelDialog")) $("modelDialog").close(); });
    $("stopBtn").addEventListener("click", () => api("POST", `/api/sessions/${S.current}/interrupt`, {}).catch(() => {}));
    for (const b of document.querySelectorAll(".mode")) b.addEventListener("click", () => setMode(b.dataset.mode));
    for (const t of document.querySelectorAll(".tab")) {
      t.addEventListener("click", () => {
        S.tab = t.dataset.tab;
        for (const x of document.querySelectorAll(".tab")) x.setAttribute("aria-selected", String(x === t));
        $("tabChanges").hidden = S.tab !== "changes";
        $("tabPlan").hidden = S.tab !== "plan";
        $("tabInfo").hidden = S.tab !== "info";
      });
    }
    $("changesBack").addEventListener("click", () => show(S.current ? "session" : "empty"));
    $("settingsBack").addEventListener("click", () => show(S.current ? "session" : "empty"));
    $("openSettings").addEventListener("click", showSettings);
  }

  async function boot() {
    try { await signIn(); } catch { return; }
    try { await api("GET", "/api/state"); } catch { return; }
    $("app").hidden = false;
    wire();
    await refreshState();
    if (S.sessions.length) openSession(S.sessions[0].id); else show("empty");
    setInterval(refreshState, 5000);
  }
  boot();
})();
