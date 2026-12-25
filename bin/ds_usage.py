"""ds: plan usage per account, asked from the Codex and Claude CLIs themselves."""

import calendar, contextlib, json, os, re, select, subprocess, threading, time

from ds_open import codex_bin
from ds_sessions import DAY, HOME, PROBE, claude_homes, loads, owners, profiles, query, read_json, signed_in

# Rate-limit snapshots near the end of a Codex session log: [(time, limits)]. Nothing else is read from it.
TAILS = {}


def snapshots(path):

    try:
        stat = os.stat(path)
    except (OSError, TypeError):
        return []

    key = (stat.st_size, stat.st_mtime)

    if TAILS.get(path, (None,))[0] != key:
        found = []

        with open(path, "rb") as log:
            log.seek(max(0, stat.st_size - 1_000_000))

            for line in log.read().decode("utf-8", "ignore").splitlines():
                if '"token_count"' not in line or '"rate_limits":{' not in line or len(line) > 20000:
                    continue

                event = loads(line)
                limits = (event.get("payload") or {}).get("rate_limits") if isinstance(event, dict) else None

                try:
                    at = calendar.timegm(time.strptime(str(event["timestamp"])[:19], "%Y-%m-%dT%H:%M:%S"))
                except (KeyError, TypeError, ValueError):
                    continue

                if isinstance(limits, dict):
                    found.append((at, limits))

        TAILS[path] = (key, found)

    return TAILS[path][1]


# Usage per Codex account. The turn right after an account's last activity on a thread shows which
# limit is its own (plan and reset time); the newest reading of that limit in any local log is shown.
def usage(name):

    found, signed, readings, mine = {}, {}, {}, {}

    for _, root in profiles():
        signed.update({name(signed_in(root)): "Codex"} if signed_in(root) else {})
        logs = dict(query(root / "state_5.sqlite", "SELECT id, rollout_path FROM threads WHERE rollout_path IS NOT NULL"))

        state = query(root / ".codex-global-state.sqlite", """SELECT scope, key, value FROM settings
                      WHERE key IN ('local-document-identity', 'thread-user-activity-times-v1')""")

        owner, seen = owners(state), []

        for scope, key, value in state:
            for pair, ms in (loads(value) or {}).items() if key.startswith("thread") and owner.get(scope) else []:
                pair = loads(pair)

                if isinstance(pair, list) and len(pair) == 2 and isinstance(ms, (int, float)):
                    seen.append((ms / 1000, owner[scope], pair[1]))

        for path in logs.values():
            readings[path] = snapshots(path)

        for start, who, tid in sorted(seen, reverse=True):
            if tid not in logs or mine.get(who, (0,))[0] >= start:
                continue

            end = min([at for at, other, thread in seen if thread == tid and other != who and at > start],
                      default=start + 1800)

            first = next((limits for at, limits in readings[logs[tid]] if start - 60 <= at < min(end, start + 1800)), None)

            if first:
                mine[who] = (start, limit_id(first))

    # What the logs show is merged into the kept readings, so an account's card stays after its
    # log scrolls on; a live reading for the signed-in account is simply the newest one.
    for who, (_, key) in mine.items():
        hits = [(at, limits) for found_in in readings.values() for at, limits in found_in if limit_id(limits) == key]
        at, limits = max(hits, key=lambda hit: hit[0])

        if at > (LIVE.get(who) or {}).get("at", 0):
            LIVE[who] = dict(at=at, limits=limits)

    for who, live in LIVE.items():
        if isinstance(live, dict) and isinstance(live.get("limits"), dict):
            found[name(who)] = dict(agent="Codex", at=live.get("at", 0), windows=spans(live["limits"]))

    # Claude: the CLI's own reading for the default install; elsewhere the app's last usage sample
    # (5-hour and weekly percent, no reset time).
    for data, conf, note in claude_homes():
        who = read_json(note).get("oauthAccount") or {}

        if not who.get("accountUuid"):
            continue

        signed[name(who["accountUuid"])] = "Claude"

        samples = [one for one in read_json(data / "plan-usage-history.json").get("samples") or []
                   if isinstance(one, dict) and one.get("org") == who.get("organizationUuid") and one.get("t")]

        if conf == HOME / ".claude" and PLAN:
            found[name(who["accountUuid"])] = dict(PLAN, agent="Claude")
        elif samples:
            last = max(samples, key=lambda one: one["t"])

            found[name(who["accountUuid"])] = dict(agent="Claude", at=last["t"] / 1000, windows=[
                dict(label=label, share=float(last["u"][key]), resets=None)
                for key, label in (("fh", "5h"), ("sd", "week")) if key in (last.get("u") or {})])

    return found, signed


