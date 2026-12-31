"""ds: open a session as its account, in that account's app or a new Terminal window."""

import base64, contextlib, json, os, re, shlex, shutil, signal, subprocess, sys, time
from pathlib import Path
from urllib.parse import quote

from ds_sessions import DAY, HOME, LOCAL, PROBE, SSH, UUID, alias, claude_homes, far_poll, loads, member, namer, profiles, query, read_json, signed_in

# Codex ships its CLI inside the desktop app when it is not on PATH.
CODEX_APPS = ("/Applications/ChatGPT.app", "/Applications/Codex.app")

# Run on a server: give a thread its name in one Codex folder there (argv: base64 JSON of folder,
# thread id, name), by asking that folder's running Codex over its control socket. Only the
# folder's own list of names changes; the session log is not touched.
NAME = '''import base64, json, os, socket, struct, sys
folder, thread, name = json.loads(base64.b64decode(sys.argv[1]))
home = os.path.expanduser("~/.codex-profiles/" + folder + "/codex" if folder else "~/.codex")

try:
    known = [json.loads(line) for line in open(home + "/session_index.jsonl", encoding="utf-8") if line.strip()]
except (OSError, ValueError):
    known = []

if [one.get("thread_name") for one in known if one.get("id") == thread][-1:] == [name]:
    sys.exit(0)

link = socket.socket(socket.AF_UNIX)
link.settimeout(8)
link.connect(home + "/app-server-control/app-server-control.sock")
link.sendall(b"GET / HTTP/1.1\\r\\nHost: localhost\\r\\nUpgrade: websocket\\r\\nConnection: Upgrade\\r\\nSec-WebSocket-Version: 13\\r\\n"
             b"Sec-WebSocket-Key: " + base64.b64encode(os.urandom(16)) + b"\\r\\n\\r\\n")
feed = link.makefile("rb")

while feed.readline().strip():
    pass

def send(code, body):
    mask = os.urandom(4)
    size = bytes([0x80 | len(body)]) if len(body) < 126 else bytes([0xFE]) + struct.pack(">H", len(body))
    link.sendall(bytes([0x80 | code]) + size + mask + bytes(byte ^ mask[at % 4] for at, byte in enumerate(body)))

def ask(number, method, params):
    send(1, json.dumps(dict(id=number, method=method, params=params)).encode())
    whole = b""

    while True:
        first, second = feed.read(2)
        size = second & 0x7F
        size = struct.unpack(">H", feed.read(2))[0] if size == 126 else struct.unpack(">Q", feed.read(8))[0] if size == 127 else size
        body = feed.read(size)

        if first & 0x0F == 9:
            send(10, body)
        elif first & 0x0F == 8:
            sys.exit(1)
        elif first & 0x80:
            said, whole = json.loads(whole + body), b""

            if said.get("id") == number:
                return said
        else:
            whole += body

ask(0, "initialize", dict(clientInfo=dict(name="ds", version="1")))
send(1, json.dumps(dict(method="initialized")).encode())
sys.exit("error" in ask(1, "thread/name/set", dict(threadId=thread, name=name)))
'''


# Run on a server (argv: Codex folders there, "default" for the default one). An app closed while
# its network was away leaves its connection behind, and the Codex it was attached to keeps the
# app's threads open for it. Ends the app connections of those folders that have heard nothing
# from their app for five minutes (a live app is heard from every few seconds); prints how many.
REAP = '''import os, re, subprocess, sys
root = os.path.expanduser("~")
heard = subprocess.run(["ss", "-tnio"], capture_output=True, text=True).stdout
ended = 0

for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        if os.stat("/proc/" + pid).st_uid != os.getuid() or b"app-server\\0proxy" not in open("/proc/%s/cmdline" % pid, "rb").read():
            continue

        env = dict(item.split("=", 1) for item in open("/proc/%s/environ" % pid, "rb").read().decode("utf-8", "replace").split("\\0") if "=" in item)
        home = env.get("CODEX_HOME", root + "/.codex")
        quiet = re.search(re.escape(":".join(env["SSH_CONNECTION"].split()[:2])) + r"\\s[^\\n]*\\n[^\\n]*lastrcv:(\\d+)", heard)

        if ("default" if home == root + "/.codex" else home.split("/")[-2]) in sys.argv[1:] and quiet and int(quiet.group(1)) > 300000:
            os.kill(int(pid), 15)
            ended += 1
    except (OSError, ValueError, KeyError):
        pass

print(ended)
'''


