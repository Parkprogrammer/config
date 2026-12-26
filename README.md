# My Settings

My Computer Use settings mostly for CLI

## ds

- `bin/ds` lists every Codex and Claude Code session across apps, hosts and accounts; `ds --once` prints a plain table. Codex turns running on SSH hosts are read from the hosts (one shared connection each, read-only).
- Keys: arrows or wheel move, `→` opens a session as its account, `i` details, `t` hand over, `/` find, `s` list, `q` quit; drag a block's edge to resize it.
- Names: `~/.config/ds/accounts.json` (`{"<account id>": "Name"}`). An app per account: `~/.config/ds/apps.json` (`{"<profile folder>": {"app": "<path>", "icon": "<png>"}}`).
- Install: `ln -s "$PWD/bin/ds" ~/.local/bin/ds` (Python 3, standard library only).