def spans(limits):

    found = []

    for window in (limits.get("primary"), limits.get("secondary")):
        if isinstance(window, dict):
            minutes = window.get("window_minutes", window.get("windowDurationMins"))

            found.append(dict(label={10080: "week", 300: "5h"}.get(minutes, f"{minutes}m"),
                              share=float(window.get("used_percent", window.get("usedPercent")) or 0),
                              resets=window.get("resets_at", window.get("resetsAt"))))

    return found


# Live Codex limits per account, asked from each profile's own app-server (no token is read here)
# and kept on disk, so an account's reading stays known after it signs out.
LIVE = {}


def codex_usage():

    binary = codex_bin()

    for _, root in profiles() if binary else []:
        try:
            PROBE.mkdir(parents=True, exist_ok=True)

            server = subprocess.Popen([binary, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, text=True, cwd=PROBE,
                                      env={**os.environ, "CODEX_HOME": str(root)})
        except OSError:
            continue

        def send(message):

            server.stdin.write(json.dumps(message) + "\n")
            server.stdin.flush()

        try:
            send({"id": 0, "method": "initialize", "params": {"clientInfo": {"name": "ds", "version": "1"}}})
            deadline = time.time() + 30

            while time.time() < deadline:
                if not select.select([server.stdout], [], [], 0.5)[0]:
                    continue

                line = server.stdout.readline()
                reply = loads(line) if line else None

                if not isinstance(reply, dict):
                    break

                if reply.get("id") == 0:
                    send({"method": "initialized"})
                    send({"id": 1, "method": "account/rateLimits/read"})
                elif reply.get("id") == 1:
                    result = reply.get("result") or {}

                    if result.get("accountId") and isinstance(result.get("rateLimits"), dict):
                        LIVE[result["accountId"]] = dict(at=time.time(), limits=result["rateLimits"])
                        FRESH.set()

                    break
        except (OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                server.stdin.close()
                server.wait(3)

            if server.poll() is None:
                server.kill()

    keep()


# Readings are merged with the ones on disk before saving, newest per account, so a second ds
# running at the same time never drops an account the first one knew.
def keep():

    for who, one in read_json(PROBE / "codex-limits.json").items():
        if isinstance(one, dict) and one.get("at", 0) > (LIVE.get(who) or {}).get("at", 0):
            LIVE[who] = one

    with contextlib.suppress(OSError):
        PROBE.mkdir(parents=True, exist_ok=True)
        (PROBE / "codex-limits.json").write_text(json.dumps(LIVE))


# Claude plan usage comes from the CLI's own /usage (no model call, no token handling here).
# The last reading is kept on disk so it shows at once on the next start.
PLAN, FRESH = {}, threading.Event()


def claude_usage():

    try:
        PROBE.mkdir(parents=True, exist_ok=True)

        reply = subprocess.run(["claude", "-p", "/usage", "--no-session-persistence", "--strict-mcp-config",
                                "--output-format", "json"], capture_output=True, text=True, timeout=60,
                               stdin=subprocess.DEVNULL, cwd=PROBE).stdout
    except (OSError, subprocess.SubprocessError):
        return

    reply = loads(reply)
    text = str(reply.get("result") or "") if isinstance(reply, dict) else ""

    windows = [dict(label=re.sub(r"^week \((.+)\)$", r"\1 week", label.replace(" (all models)", "").replace("session", "5h")),
                    share=float(share), resets=moment(rest))
               for label, share, rest in re.findall(r"^Current (.+?): (\d+)% used(.*)$", text, re.M)]

    if windows:
        PLAN.update(at=time.time(), windows=windows)
        FRESH.set()

        with contextlib.suppress(OSError):
            (PROBE / "claude-usage.json").write_text(json.dumps(PLAN))


# "resets Dec 23 at 11pm" or "resets 3:59pm", in local time -> epoch seconds.
def moment(text):

    hit = re.search(r"resets (?:([A-Z][a-z]{2}) (\d{1,2}) at )?(\d{1,2})(?::(\d{2}))?\s*(am|pm)", text)

    if not hit:
        return None

    month, day, hour, minute, half = hit.groups()
    now = time.localtime()
    clock = (int(hour) % 12 + 12 * (half == "pm"), int(minute or 0), 0, 0, 0, -1)

    if not month:
        when = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, *clock))
        return when if when > time.time() else when + DAY

    try:
        when = time.mktime((now.tm_year, time.strptime(month, "%b").tm_mon, int(day), *clock))
    except ValueError:
        return None

    return when if when > time.time() - DAY else time.mktime((now.tm_year + 1, time.strptime(month, "%b").tm_mon, int(day), *clock))


def limit_id(limits): return limits.get("plan_type"), (limits.get("primary") or {}).get("resets_at")


def lasting(seconds):

    days, hours, minutes = int(seconds // DAY), int(seconds % DAY // 3600), int(seconds % 3600 // 60)

    return f"{days}d {hours}h" if days else f"{hours}h {minutes}m" if hours else f"{minutes}m"