# Run on a server (argv: Codex folders there, never the default one). A Codex whose run was cut
# short (a usage limit) can keep a thread taken with nothing open in it. Restarts the Codex of
# each folder with Codex's own command (or ends one the app started: the app starts it again),
# when nothing uses it: no app connection heard from in five minutes, no command running under
# it, no turn in progress in a log it has open. Prints what it did per folder.
FREE = '''import os, re, subprocess, sys, time
root = os.path.expanduser("~")
heard = subprocess.run(["ss", "-tnio"], capture_output=True, text=True).stdout

for name in sys.argv[1:]:
    home, server, live, busy = root + "/.codex-profiles/" + name + "/codex", None, 0, 0

    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            said = open("/proc/%s/cmdline" % pid, "rb").read()
            env = dict(item.split("=", 1) for item in open("/proc/%s/environ" % pid, "rb").read().decode("utf-8", "replace").split("\\0") if "=" in item)

            if os.stat("/proc/" + pid).st_uid != os.getuid() or b"app-server" not in said or env.get("CODEX_HOME") != home:
                continue

            if b"app-server\\0proxy" not in said:
                server = pid if b"--listen" in said else server
                continue

            quiet = re.search(re.escape(":".join(env["SSH_CONNECTION"].split()[:2])) + r"\\s[^\\n]*\\n[^\\n]*lastrcv:(\\d+)", heard)
            live += not quiet or int(quiet.group(1)) < 300000
        except (OSError, ValueError, KeyError):
            pass

    if not server:
        print(name, "has no Codex running")
        continue

    jobs = [pid for pid in subprocess.run(["pgrep", "-P", server], capture_output=True, text=True).stdout.split()
            if "codex-code-mode" not in subprocess.run(["ps", "-o", "comm=", "-p", pid], capture_output=True, text=True).stdout]

    for fd in os.listdir("/proc/%s/fd" % server):
        try:
            path = "/proc/%s/fd/%s" % (server, fd)

            if "rollout-" in os.readlink(path) and time.time() - os.stat(path).st_mtime < 1800:
                with open(path, "rb") as log:
                    log.seek(max(0, os.stat(path).st_size - 4000000))
                    marks = [line[:600] for line in log.read().split(b"\\n") if b"task_started" in line[:600] or b"task_complete" in line[:600] or b"turn_aborted" in line[:600]]

                busy += bool(marks) and b"task_started" in marks[-1]
        except OSError:
            pass

    if live or jobs or busy:
        print(name, "is in use: %d app connection(s), %d command(s), %d turn(s) in progress" % (live, len(jobs), busy))
        continue

    done = subprocess.run([os.readlink("/proc/%s/exe" % server), "app-server", "daemon", "restart"], env=dict(os.environ, CODEX_HOME=home),
                          capture_output=True, text=True, timeout=90)

    # One the app started itself is not Codex's to restart: it is ended, and the app starts it again when it connects.
    if done.returncode and "not managed" in done.stderr + done.stdout:
        os.kill(int(server), 15)

        for _ in range(50):
            if not os.path.exists("/proc/" + server):
                break

            time.sleep(0.2)

        print(name, "stopped" if not os.path.exists("/proc/" + server) else "did not stop")
    else:
        print(name, "restarted" if done.returncode == 0 else "could not be restarted: " + (done.stderr or done.stdout).strip()[-120:])
'''


