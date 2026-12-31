"""ds: Codex and Claude Code sessions, read from the apps' own local metadata."""

import collections, contextlib, functools, json, os, re, socket, sqlite3, subprocess, time
from pathlib import Path

HOME = Path.home()
LOCAL = socket.gethostname().split(".")[0]
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
CODEX_VIA = {"Codex Desktop": "App", "codex_work_desktop": "App", "codex_vscode": "VS Code", "codex_cli_rs": "CLI"}
CLAUDE_VIA = {"claude-desktop": "App", "claude-vscode": "VS Code", "cli": "CLI"}
# The Claude usage check runs from its own folder, so its short-lived process can be told apart.
PROBE = HOME / ".cache/ds"
DAY, WEEK = 86400, 604800

# One SSH connection per server, shared and kept ten minutes, so asking again is not a new sign-in.
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "ControlMaster=auto", "-o", f"ControlPath={PROBE}/ssh/%C",
       "-o", "ControlPersist=600"]

# Run on a server, as the signed-in user; it only reads. Says, for every Codex folder there (the
# default one is ""): the account it is signed in as, the turns in progress, the names given to
# threads (each folder keeps its own; the newest wins) with the threads a folder has no such name
# for, the threads its server process has in memory in an older state (it holds the session
# log open for writing, and the log has grown past where it wrote last: another folder's Codex
# has gone on with the thread), the threads its Codex has open (Codex locks a thread for the one
# process that writes it), the folders that share session logs but keep those locks apart, where
# a second Codex is not kept out, and what uses its Codex: the app connections heard from in
# five minutes, and the commands running under it.
ASK = '''import glob, json, os, re, sqlite3, subprocess, time
root = os.path.expanduser("~")
folder = lambda home: "" if home == root + "/.codex" else home.split("/")[-2]
said, own, locks = dict(busy=set(), homes={}, stale={}, names={}, holds={}, loose=set(), live={}, jobs={}), {}, {}
sockets = subprocess.run(["ss", "-tnio"], capture_output=True, text=True).stdout

for home in [root + "/.codex"] + glob.glob(root + "/.codex-profiles/*/codex"):
    try:
        said["homes"][folder(home)] = json.load(open(home + "/auth.json"))["tokens"]["account_id"]
    except (OSError, ValueError, KeyError, TypeError):
        pass

    try:
        lines = open(home + "/session_index.jsonl", encoding="utf-8").read().splitlines()
    except (OSError, ValueError):
        lines = []

    for line in lines:
        try:
            one = json.loads(line)
            own.setdefault(folder(home), {})[one["id"]] = one["thread_name"]

            if one["thread_name"] and str(one["updated_at"]) >= said["names"].get(one["id"], ("",))[0]:
                said["names"][one["id"]] = (str(one["updated_at"]), one["thread_name"])
        except (ValueError, KeyError, TypeError):
            pass

    try:
        con = sqlite3.connect("file:" + home + "/thread_history_1.sqlite?mode=ro", uri=True, timeout=3)
        said["busy"].update(row[0] for row in con.execute("""SELECT thread_id FROM thread_turns t
            WHERE status = 'inProgress' AND started_at > ? AND rollout_ordinal =
                  (SELECT MAX(rollout_ordinal) FROM thread_turns WHERE thread_id = t.thread_id)""", (time.time() - 21600,)))
    except sqlite3.Error:
        pass

    # This folder's lock files, by what the kernel calls them.
    try:
        for name in os.listdir(home + "/thread-writer-locks"):
            mark = os.stat(home + "/thread-writer-locks/" + name)
            locks[os.major(mark.st_dev), os.minor(mark.st_dev), mark.st_ino] = name[:36]
    except OSError:
        pass

    # Session logs shared with the default folder, locks not: a second Codex is not kept out here.
    same = lambda part: os.path.realpath(home + part) == os.path.realpath(root + "/.codex" + part)

    if folder(home) and same("/sessions") and not same("/thread-writer-locks"):
        said["loose"].add(folder(home))

# Who holds each lock: a Codex process, and through its folder an account.
for line in open("/proc/locks"):
    try:
        pid, (major, minor, node) = line.split()[4], line.split()[5].split(":")
        name = locks[int(major, 16), int(minor, 16), int(node)]

        env = open("/proc/%s/environ" % pid, "rb").read().decode("utf-8", "replace").split("\\0")
        home = next((item[11:] for item in env if item.startswith("CODEX_HOME=")), root + "/.codex")

        if re.fullmatch("[0-9a-f-]{36}", name):
            said["holds"].setdefault(folder(home), set()).add(name)
    except (OSError, ValueError, KeyError, IndexError):
        pass

for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        if os.stat("/proc/" + pid).st_uid != os.getuid() or b"app-server" not in open("/proc/%s/cmdline" % pid, "rb").read():
            continue

        env = open("/proc/%s/environ" % pid, "rb").read().decode("utf-8", "replace").split("\\0")
        home = next((item[11:] for item in env if item.startswith("CODEX_HOME=")), root + "/.codex")

        files = os.listdir("/proc/%s/fd" % pid)
    except OSError:
        continue

    # An app's connection counts while its app is heard from; a Codex's own children are commands it runs.
    if b"app-server\\0proxy" in open("/proc/%s/cmdline" % pid, "rb").read():
        peer = ":".join(next((item[15:] for item in env if item.startswith("SSH_CONNECTION=")), "- -").split()[:2])
        quiet = re.search(re.escape(peer) + r"\\s[^\\n]*\\n[^\\n]*lastrcv:(\\d+)", sockets)
        said["live"][folder(home)] = said["live"].get(folder(home), 0) + (not quiet or int(quiet.group(1)) < 300000)
    else:
        kids = subprocess.run(["pgrep", "-P", pid], capture_output=True, text=True).stdout.split()
        said["jobs"][folder(home)] = sum("codex-code-mode" not in open("/proc/%s/cmdline" % kid, "rb").read().decode("utf-8", "replace") for kid in kids if os.path.exists("/proc/" + kid))

    for fd in files:
        try:
            hit = re.search(r"rollout-.*-([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\\.jsonl$", os.readlink("/proc/%s/fd/%s" % (pid, fd)))
            info = dict(re.findall(r"(flags|pos):\\s*(\\d+)", open("/proc/%s/fdinfo/%s" % (pid, fd)).read())) if hit else dict(flags="0", pos="0")

            if int(info["flags"], 8) & 3 and int(info["pos"]) < os.stat("/proc/%s/fd/%s" % (pid, fd)).st_size:
                said["stale"].setdefault(folder(home), set()).add(hit.group(1))

            # Codex's own record of turns falls behind on a long thread: the log written within half
            # an hour whose last turn has begun and not ended is a turn in progress too.
            if int(info["flags"], 8) & 3 and time.time() - os.stat("/proc/%s/fd/%s" % (pid, fd)).st_mtime < 1800:
                with open("/proc/%s/fd/%s" % (pid, fd), "rb") as log:
                    log.seek(max(0, os.stat("/proc/%s/fd/%s" % (pid, fd)).st_size - 4000000))
                    marks = [line[:600] for line in log.read().split(b"\\n") if b"task_started" in line[:600] or b"task_complete" in line[:600] or b"turn_aborted" in line[:600]]

                if marks and b"task_started" in marks[-1]:
                    said["busy"].add(hit.group(1))
        except (OSError, ValueError, KeyError, AttributeError):
            pass

names = {tid: name for tid, (_, name) in said["names"].items()}
lacks = {name: sorted(tid for tid in names if own.get(name, {}).get(tid) != names[tid]) for name in said["homes"]}
print(json.dumps(dict(busy=sorted(said["busy"]), homes=said["homes"], names=names, lacks=lacks, loose=sorted(said["loose"]),
                      live=said["live"], jobs=said["jobs"],
                      stale={name: sorted(ids) for name, ids in said["stale"].items()},
                      holds={name: sorted(ids) for name, ids in said["holds"].items()})))
'''


