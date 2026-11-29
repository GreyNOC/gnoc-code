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
- **Auto-accept edits** answers yes on your behalf only for `edit_file` and `write_file` calls, and only when
  the first line of the request names a path inside the session folder. Everything else asks.
- **Slash commands are refused** from the window, as they are over the gateway. gnoc chat's typed-only
  commands rely on knowing a line was typed at its own keyboard.
- **The local server** binds `127.0.0.1` only and requires:
  - a one-time launch token that travels in the URL fragment (never sent to a server) and is exchanged once
    for an `HttpOnly`, `SameSite=Strict` cookie;
  - a `Host` header naming the server, which stops DNS rebinding;
  - for every request that changes something: `Origin` equal to the server, a custom `X-Gnoc-Code` header,
    and no cross-site `Sec-Fetch-Site`. Preflights are never granted.
- **The page** runs under `default-src 'none'; script-src 'self'` with no inline script, and builds every
  element from text. Bodies are capped at 64 KiB, sockets time out, and connections are limited.
- **The Changes view** runs git with `core.fsmonitor`, hooks, external diff and textconv turned off, because a
  repository's own config can name programs to run.
- **First-run install** of gnoc chat verifies an Ed25519 signature over the release manifest, using a pinned
  public key, plus the package's size and SHA-256, before anything is unpacked. Unpacking refuses links,
  devices and paths that leave the release folder.
- **Files** gnoc code writes with secrets in them (`server.json`) are created owner-only from the first byte.

## In scope

Anything that lets an action run without your yes, lets another local user or a web page use the server, gets
script into the page, or installs something the signature check should have refused.

## Out of scope

What a model says, findings that need an attacker who already controls your user account, and the security of
model providers.