# Where a session opens: its own app when it lives there (a link the app understands), else its
# CLI. Returns a dict with "url" or "argv", or a string saying why it cannot be opened.
def opener(row):

    here = row["cwd"] if row["cwd"] and os.path.isdir(row["cwd"]) else None
    want = member(row)

    if row["agent"] == "Claude" and row["via"] == "App" and re.fullmatch(r"local_[A-Za-z0-9-]{1,64}", row.get("app") or ""):
        go = claude_app(row.get("home"), f"claude://code/continue?session={row['app']}")

        if go:
            return dict(go=go, where=f"the Claude app as {want}",
                        warn="" if row.get("own") else f"no Claude app signed in as {want} has this session; it may not show")

    # Codex: the account on the row picks the profile. Nobody signed in as it: the copy used last, asked twice.
    home, who, nag = None, want, ""

    if row["agent"] == "Codex":
        home = seat(row, want, namer()) if want != "-" else None

        if isinstance(home, str):
            return home

        if not home:
            newest = max(row.get("homes") or [("", "", "", 0)], key=lambda one: one[3])[1]
            home = Path(newest or dict(profiles()).get((row["profiles"] or ["default"])[0], HOME / ".codex"))
            who = namer()(signed_in(home)) if signed_in(home) else "nobody"
            nag = f"nobody is signed in as {want}; this opens it as {who}" if want != "-" else ""

        # On a server the account's own alias, when it has one there, is the way in.
        row = dict(row, host=door(row, want, namer()) or row["host"]) if row["host"] != LOCAL else row
        nag = nag or behind(row, want)

        if row["via"] in ("App", "-"):
            go = codex_app(home, link(row))

            if go:
                return dict(go=go, where=f"the Codex app as {who}" + reach(home, row), warn=nag, first=named(row))

    # A CLI copy of a session that is running somewhere else would be a second, separate copy.
    warn = (f"still running here (pid {row['pid']}); this starts a second copy" if row.get("pid") else
            "a turn is running in the app; this starts a second copy" if row["state"] == "busy" else nag)

    argv = ["claude", "--resume", row["id"]] if row["agent"] == "Claude" else ["codex", "resume", row["id"]]

    if row["id"].startswith("local_"):
        return "this session has no CLI id to resume"

    # Remote: the same command in a login shell on that host, so its PATH and its sign-in apply.
    # A CLI is another process: Codex keeps it out while an app's Codex there has the thread open.
    if row["host"] != LOCAL:
        go = f"cd {shlex.quote(row['cwd'])} && " if row["cwd"] else ""
        warn = warn or (f"the Codex of {' and '.join(row['held'])} on {alias(row['host'])[0]} has this thread open: a CLI is kept out until it is closed there"
                        if row["agent"] == "Codex" and row.get("held") else "")

        return dict(argv=["ssh", "-t", row["host"], f'{go}exec "$SHELL" -lic {shlex.quote(shlex.join(argv))}'],
                    cwd=None, env={}, warn=warn, first=named(row) if row["agent"] == "Codex" else None)

    if row["agent"] == "Claude":
        argv[0] = shutil.which("claude")

        if not argv[0] or not here:
            return f"folder is gone: {row['cwd']}" if argv[0] else "claude CLI not found"

        return dict(argv=argv, cwd=here, env={"CLAUDE_CONFIG_DIR": row["home"]} if row.get("home") else {}, warn=warn)

    argv[0] = codex_bin()

    if not argv[0] or not row.get("homes"):
        return "codex CLI not found" if not argv[0] else "no local copy of this thread"

    return dict(argv=argv, cwd=here, env={"CODEX_HOME": str(home)}, warn=warn)


# The Codex CLI: on PATH, else the one shipped inside the desktop app (which may have been renamed).
def codex_bin():

    inside = [os.path.join(app, "Contents/Resources/codex-cli/bin/codex") for app in (app_for(HOME / ".codex", CODEX_APPS), *CODEX_APPS) if app]

    return shutil.which("codex") or next((path for path in inside if os.access(path, os.X_OK)), None)


# The app bundle that serves a profile, from ~/.config/ds/apps.json (see README). An app update
# drops a copy's badge icon; it is put back here.
def app_for(home, fallbacks=()):

    spec = read_json(HOME / ".config/ds/apps.json").get(str(home).replace(str(HOME), "~", 1))
    app = os.path.expanduser(spec.get("app") or "") if isinstance(spec, dict) else ""

    if not os.path.isdir(app):
        return next((path for path in fallbacks if os.path.isdir(path)), None)

    icon = os.path.expanduser(spec.get("icon") or "")

    if os.path.isfile(icon) and not os.path.exists(os.path.join(app, "Icon\r")):
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["osascript", "-l", "JavaScript", "-e", 'ObjC.import("AppKit"); $.NSWorkspace.sharedWorkspace'
                            f".setIconForFileOptions($.NSImage.alloc.initWithContentsOfFile({json.dumps(icon)}), "
                            f"{json.dumps(app)}, 0)"], capture_output=True, timeout=10)

    return app