def loads(text):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return {}


# A JSON object from a file; anything else, or nothing readable, is {}.
def read_json(path):

    with contextlib.suppress(OSError, ValueError):
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}

    return {}


def query(path, sql):

    with contextlib.suppress(sqlite3.Error), contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
        return db.execute(sql).fetchall()

    return []


# Account names stay outside the repo: {"<account id or its first 8 chars>": "Name"}.
def names(): return {str(key): value for key, value in read_json(HOME / ".config/ds/accounts.json").items() if isinstance(value, str)}


def namer():

    known = names()

    return lambda account: known.get(account) or known.get(account[:8]) or account[:8]


# The account behind each of the Codex app's per-account setting scopes.
def owners(state):
    return {scope: loads(value).get("accountId") for scope, key, value in state
            if key == "local-document-identity" and isinstance(loads(value), dict)}


# Rank the accounts that touched a thread: last activity (ms) > creator (1) > any mention (0).
def codex_touches(root):

    seen = {}

    state = query(root / ".codex-global-state.sqlite",
                  "SELECT scope, key, value FROM settings WHERE scope LIKE 'electron-owner-atoms:%'")

    owner = owners(state)

    for scope, key, value in state:
        account = owner.get(scope)

        if not account:
            continue

        pairs = [(loads(pair), ms) for pair, ms in (loads(value) or {}).items()] if key == "thread-user-activity-times-v1" else []
        times = {pair[1]: ms for pair, ms in pairs if isinstance(pair, list) and len(pair) == 2}

        for tid in {*UUID.findall(key), *UUID.findall(str(value)), *times}:
            hit = seen.setdefault(tid, {})
            hit[account] = max(hit.get(account, 0), times.get(tid, 0))

    for tid, account in query(root / "state_5.sqlite",
                              "SELECT id, creator_account_id FROM threads WHERE creator_account_id IS NOT NULL"):
        hit = seen.setdefault(tid, {})
        hit[account] = max(hit.get(account, 0), 1)

    return seen


