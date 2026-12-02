# What leaves your computer

gnoc code has no telemetry, analytics, crash reporting or accounts. It sends nothing to GreyNOC.

- **First run, only if gnoc chat is missing and you agree**: it downloads gnoc chat's signed release from
  `https://chat.grey-noc.com/downloads/gnoc-chat/`. That server sees an ordinary download request.
- **System packages, only if you agree**: your package manager downloads them from your distribution's mirrors.
- **Your sessions**: gnoc chat does the work, under its own privacy settings. With a local model, nothing about
  a session leaves the computer. With a cloud model, what you type and the files gnoc reads go to that
  provider, after gnoc chat removes known secrets. `/privacy` shows this (in the window or in gnoc chat) and
  `/offline on` keeps everything on the computer; the switches themselves are changed in gnoc chat's terminal.
- **Cloud model commands, only when you type them**: `/claude api <key>` and the like check the key against
  that provider's API once, as they do in gnoc chat.

Session logs stay on your computer in `~/.local/share/gnoc-code/sessions/`, readable only by you. What gnoc
sends back (answers, tool output, approval questions) passes through gnoc chat's secret redaction before it is
written there. Your own messages are kept as you typed them, except an API key typed into a command such as
`/claude api <key>`, which is kept as `••••`: do not paste a secret into an ordinary message.