# Start a profile's own app instance if needed and hand it the link; with nobody signed in it
# comes up on its sign-in screen.
def codex_app(root, url=""):

    app = app_for(root) or app_for(HOME / ".codex", CODEX_APPS)

    if not app:
        return None

    if Path(root) == HOME / ".codex":
        return ["open", "-n", "-a", app, *([url] if url else [])]

    data = Path(root).parent / "app-data"

    return ["open", "-n", "-a", app, "--env", f"CODEX_HOME={root}", "--env", f"CODEX_ELECTRON_USER_DATA_PATH={data}",
            *([url] if url else []), "--args", f"--user-data-dir={data}"]


# The Claude app is never forced to start anew (a second launch on a moved data folder does not
# fold into the first); a link sent to the account's own bundle reaches its running window.
def claude_app(conf, url=""):

    app = app_for(conf or HOME / ".claude")

    if not conf or Path(conf) == HOME / ".claude":
        return ["open", "-a", app, *([url] if url else [])] if app else (["open", url] if url else None)

    data = Path(conf).parent / "desktop"

    return ["open", "-a", app, "--env", f"CLAUDE_CONFIG_DIR={conf}", *([url] if url else []),
            "--args", f"--user-data-dir={data}"] if app else None


# An account's app copy started from the Dock or by its own updater comes up without its profile,
# as the default account. Given a copy that has just started (its bundle and process id, from
# the login agent bin/ds-seat.swift): one that is not on its profile is closed and started again
# on it. One that is already gone made way for the default profile's app, and the profile's own
# is started unless it is running. Only a copy in its first half minute is touched, never a window
# that has been in use, and at most once in ten seconds per copy. True when it started one.
def reseat(app, pid):

    folder = next((Path(os.path.expanduser(key)) for key, spec in read_json(HOME / ".config/ds/apps.json").items()
                   if isinstance(spec, dict) and os.path.expanduser(spec.get("app") or "") == app.rstrip("/")), None)

    if not folder or folder in (HOME / ".codex", HOME / ".claude"):
        return False

    data = f"--user-data-dir={folder.parent / ('app-data' if folder.name == 'codex' else 'desktop')}"
    ps = lambda *what: subprocess.run(["ps", *what], capture_output=True, text=True).stdout
    said = ps("-o", "args=", "-p", str(pid)).strip()
    age = ps("-o", "etime=", "-p", str(pid)).strip()
    stamp = PROBE / "seat" / folder.parent.name

    if said and not re.fullmatch(r"0?0:[0-2]\d", age):
        return False

    if data in said or (not said and any(line.startswith(app.rstrip("/") + "/Contents/MacOS/") and data in line for line in ps("-axww", "-o", "args=").splitlines())):
        return False

    if stamp.exists() and time.time() - stamp.stat().st_mtime < 10:
        return False

    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.touch()

    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGTERM)

    for _ in range(30):
        if not ps("-o", "pid=", "-p", str(pid)).strip():
            break

        time.sleep(0.1)
    else:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)

    go = codex_app(folder) if folder.name == "codex" else claude_app(str(folder))

    with open(PROBE / "seat.log", "a") as log:
        log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {app} started without its profile ({'closed' if said else 'already gone'}): started on {folder.parent.name}\n")

    return bool(go) and subprocess.run(go, capture_output=True).returncode == 0


# The Codex profiles signed in as one account.
def holders(label, name): return [root for _, root in profiles() if signed_in(root) and name(signed_in(root)) == label]


# A profile of an account's own, for when nobody is signed in as it: its app comes up on the sign-in screen.
def own_profile(label):

    root = HOME / ".codex-profiles" / (re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "account") / "codex"
    root.mkdir(parents=True, exist_ok=True)

    return root


# The app of an account: the profile signed in as it, else (Codex) a profile of its own.
def account_app(kind, label, name):

    if kind == "Codex":
        return codex_app(next(iter(holders(label, name)), None) or own_profile(label))

    for _, conf, note in claude_homes():
        who = (read_json(note).get("oauthAccount") or {}).get("accountUuid")

        if who and name(who) == label:
            return claude_app(None if conf == HOME / ".claude" else str(conf))

    return None