def profiles(): return [("default", HOME / ".codex")] + [(p.parent.name, p) for p in sorted(HOME.glob(".codex-profiles/*/codex"))]


# Only the account id is taken from auth.json; tokens are never kept or shown.
def signed_in(root): return (read_json(root / "auth.json").get("tokens") or {}).get("account_id")


# An SSH alias may stand for one account on a server: "<server>-<name>" that sends LC_CODEX_ACCOUNT=<name>,
# which the server turns into that account's Codex folder (see README). Gives the server's own
# alias and that folder name; any other alias stands for itself.
@functools.lru_cache(maxsize=None)
def alias(host):

    said = ""

    with contextlib.suppress(OSError, subprocess.SubprocessError):
        said = subprocess.run(["ssh", "-G", host], capture_output=True, text=True, timeout=5).stdout if re.fullmatch(r"\w[\w.-]*", host) else ""

    name = re.search(r"(?im)^setenv\s.*\bLC_CODEX_ACCOUNT=([a-z0-9-]+)", said)
    name = name.group(1) if name else ""

    return (host[:-len(name) - 1], name) if name and host.endswith("-" + name) and len(host) > len(name) + 1 else (host, "")


# One row per Codex thread, merged across profiles and SSH aliases of the same host.
def codex(name):

    rows, touched, hidden, busy = {}, {}, set(), set()

    for profile, root in profiles():
        for tid, hit in codex_touches(root).items():
            mine = touched.setdefault(tid, {})

            for account, rank in hit.items():
                mine[account] = max(mine.get(account, 0), rank)

        local = query(root / "state_5.sqlite", """
            SELECT id, COALESCE(NULLIF(name, ''), NULLIF(preview, ''), 'Untitled'), cwd, originator,
                   updated_at, source, 'local', archived OR attached_thread_parent_id IS NOT NULL, COALESCE(name, '') != ''
            FROM threads""")

        hidden |= {row[0] for row in local if row[7]}
        signed = signed_in(root)

        listed = query(root / "sqlite/codex.db", """
            SELECT thread_id, display_title, cwd, originator, source_updated_at, source_kind, host_id, 0, 0
            FROM local_thread_catalog WHERE missing_candidate = 0 AND source_kind != 'chatgpt'""")

        # The newest turn still in progress within six hours counts as busy.
        busy |= {row[0] for row in query(root / "thread_history_1.sqlite", f"""
            SELECT thread_id FROM thread_turns t
            WHERE status = 'inProgress' AND started_at > {time.time() - 21600:.0f}
              AND rollout_ordinal = (SELECT MAX(rollout_ordinal) FROM thread_turns WHERE thread_id = t.thread_id)""")}

        for tid, title, cwd, origin, updated, source, host, _, named in local + listed:
            row = rows.setdefault(tid, dict(id=tid, agent="Codex", via="-", hosts=[], profiles=[], homes=[],
                                            updated=0, title="Untitled", cwd=None, state="", pid=None, named=(-1, 0)))

            # The aliases of a server's accounts count as that server.
            sort, _, machine = host.partition(":")
            machine = LOCAL if host == "local" else alias(machine)[0] if sort.startswith("remote-ssh") else machine

            if machine not in row["hosts"]:
                row["hosts"].append(machine)
                row.setdefault("link", "" if host == "local" else f"{sort}:{machine}")

            if profile not in row["profiles"]:
                row["profiles"].append(profile)

            row["via"] = CODEX_VIA.get(origin) or ("CLI" if source == "cli" else row["via"])

            if (updated or 0) >= row["updated"]:
                row.update(cwd=cwd or row["cwd"], updated=updated or 0)

            # A name given in one profile beats the first words of the thread shown by a copy elsewhere.
            if title and (named, updated or 0) >= row["named"]:
                row.update(title=title, named=(named, updated or 0))

        # Each profile keeps its own copy of a thread, and the copies drift apart: note every one.
        for item in local:
            rows[item[0]]["homes"].append((profile, str(root), name(signed) if signed else "", item[4] or 0))

    rows = {tid: row for tid, row in rows.items() if tid not in hidden}

    # Turns in progress on servers, as far_poll last heard from them (three minutes at most).
    heard = [one for one in read_json(PROBE / "remote.json").values() if isinstance(one, dict)]
    busy |= {tid for one in heard if time.time() - one.get("seen", 0) < 180 for tid in one.get("busy", [])}

    # A thread on a server is listed by each account's app under what that account's Codex folder
    # there calls it, a name or just its first words: the name the server knows comes first.
    named = {tid: title for one in heard for tid, title in (one.get("names") or {}).items() if isinstance(title, str)}

    # The account whose Codex has a server thread open there is the one it runs as, whichever app
    # it was typed into: that account goes first. A folder with an old state in memory goes last.
    held = {}

    for one in heard:
        homes, stale = one.get("homes") or {}, one.get("stale") or {}

        for folder, ids in (one.get("holds") or {}).items() if time.time() - one.get("seen", 0) < 600 else []:
            for tid in ids:
                held.setdefault(tid, []).append((tid in stale.get(folder, []), name(homes.get(folder) or folder or "default")))

    held = {tid: list(dict.fromkeys(who for _, who in sorted(found))) for tid, found in held.items()}

    for tid, row in rows.items():
        hit = touched.get(tid, {})

        # Typed into from the desktop app at some point: show App, wherever it was started. (The time
        # of that input says little: a long turn or a reopened thread is updated hours after it.)
        app = max(hit.values(), default=0) > 1

        used = [name(a) for a in sorted(hit, key=lambda a: -hit[a])]
        open_in = held.get(tid, []) if row["hosts"][0] != LOCAL else []

        row.update(accounts=open_in + [one for one in used if one not in open_in], held=open_in, made=row["via"],
                   title=named.get(tid, row["title"]), via="App" if app else row["via"], host=row["hosts"][0],
                   state="busy" if tid in busy else "")

    return list(rows.values())


