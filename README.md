# My Settings

My Computer Use settings mostly for CLI

## ds

- `bin/ds` lists every Codex and Claude Code session across apps, hosts and accounts; `ds --once` prints a plain table. What Codex is doing on SSH hosts is read from the hosts (one shared connection each, read-only). Install: `ln -s "$PWD/bin/ds" ~/.local/bin/ds` (Python 3, standard library only).
- Keys: arrows or wheel move, `→` opens a session as its account, `i` details, `t` hand over, `/` find, `s` list, `q` quit; drag a block's edge to resize it.
- Names: `~/.config/ds/accounts.json` (`{"<account id>": "Name"}`). An app per account: `~/.config/ds/apps.json` (`{"<profile folder>": {"app": "<path>", "icon": "<png>"}}`).
- Accounts on a server: an SSH alias `<server>-<name>` with `SetEnv LC_CODEX_ACCOUNT=<name>`; the server's `~/.profile` turns that into `CODEX_HOME=~/.codex-profiles/<name>/codex`, whose `sessions` and `archived_sessions` link to those of `~/.codex`. `t` then moves a thread there between accounts, its name with it.