# The profile that opens a Codex thread as one account, the thread's newest copy put there first
# (the old one goes to ~/.cache/ds/backup). None: nobody is signed in as it. A string: why not.
# With "only", that profile or none: VS Code reads the default one and no other.
def seat(row, label, name, only=None):

    newest = max(row.get("homes") or [("", "", "", 0)], key=lambda one: one[3])
    homes = sorted(holders(label, name), key=lambda root: (not app_for(root), str(root) != newest[1]))
    homes = [root for root in homes if root == only] if only else homes

    if not homes or not row.get("homes"):
        return homes[0] if homes else None

    target = homes[0]
    mine = max((one[3] for one in row["homes"] if one[1] == str(target)), default=-1)

    if mine < newest[3] and UUID.fullmatch(row["id"]):
        if row["state"] == "busy":
            return "a turn is still running; another account can take it when it finishes"

        found = query(Path(newest[1]) / "state_5.sqlite", f"SELECT rollout_path FROM threads WHERE id = '{row['id']}'")

        # Codex keeps the logs of old threads compressed, next to where the plain one was.
        source = next((one for one in (Path(found[0][0]), Path(found[0][0] + ".zst")) if one.is_file()), None) if found and found[0][0] else None

        if not source:
            return "the session log is missing"

        # The same place under the target profile, wherever the log's own profile folder is.
        place = next((at for at, part in enumerate(source.parts) if part in ("sessions", "archived_sessions")), None)

        if place is None:
            return "the session log is in an unexpected place"

        goal = target.joinpath(*source.parts[place:])

        try:
            if goal.exists():
                (PROBE / "backup").mkdir(parents=True, exist_ok=True)
                shutil.copy2(goal, PROBE / "backup" / f"{int(time.time())}-{goal.name}")

            goal.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, goal)
        except OSError as error:
            return f"could not copy the session: {error}"

    return target


# The app's name for where a thread lives: none on this machine, else the kind of connection and the host (an SSH alias).
def spot(row): return (row["link"].split(":")[0] + ":" + row["host"] if row["link"].startswith("remote-ssh") else row["link"]) if row.get("link") else ""


# A thread's link for the Codex app; one on a server names that server, as the app knows it.
def link(row): return f"codex://threads/{row['id']}" + (f"?hostId={quote(spot(row), safe='')}" if spot(row) else "")


# Each profile's app keeps its own list of servers: say so when this one has not got the thread's.
def reach(root, row):

    if not spot(row):
        return ""

    found = query(Path(root) / ".codex-global-state.sqlite", "SELECT value FROM settings WHERE key = 'codex-managed-remote-connections'")
    known = loads(found[0][0]) if found else []
    known = {one.get("hostId") for one in known if isinstance(one, dict)} if isinstance(known, list) else set()

    return "" if spot(row) in known else f" (no connection to {row['host']} there yet)"


# What a server last said about its Codex (see ASK in ds_sessions.py).
def heard(server): return read_json(PROBE / "remote.json").get(server) or {}


# The SSH alias a server thread opens through as one account: the server's own for the default
# Codex folder there, "<server>-<name>" for another (see README). None: that account has no way in.
def door(row, label, name):

    for folder, account in (heard(row["host"]).get("homes") or {}).items():
        host = f"{row['host']}-{folder}" if folder else row["host"]

        if name(account) == label and alias(host) == (row["host"], folder):
            return host

    return None


# Codex on a server goes on from what it has in memory: say so when the account's Codex there holds
# the thread and another one has written to it since. The row's host is the alias it opens through.
def behind(row, label):

    server, folder = alias(row["host"])

    return (f"Codex of {label} on {server} still has this thread in memory from before; it will not see what was added since"
            if row["id"] in (heard(server).get("stale") or {}).get(folder, []) else "")