def alive(pid):
    try:
        return os.kill(pid, 0) is None
    except (OSError, TypeError) as error:
        return isinstance(error, PermissionError)


# Claude installs as (app data, CLI config, CLI state file): the default one, then extra
# profiles kept at ~/.claude-profiles/<name>/{desktop,claude} for a second signed-in app.
def claude_homes():

    homes = [(HOME / "Library/Application Support/Claude", HOME / ".claude", HOME / ".claude.json")]

    return homes + [(p / "desktop", p / "claude", p / "claude/.claude.json") for p in sorted(HOME.glob(".claude-profiles/*"))]


# How many commands each Claude process is running: the shells it started for them, which load its shell snapshot.
def commands():

    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        listed = subprocess.run(["ps", "-axww", "-o", "ppid=,command="], capture_output=True, text=True, timeout=5).stdout

        return collections.Counter(int(line.split(None, 1)[0]) for line in listed.splitlines() if "/shell-snapshots/" in line)

    return {}


# Desktop sessions come from the app's metadata; live state, VS Code and CLI from the process registry.
def claude(name):

    rows, by_cli, seats, running = {}, {}, {}, commands()

    for data, conf, note in claude_homes():
        home = None if conf == HOME / ".claude" else str(conf)
        me = (read_json(note).get("oauthAccount") or {}).get("accountUuid")

        for path in (data / "claude-code-sessions").glob("*/*/local_*.json"):
            meta = read_json(path)

            if not meta.get("sessionId") or meta.get("isArchived") or meta.get("transcriptUnavailable"):
                continue

            host = (meta.get("sshConfig") or {}).get("sshHost") or (meta.get("remoteTarget") or {}).get("sshHost") or LOCAL

            row = dict(id=meta.get("cliSessionId") or meta["sessionId"], agent="Claude", via="App", host=host,
                       hosts=[host], title=meta.get("title") or "Untitled", cwd=meta.get("cwd"), state="",
                       pid=None, profiles=[], accounts=[name(path.parent.parent.name)], home=home,
                       app=meta["sessionId"], updated=(meta.get("lastActivityAt") or meta.get("createdAt") or 0) / 1000)

            # Only the install signed in as a record's account can show it: note where each account has it.
            if path.parent.parent.name == me:
                seats[meta["sessionId"], row["accounts"][0]] = home

            # A session copied between accounts or profiles keeps the record that was used last.
            if rows.get(meta["sessionId"], {"updated": -1})["updated"] < row["updated"]:
                rows[meta["sessionId"]] = by_cli[row["id"]] = row

        for path in (conf / "sessions").glob("*.json"):
            meta = read_json(path)
            sid = meta.get("sessionId")

            if not sid or not alive(meta.get("pid")) or meta.get("cwd") == str(PROBE):
                continue

            via = CLAUDE_VIA.get(meta.get("entrypoint"), "-")
            row = rows.get(meta.get("hostSessionId")) or by_cli.get(sid)

            if not row:
                row = rows[sid] = dict(id=sid, agent="Claude", via=via, host=LOCAL, hosts=[LOCAL], title="Untitled",
                                       cwd=meta.get("cwd"), updated=0, profiles=[], home=home,
                                       accounts=[name(me)] if me else [])

            if via != "App" or row["title"] == "Untitled":
                row.update(via=via, title=meta.get("name") or row["title"])

            # A running session is being used by whoever this install is signed in as.
            if me:
                row["accounts"] = [name(me)] + [other for other in row["accounts"] if other != name(me)]

            row.update(state=meta.get("status") or "idle", pid=meta.get("pid"),
                       updated=max(row["updated"], (meta.get("updatedAt") or 0) / 1000))

            # A turn that is over may have left commands running in the background.
            if row["state"] == "idle" and running.get(meta.get("pid")):
                row.update(state="tasks", jobs=running[meta["pid"]])

    # An app session opens in the app of the account shown on its row, when that app has its record.
    for row in rows.values():
        key = (row.get("app"), member(row))
        row.update(own=key in seats, home=seats.get(key, row["home"]))

    return list(rows.values())


