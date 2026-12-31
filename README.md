# My Settings

My Computer Use settings mostly for CLI

## ds

- `bin/ds` lists every Codex and Claude Code session across apps, hosts and accounts; `ds --once` prints a plain table. What Codex is doing on SSH hosts is read from the hosts (one shared connection each, read-only; a hand-over may end an app's dead connections there or, asked twice, restart an idle Codex that still holds the thread). Install: `ln -s "$PWD/bin/ds" ~/.local/bin/ds` (Python 3, standard library only).
- Keys: arrows or wheel move, `→` opens a session as its account, `i` details, `t` hand over, `/` find, `s` list, `q` quit; drag a block's edge to resize it.
- Names: `~/.config/ds/accounts.json` (`{"<account id>": "Name"}`). An app per account: `~/.config/ds/apps.json` (`{"<profile folder>": {"app": "<path>", "icon": "<png>"}}`); `bin/ds-seat.swift` (`swiftc -O bin/ds-seat.swift -o ~/.local/bin/ds-seat`, run at login) puts a copy started without its profile, from the Dock or by its updater, back on it.
- Accounts on a server: an SSH alias `<server>-<name>` with `SetEnv LC_CODEX_ACCOUNT=<name>`; the server's `~/.profile` turns that into `CODEX_HOME=~/.codex-profiles/<name>/codex`, whose `sessions`, `archived_sessions` and `thread-writer-locks` link to those of `~/.codex` (the locks let only one account's Codex have a thread open). `Match originalhost <server>,<server>-* exec "~/.local/bin/ds-account <name>"` with the same `SetEnv` (`bin/ds-account`) makes a profile's app run as its own account through any of the server's entries. `t` then moves a thread there between accounts, its name with it.