# Codex lets one process write a thread, so another account's Codex that has a server thread open
# keeps a new one out: it has to be closed there first. Gives (why not, warning, a step to take
# first). A folder that keeps its locks apart (see ASK) is not kept out, and both would write the
# thread. A Codex that holds it with nothing going on there (no app heard from, no command, no
# turn) is restarted to let go (see FREE), asked twice; the default one is left alone.
def taken(row, label):

    server, folder = alias(row["host"])
    said, others = heard(server), " and ".join(one for one in row.get("held") or [] if one != label)

    if not others or label in (row.get("held") or []):
        return "", "", None

    if folder in (said.get("loose") or []):
        return "", f"the Codex of {others} on {server} has this thread open too, and nothing keeps {label}'s out: both would write it", None

    keepers = [name for name, ids in (said.get("holds") or {}).items() if row["id"] in ids]
    idle = all(name and not (said.get("live") or {}).get(name) and not (said.get("jobs") or {}).get(name) for name in keepers)

    if keepers and idle and row["state"] != "busy":
        return "", f"the Codex of {others} on {server} holds this thread with nothing going on there: this restarts it to let go", dict(
            argv=[*SSH, server, "python3", "-", *keepers], input=FREE, wait=120)

    return f"open in the Codex of {others} on {server}: close it there first (it lets go about a minute later)", "", None


# What keeps a thread taken may be such a leftover (see REAP): end the dead app connections of the
# accounts whose Codex holds it, and say so when there were any.
def swept(row, label, name):

    server, _ = alias(row["host"])
    others = [one for one in row.get("held") or [] if one != label]
    folders = [folder or "default" for folder, account in (heard(server).get("homes") or {}).items() if name(account) in others]
    ended = 0

    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        ended = int(subprocess.run([*SSH, server, "python3", "-", *folders], input=REAP, capture_output=True, text=True, timeout=20).stdout.strip() or 0) if folders else 0

    return (f"ended {ended} dead app connection{'s' * (ended > 1)} of {' and '.join(others)} on {server}: "
            "it lets go in about a minute, then try again") if ended else ""


# A session on another machine is reached over SSH only when that machine is an SSH host: a Codex
# thread in one of the app's own remote environments opens in the app and nowhere else.
def reachable(row): return row["host"] == LOCAL or row["agent"] == "Claude" or str(row.get("link")).startswith("remote-ssh")


# Where a session can open as one account. Its own account: anywhere but where it is now. A Codex
# thread goes with another Codex account to that account's app or CLI (on a server: when the
# account is signed in there), and on this machine to VS Code for the account VS Code runs as.
# Anything else starts as a new CLI session from a note.
def places(row, kind, label, name):

    if not reachable(row):
        return ["App"] if kind == row["agent"] and label == member(row) and row["via"] != "App" else []

    if kind == row["agent"] and label == member(row):
        return [way for way in ("App", "CLI", "VS Code") if way != row["via"] and (way != "App" or kind == "Codex" or row.get("app"))]

    if kind == row["agent"] == "Codex" and row["host"] != LOCAL:
        return ["App", "CLI"] if door(row, label, name) else ["App"]

    if kind == row["agent"] == "Codex":
        desk = signed_in(HOME / ".codex")

        return ["App", "CLI", *["VS Code"] * bool(desk and name(desk) == label)]

    return ["CLI"]


# Hand a Codex thread to another account: open it in a profile signed in as that account, in that
# account's app, its CLI or VS Code. None means nobody is signed in as that account yet.
def transfer(row, label, name, way="App"):

    if row["host"] != LOCAL:
        return far_transfer(row, label, name, way)

    home = seat(row, label, name, HOME / ".codex" if way == "VS Code" else None)

    if home is None or isinstance(home, str):
        return home

    if way == "VS Code":
        return vscode(dict(row, profiles=["default"]))

    if way == "CLI":
        here = row["cwd"] if row["cwd"] and os.path.isdir(row["cwd"]) else None

        return dict(argv=[codex_bin(), "resume", row["id"]], cwd=here, env={"CODEX_HOME": str(home)}, warn="") if codex_bin() else "codex CLI not found"

    return dict(go=codex_app(home, link(row)), where=f"the Codex app as {label}" + reach(home, row), warn="")


# Each Codex folder on a server keeps its own names, and its app shows a thread it has no name for
# by its first words. The step that takes a thread's name along to the folder it is about to open
# in (the row's host is that folder's alias), when the folder has not got it; else None.
def named(row):

    server, folder = alias(row["host"])
    title = (heard(server).get("names") or {}).get(row["id"])

    if not title or row["id"] not in (heard(server).get("lacks") or {}).get(folder, []):
        return None

    return dict(argv=[*SSH, server, "python3", "-", base64.b64encode(json.dumps([folder, row["id"], title]).encode()).decode()], input=NAME)