def collect():

    name = namer()
    rows = codex(name) + claude(name)

    for row in rows:
        row["title"] = " ".join(str(row["title"]).split()) or "Untitled"

    return rows


# The servers worth asking: reached over SSH, with a Codex thread touched this week.
def far_hosts(rows):

    return sorted({row["host"] for row in rows if row["agent"] == "Codex" and str(row.get("link")).startswith("remote-ssh")
                   and time.time() - row["updated"] < WEEK and re.fullmatch(r"\w[\w.-]*", row["host"])})


# Ask each server in turn what its Codex is doing (see ASK). A server that does not answer keeps
# its last answer and is asked less often. The answers go to a file; true when a server was asked.
def far_poll(hosts):

    heard, asked = read_json(PROBE / "remote.json"), False
    (PROBE / "ssh").mkdir(parents=True, exist_ok=True, mode=0o700)

    for host in hosts:
        last = heard.get(host) or {}

        # Asked again in a minute; after no answer in two, or in ten once its last answer is that old.
        if time.time() - last.get("at", 0) < (50 if last.get("ok") else 120 if time.time() - last.get("seen", 0) < 600 else 600):
            continue

        said = None

        with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
            done = subprocess.run([*SSH, host, "python3", "-"], input=ASK, capture_output=True, text=True, timeout=20)

            said = json.loads((done.stdout.strip().splitlines() or ["null"])[-1]) if done.returncode == 0 else None

        # No answer: what the server said last stays (who is signed in there, the names), marked with
        # when it was said, so that what goes out of date (turns in progress, open threads) is dropped by age.
        if not isinstance(said, dict) or not said:
            heard[host], asked = dict(last, at=time.time(), ok=False), True
            continue

        heard[host], asked = dict(at=time.time(), seen=time.time(), ok=True, busy=said.get("busy") or [], homes=said.get("homes") or {},
                                  stale=said.get("stale") or {}, names=said.get("names") or {}, lacks=said.get("lacks") or {},
                                  holds=said.get("holds") or {}, loose=said.get("loose") or [], live=said.get("live") or {},
                                  jobs=said.get("jobs") or {}), True

    if asked:
        (PROBE / "remote.json").write_text(json.dumps(heard))

    return asked


