"""ds: write a hand-over note from a session log: python3 ds_handoff.py <codex|claude> <session id> [title]."""

import glob, json, os, subprocess, sys


# The lines of a log, whether it is kept plain or compressed.
def lines(path):

    if not path.endswith(".zst"):
        return open(path, encoding="utf-8", errors="ignore")

    try:
        from compression import zstd
        return zstd.open(path, "rt", encoding="utf-8", errors="ignore")
    except ImportError:
        return subprocess.run(["zstd", "-dc", path], capture_output=True, text=True, errors="ignore").stdout.splitlines()


# The text of one message, without images, tool results and the wrappers put around what was typed.
def said(parts):

    parts = [dict(type="text", text=parts)] if isinstance(parts, str) else parts or []
    texts = [part.get("text") or "" for part in parts if isinstance(part, dict) and part.get("type") in ("input_text", "output_text", "text")]
    texts = [text.split("## My request:", 1)[-1].strip() for text in texts if not text.lstrip().startswith("<")]

    return "\n".join(text for text in texts if text)


# What the user and the agent said, oldest first, and the folder the session ran in.
def talk(agent, path):

    found, cwd = [], ""

    # Most of a long Codex log is tool calls and their output: there only the lines that can hold a
    # message or the folder are parsed (a Claude Code log keeps no fixed order of fields).
    keys = ('"type":"message"', '"session_meta"', '"turn_context"')

    for line in lines(path):
        if agent == "codex" and not any(key in line[:400] for key in keys):
            continue

        try:
            one = json.loads(line)
        except ValueError:
            continue

        if not isinstance(one, dict):
            continue

        if agent == "codex":
            item = one.get("payload") if isinstance(one.get("payload"), dict) else {}
            cwd = item.get("cwd") or cwd if one.get("type") in ("session_meta", "turn_context") else cwd
            who = item.get("role") if one.get("type") == "response_item" and item.get("type") == "message" else None
        else:
            item = one.get("message") if isinstance(one.get("message"), dict) else {}
            cwd = one.get("cwd") or cwd
            who = None if one.get("isMeta") or one.get("isSidechain") or one.get("isCompactSummary") else one.get("type")

        text = said(item.get("content")) if who in ("user", "assistant") else ""

        # Running commentary is left out: of the agent's messages in a row only the last one stays.
        if text and who == "assistant" and found and found[-1][0] == "assistant":
            found.pop()

        found += [(who, text[:4000] + " […]" * (len(text) > 4000))] if text else []

    return found, cwd


# The note keeps the first request and as many of the latest messages as fit.
def main(agent, thread, title=""):

    name = "Codex" if agent == "codex" else "Claude Code"

    home = (os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex") if agent == "codex" else
            os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"))

    where = ("sessions", "*", "*", "*", f"rollout-*{thread}.jsonl*") if agent == "codex" else ("projects", "*", f"{thread}.jsonl")
    logs = sorted(glob.glob(os.path.join(home, *where)), key=os.path.getmtime)

    if not logs:
        sys.exit(f"ds: no {name} log for {thread} under {home}")

    found, cwd = talk(agent, logs[-1])
    room, kept = 60000 - len(found[0][1]) if found else 0, []

    for who, text in reversed(found[1:]):
        if room < len(text):
            break

        room, kept = room - len(text), [(who, text)] + kept

    note = os.path.expanduser(f"~/.cache/ds/handoff/{thread}.md")
    os.makedirs(os.path.dirname(note), exist_ok=True)

    with open(note, "w", encoding="utf-8") as out:
        out.write(f"# Hand-over from {name}: {title or thread}\n\nFolder: {cwd or '-'}\nLog: {logs[-1]}\n\n"
                  f"What the user and {name} said, oldest first. Tool calls, their output and images are left out.\n")

        for place, (who, text) in enumerate(found[:1] + kept):
            out.write(f"\n[{len(found) - 1 - len(kept)} messages in between are left out]\n" if place == 1 and len(kept) < len(found) - 1 else "")
            out.write(f"\n## {'User' if who == 'user' else name}\n\n{text}\n")

    print(note)


if __name__ == "__main__":
    main(*sys.argv[1:4])