# A thread on a server stays there: another account takes it through its own SSH alias, as the
# Codex folder of that account on the server, which shares the session logs of the others.
def far_transfer(row, label, name, way):

    # A server nobody has asked lately (no thread used there this week) is asked now.
    if not heard(row["host"]).get("homes") and reachable(row):
        far_poll([row["host"]])

    host = door(row, label, name)

    if not host:
        return f"{label} is not signed in on {row['host']}" if heard(row["host"]).get("homes") else f"no word yet from {row['host']} on who is signed in there"

    if row["state"] == "busy":
        return "a turn is still running; another account can take it when it finishes"

    row = dict(row, host=host)
    block, warn, free = taken(row, label)

    # Dead app connections go first: without them a Codex lets go by itself.
    ended = swept(row, label, name) if block or free else ""

    if ended or block:
        return ended or block

    if way == "CLI":
        go = f"cd {shlex.quote(row['cwd'])} && " if row["cwd"] else ""

        # The account's own app there has it open: its CLI is another process, and Codex keeps that out.
        warn = warn or (f"the Codex of {label} on {alias(host)[0]} has this thread open in its app: a CLI is kept out until it is closed there"
                        if label in (row.get("held") or []) else "")

        return dict(argv=["ssh", "-t", host, f'{go}exec "$SHELL" -lic {shlex.quote(shlex.join(["codex", "resume", row["id"]]))}'],
                    cwd=None, env={}, warn=warn or behind(row, label), first=[step for step in (free, named(row)) if step])

    # The app is the one signed in as that account on this machine; none yet means a sign-in window first.
    home = next(iter(holders(label, name)), None)

    return home and dict(go=codex_app(home, link(row)), where=f"the Codex app as {label}" + reach(home, row), warn=warn or behind(row, label),
                         first=[step for step in (free, named(row)) if step])


# Hand a session to the other agent, or to another account, as a new session: ds_handoff.py
# writes down what was said and the new CLI, in the session's folder, starts by reading that note.
# For a session on a server both happen there, in one SSH session, as whoever is signed in on it.
def handoff(row, kind, home):

    script, source, cli = Path(__file__).with_name("ds_handoff.py"), row["agent"].lower(), kind.lower()

    ask = (f'Read ~/.cache/ds/handoff/{row["id"]}.md (in the home folder): it is the transcript of the {row["agent"]} session '
           f'"{row["title"]}", which is being handed over to you. Reply with a short summary of where the work stands and '
           "what was about to happen next, then wait for the user. Change nothing until asked.")

    if not reachable(row):
        return "this session lives in the app's own remote environment: it opens only in the app"

    if row["host"] != LOCAL:
        go = f"cd {shlex.quote(row['cwd'])} && " if row["cwd"] else ""
        note = f"python3 -c {shlex.quote(script.read_text())} {source} {row['id']} {shlex.quote(row['title'])}"

        return dict(argv=["ssh", "-t", row["host"], f'{note} && {go}exec "$SHELL" -lic {shlex.quote(shlex.join([cli, ask]))}'],
                    cwd=None, env={}, warn="")

    # The log is read from the profile holding the newest copy (Codex) or the install of the row (Claude).
    binary = shutil.which("claude") if kind == "Claude" else codex_bin()
    newest = max(row.get("homes") or [("", "", "", 0)], key=lambda one: one[3])[1]
    logs = {"CODEX_HOME": newest} if source == "codex" else {"CLAUDE_CONFIG_DIR": row.get("home") or str(HOME / ".claude")}

    if not binary or not all(logs.values()) or row["id"].startswith("local_"):
        return "no local log of this session" if binary else f"{cli} CLI not found"

    made = subprocess.run([sys.executable, str(script), source, row["id"], row["title"]], capture_output=True, text=True,
                          env={**os.environ, **logs})

    if made.returncode:
        return made.stderr.strip() or "could not write the hand-over note"

    return dict(argv=[binary, ask], cwd=row["cwd"] if row["cwd"] and os.path.isdir(row["cwd"]) else str(HOME), warn="",
                env={{"Claude": "CLAUDE_CONFIG_DIR", "Codex": "CODEX_HOME"}[kind]: str(home)} if home else {})