# The account that used a session last.
def member(row): return row["accounts"][0] if row["accounts"] else "-"


# Open in the Codex of two accounts at once on its server: both would write it.
def clash(row): return len(row.get("held") or []) > 1


# Accounts of one agent share its sessions, so blocks go by agent; VS Code keeps its own list.
def block(row): return row["agent"] + (" · VS Code" if row["via"] == "VS Code" else "")


def project(row): return Path(row["cwd"]).name if row["cwd"] and Path(row["cwd"]) not in (HOME, HOME / "ORIG") else ""


def age(stamp, now):

    seconds = now - stamp

    if not stamp:
        return "-"

    for limit, unit, label in ((60, 1, "now"), (3600, 60, "m"), (86400, 3600, "h"), (604800, 86400, "d")):
        if seconds < limit:
            return label if unit == 1 else f"{int(seconds // unit)}{label}"

    return time.strftime("%m/%d", time.localtime(stamp))


# Blocks (or accounts) with the most sessions used lately come first: last day, then week, then newest.
def ranked(rows, now, label=block):

    score = {}

    for row in rows:
        day, week, last = score.get(label(row), (0, 0, 0))
        gap = now - row["updated"]
        score[label(row)] = (day + (gap < DAY), week + (gap < WEEK), max(last, row["updated"]))

    return sorted(score, key=lambda one: (one == "-", *(-value for value in score[one])))


def order(rows, mode):

    rank = {label: place for place, label in enumerate(ranked(rows, time.time()))}

    keys = {"newest": lambda r: -r["updated"],
            "app": lambda r: (r["agent"], r["via"], r["host"], -r["updated"]),
            "agent": lambda r: (rank[block(r)], -r["updated"])}

    return sorted(rows, key=keys[mode])
