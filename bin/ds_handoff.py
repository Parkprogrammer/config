"""ds: write a hand-over note from a Codex session log: python3 ds_handoff.py <thread id> [title]."""

import glob, json, os, subprocess, sys


# The lines of a log, whether Codex keeps it plain or compressed.
def lines(path):

    if not path.endswith(".zst"):
        return open(path, encoding="utf-8", errors="ignore")

    try:
        from compression import zstd
        return zstd.open(path, "rt", encoding="utf-8", errors="ignore")
    except ImportError:
        return subprocess.run(["zstd", "-dc", path], capture_output=True, text=True, errors="ignore").stdout.splitlines()


# The text of one message, without images and the wrappers the app puts around what was typed.
def said(parts):

    texts = [part.get("text") or "" for part in parts if isinstance(part, dict) and part.get("type") in ("input_text", "output_text")]
    texts = [text.split("## My request:", 1)[-1].strip() for text in texts if not text.lstrip().startswith("<")]

    return "\n".join(text for text in texts if text)


# What the user and Codex said, oldest first: the first request and as many of the latest messages as fit.
def main(thread, title=""):

    home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    logs = sorted(glob.glob(os.path.join(home, "sessions", "*", "*", "*", f"rollout-*{thread}.jsonl*")), key=os.path.getmtime)

    if not logs:
        sys.exit(f"ds: no Codex log for {thread} under {home}")

    talk, cwd = [], ""

    for line in lines(logs[-1]):
        try:
            one = json.loads(line)
        except ValueError:
            continue

        item = one.get("payload") if isinstance(one, dict) and isinstance(one.get("payload"), dict) else {}
        cwd = item.get("cwd") or cwd if one.get("type") in ("session_meta", "turn_context") else cwd

        # Codex's running commentary is left out: only what it answered at the end of a turn.
        if one.get("type") == "response_item" and item.get("type") == "message" and (
                item.get("role") == "user" or item.get("role") == "assistant" and item.get("phase") in (None, "final_answer")):
            text = said(item.get("content") or [])
            talk += [(item["role"], text if len(text) <= 4000 else text[:4000] + " […]")] if text else []

    room, kept = 60000 - len(talk[0][1]) if talk else 0, []

    for who, text in reversed(talk[1:]):
        if room < len(text):
            break

        room, kept = room - len(text), [(who, text)] + kept

    note = os.path.expanduser(f"~/.cache/ds/handoff/{thread}.md")
    os.makedirs(os.path.dirname(note), exist_ok=True)

    with open(note, "w", encoding="utf-8") as out:
        out.write(f"# Hand-over from Codex: {title or thread}\n\nFolder: {cwd or '-'}\nCodex log: {logs[-1]}\n\n"
                  "What the user and Codex said, oldest first. Tool calls, their output and images are left out.\n")

        for place, (who, text) in enumerate(talk[:1] + kept):
            out.write(f"\n[{len(talk) - 1 - len(kept)} messages in between are left out]\n" if place == 1 and len(kept) < len(talk) - 1 else "")
            out.write(f"\n## {'User' if who == 'user' else 'Codex'}\n\n{text}\n")

    print(note)


if __name__ == "__main__":
    main(*sys.argv[1:3])