# VS Code: its window on the session's folder (over Remote-SSH for a server), then a link that its
# Claude or Codex extension opens the session with. The extensions run as the default installs.
def vscode(row):

    code, far = shutil.which("code"), row["host"] != LOCAL
    known = any((HOME / ".claude/projects").glob(f"*/{row['id']}.jsonl")) if row["agent"] == "Claude" else "default" in row["profiles"]

    if not code or not (far or known):
        return "VS Code's own account has no copy of this session" if code else "the code command is not on PATH"

    folder = [code, "--remote", f"ssh-remote+{row['host']}", row["cwd"] or "/"] if far else [code, row["cwd"] or str(HOME)]
    link = f"vscode://anthropic.claude-code/open?session={row['id']}" if row["agent"] == "Claude" else f"vscode://openai.chatgpt/local/{row['id']}"

    return dict(go=["sh", "-c", f"({shlex.join(folder)} && sleep 2 && open {shlex.quote(link)}) >/dev/null 2>&1 &"], where="VS Code",
                warn="a turn is running elsewhere; this starts a second copy" if row["state"] == "busy" else "")


# Inside tmux a CLI gets a tmux session of its own: the client moves to it and comes back here
# when the CLI ends. With no plan it only goes to that session if it is already open. A tag
# (another account or agent) names a session apart from the one the row itself opens in.
def tmux_session(row, plan=None):

    name = "ds-" + (re.sub(r"[^\w-]+", "-", row["title"]).strip("-")[:20] or "session") + "-" + row["id"][:4]
    name += "-" + re.sub(r"[^\w-]+", "-", row["tag"]).strip("-").lower() if row.get("tag") else ""

    if subprocess.run(["tmux", "has-session", "-t", "=" + name], capture_output=True).returncode:
        if not plan:
            return ""

        here = subprocess.run(["tmux", "display-message", "-p", "#S"], capture_output=True, text=True).stdout.strip()
        inner = shlex.join((["env", *[f"{key}={value}" for key, value in plan["env"].items()]] if plan["env"] else []) + plan["argv"])

        # The "=" is quoted on its own: zsh would take a bare =name for a command to look up.
        after = f"|| {{ echo 'ds: ended with an error; press Enter'; read line; }}; tmux switch-client -t '='{shlex.quote(here)}"
        subprocess.run(["tmux", "new-session", "-d", "-s", name, *(["-c", plan["cwd"]] if plan["cwd"] else []), f"{inner} {after}"], check=False)

    subprocess.run(["tmux", "switch-client", "-t", "=" + name], check=False)

    return name


# A CLI opens in a new Terminal window on the right half of the screen, started from a throwaway
# .command file (no automation permission); it closes itself when the CLI ends cleanly.
def window(plan):

    run = PROBE / "run"
    run.mkdir(parents=True, exist_ok=True)

    for old in run.glob("*.command"):
        if time.time() - old.stat().st_mtime > DAY:
            old.unlink(missing_ok=True)

    place = ""

    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        frame = json.loads(subprocess.run(["osascript", "-l", "JavaScript", "-e", """ObjC.import("AppKit");
            var s = $.NSScreen.mainScreen, f = s.frame, v = s.visibleFrame;
            JSON.stringify([v.origin.x + v.size.width / 2, f.size.height - v.origin.y - v.size.height,
                            v.size.width / 2, v.size.height])"""], capture_output=True, text=True, timeout=5).stdout)

        place = "printf '\\033[3;%d;%dt\\033[4;%d;%dt'\n" % (frame[0], frame[1], frame[3], frame[2])

    inner = (f"cd {shlex.quote(plan['cwd'])} && " if plan["cwd"] else "") + "exec " + shlex.join(
        (["env", *[f"{key}={value}" for key, value in plan["env"].items()]] if plan["env"] else []) + plan["argv"])

    script = run / f"{int(time.time() * 1000)}.command"

    script.write_text(f"""#!/bin/sh
{place}clear
"${{SHELL:-/bin/zsh}}" -lic {shlex.quote(inner)}
code=$?
[ $code -eq 0 ] && osascript -e 'tell application "Terminal" to close (every window whose tty is "'"$(tty)"'") saving no' >/dev/null 2>&1 &
exit $code
""")

    script.chmod(0o755)
    subprocess.run(["open", "-a", "Terminal", str(script)], check=False)
