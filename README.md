# My vim setting

Mostly for windows key-map compatibility

## ds

One list of Codex and Claude Code sessions across apps, hosts and accounts.
Python 3 standard library only; reads local app metadata, never conversations. From Codex
`auth.json` it takes only the account id, and from Codex session logs only the rate-limit
readings.

```sh
ln -s "$PWD/bin/ds" ~/.local/bin/ds
ds                # TUI
ds codex          # one agent only (or: ds claude)
ds --once         # plain table
ds --json
```

| Key | Action |
|---|---|
| Up/Down, j/k, wheel | move |
| Space / b, g / G | page down / up, first / last |
| 1-9 | jump to that block (the number on its header) |
| Tab, Shift+Tab | next / previous block |
| Right, Enter | open the session in a new window; the list stays where it is |
| i, Left | details pane on / off |
| o | open or fold the block's older sessions (also Enter on `… N more`) |
| click | pick a row; again to open it; on a header or `… N more` to unfold or fold; on an account card to bring up that account's app |
| drag | a block's lower edge (the next block's header, or its own `… N more` line) down or up: show more or fewer of its rows; kept between runs in `~/.cache/ds/blocks.json` |
| t | hand a Codex session to another account (a small menu) |
| u | usage panel off / on |
| m | mouse off / on (off lets the terminal select text) |
| d, v, c | desktop app / VS Code / CLI only |
| x | all -> Codex -> Claude |
| / | search title, project, host, account |
| s | view: agent blocks -> newest list -> list by app |
| a, r, q | clear filters, refresh, quit |

The default view is one block per agent, because the accounts of an agent share its
sessions; VS Code sessions get their own block. A block shows the sessions used in the last
week (five at most) and folds the rest into `… N more`. Blocks with the most sessions used
in the last day come first, then last week, then the newest; the order follows your use on
every reload (five seconds). Narrow terminals use two lines per session.

Account names come from `~/.config/ds/accounts.json`, keyed by account id or its first
eight characters. Unnamed accounts show the id prefix. Colors follow the order of this file.
Each row names the account that used the session last.

```json
{"1a2b3c4d": "Work", "5e6f7a8b": "Personal"}
```

Under the title, each account gets a card: its fullest limit as a bar, then every limit of
the account with the time until it resets, a dot when this machine is signed in as it, and the age of the reading. Cards
narrow down to 20 columns and then wrap to a second row; with more accounts than that, or on
a narrow or short screen, the panel turns into one line per account.
Readings are refreshed every five minutes by asking each tool itself: `claude -p /usage` (no
model call) and the Codex CLI's app-server (`account/rateLimits/read`), each for the account
it is signed in as. A Codex account that is not signed in keeps its last reading: the last
live one, or else the last turn it ran on this machine.

A second Claude app signed in as another account is picked up when its folders are
`~/.claude-profiles/<name>/desktop` (app data) and `~/.claude-profiles/<name>/claude` (CLI
config). Its usage comes from the app's own usage history: percent only, no reset time.

```sh
open -n -a /Applications/Claude.app --env CLAUDE_CONFIG_DIR="$HOME/.claude-profiles/<name>/claude" \
  --args --user-data-dir="$HOME/.claude-profiles/<name>/desktop"
```

A session opens as the account shown on its row. One that belongs to the Claude or Codex desktop
app opens in the app signed in as that account (`claude://code/continue?session=…`,
`codex://threads/…`, with `?hostId=…` for a thread on a server). Each Codex profile keeps its own
copy of a thread, so when the account's profile has an older copy or none, the copy used last is
copied into it first (what it had goes to `~/.cache/ds/backup`). If nobody is signed in as that
account, the row opens where its newest copy is after a second press, and the message names the
account it opens as. Anything else opens its CLI in a new Terminal window on the right half of
the screen: `claude --resume <id>` in the session's folder, or `codex resume <id>` with
`CODEX_HOME` set to that account's profile; remote sessions run the same command over
`ssh -t <host>`. The window closes itself when the CLI ends cleanly. A CLI session that is still
running elsewhere asks for a second press first, because resuming it starts a second copy. Over
SSH, where no window can open, the CLI takes over the terminal until it exits.

Each Codex app keeps its own list of servers (Settings, Connections). A thread on a server opens
only in an app that has that server; when the account's app has not, the message says so.

Each account can have its own copy of the app, with its own Dock icon. `~/.config/ds/apps.json`
maps a profile's CLI folder to that copy (and to a badge icon, which is put back when an app
update drops it):

```json
{"~/.codex-profiles/work2/codex": {"app": "/Applications/Codex Work2.app", "icon": "~/.config/ds/icons/work2.png"},
 "~/.claude-profiles/work2/claude": {"app": "/Applications/Claude Work2.app"}}
```

A copy cannot tell which account it is for, so start it from `ds` (a click on its card, or
opening one of its sessions) rather than from the Dock; once it runs, its Dock icon switches
to it as usual.

`t` hands a Codex thread to another account: the same as opening it, with the account picked
from a small menu. If nobody is signed in as that account, its own profile
(`~/.codex-profiles/<name>`) opens on the sign-in screen and the hand-over continues once you
have signed in.

A Codex thread is assigned to the account that used it last, and VIA is `App` when the
desktop app drove it around its last update, wherever it was started. STATE is `busy` or
`idle` for sessions running on this machine; remote ones stay blank.
