#!/usr/bin/env python3
"""Local campaign control. Run from a campaign directory. Never contacts a site or mailbox."""
import argparse
import collections
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import browser
import track

WORK = Path("work")
STATE, OWNER, PROFILE = map(Path, ("STATE.md", "OWNER.md", "PROFILE.md"))
MARKER = "<!-- campaign.py sync -->"
FACT = re.compile(r"ASK: \[([a-z0-9_,.-]+)\]")
STATUS = re.compile(r"^STATUS: .*?$", re.M)


def save(path, content):
    if isinstance(content, dict):
        content = json.dumps(content, indent=2, ensure_ascii=False) + "\n"
    if isinstance(content, str):
        content = content.encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        try:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
            os.replace(file.name, path)
        finally:
            Path(file.name).unlink(missing_ok=True)


def load(path):
    return json.loads(path.read_text()) if path.exists() else {}


def line(text, limit=240):
    text = " ".join(text.split())
    if not text or len(text) > limit:
        raise ValueError(f"expected 1–{limit} characters")
    return text


def change_status(text):
    if len(STATUS.findall(STATE.read_text())) != 1:
        raise ValueError("expected exactly one STATUS line")
    save(STATE, STATUS.sub(lambda _: "STATUS: " + text, STATE.read_text()))


def end_share():
    if Path(browser.SJSON).exists():
        browser.unshare()


def init(args):
    """Import the two inputs exactly once. Never reset a stopped or pre-existing search."""
    original = args.cv.read_bytes()
    suffix = args.cv.suffix.lower()
    if suffix not in (".pdf", ".docx", ".txt", ".md") or not original:
        raise ValueError("provide a nonempty PDF, DOCX or UTF-8 TXT")
    target = line(args.target, 6000)
    dest = Path("cv/original" + suffix)
    marker = WORK / "inputs.json"
    data = {"source": str(dest), "sha256": hashlib.sha256(original).hexdigest(), "target": target}
    if marker.exists():
        if load(marker) == data and dest.read_bytes() == original:
            return data
        raise ValueError("already initialized with different inputs, use a fresh folder")
    if track.campaign_status(track.read_rows()) != "SETUP":
        raise ValueError("initialization requires SETUP")
    if dest.exists() and dest.read_bytes() != original:
        raise ValueError(f"refusing to overwrite {dest}")
    path = Path("TARGET.md")
    desired = "- Job wanted: " + target
    text = path.read_text()
    if desired not in text.splitlines():
        if not re.search(r"^- Job wanted: *$", text, flags=re.M):
            raise ValueError("target already filled")
        save(path, re.sub(r"^- Job wanted: *$", lambda _: desired, text, count=1, flags=re.M))
    if not dest.exists():
        save(dest, original)
    state = STATE.read_text().replace("- CV file:\n", f"- CV file: {dest}\n")
    save(STATE, state.replace("- Started:\n", f"- Started: {track.now()}\n"))
    save(marker, data)
    return data


def tracker(*args):
    result = subprocess.run([sys.executable, track.__file__, *args], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stdout.strip() or result.stderr.strip())


def ask(args):
    questions = load(Path("questions.json"))
    keys = []
    for pair in args.fact:
        key, _, question = pair.partition("=")
        if not re.fullmatch(r"[a-z][a-z0-9._-]{0,39}", key):
            raise ValueError("use a short lowercase fact key, e.g. notice")
        question = line(question)
        if key in questions and questions[key] != question:
            raise ValueError(f"{key} already means {questions[key]!r}. Use that wording or a new key.")
        questions[key] = question
        if key not in keys:
            keys.append(key)
    note = "ASK: [" + ",".join(keys) + "]"
    if len(note) > track.NOTE_MAX:
        raise ValueError("shorten the list of fact keys")
    save(Path("questions.json"), questions)
    tracker("set", args.id, "WAITING", "--by", args.by, "--if-status", "WORKING", "--note", note)
    return sync()


def resolve(args):
    questions = load(Path("questions.json"))
    if args.key not in questions:
        raise ValueError("no such fact key")
    answer = line(args.answer, 600)
    prefix = f"- [fact:{args.key}] "
    profile = PROFILE.read_text()
    entry = prefix + questions[args.key] + " — " + answer
    existing = [s for s in profile.splitlines() if s.startswith(prefix)]
    if not existing:
        if "\n## Owner answers\n" not in profile:
            profile = profile.rstrip() + "\n\n## Owner answers\n"
        save(PROFILE, profile.rstrip() + f"\n{entry} (owner, {track.local_date()})\n")
    elif not existing[0].startswith(entry + " (owner, "):
        raise ValueError("conflicting answer, reconcile with owner and update PROFILE.md")
    return sync()


def pending(rows):
    questions = load(Path("questions.json"))
    answered = set(re.findall(r"^- \[fact:([a-z0-9_.-]+)\] .+", PROFILE.read_text(), re.M))
    grouped = collections.defaultdict(list)
    tasks, ready, legacy = [], [], []
    for row in rows:
        if row["status"] != "WAITING":
            continue
        note = track.latest_note(row["notes"])
        match = FACT.fullmatch(note)
        if track.uncertain(row) or not track.owner_prefix(note):
            legacy.append(row["id"])
        elif match:
            missing = [k for k in match[1].split(",") if k not in answered]
            if any(key not in questions for key in match[1].split(",")):
                legacy.append(row["id"])
                continue
            for key in missing:
                grouped[key].append(row["id"])
            if not missing:
                ready.append(row["id"])
        else:
            tasks.append(" ".join(f'{row["id"]} {row["company"]} — {note}'.split()))
    facts = {k: {"question": questions[k], "ids": ids} for k, ids in grouped.items()}
    return facts, tasks, ready, legacy


def sync():
    rows = track.read_rows()
    status = track.campaign_status(rows)
    facts, tasks, ready, _ = pending(rows)
    resumed = []
    if status == "APPLYING":
        for rid in ready:
            tracker("set", rid, "QUEUED", "--if-status", "WAITING", "--note", "Facts in PROFILE.md, recheck fit")
            resumed.append(rid)
    if status in ("PAUSED", "OFFER"):
        end_share()
    if status == "OFFER":
        offer = next((r for r in rows if r["status"] == "OFFER"), None)
        if offer and not re.search(r"^STATUS: OFFER\b", STATE.read_text(), re.M):
            change_status("OFFER " + line(offer["company"]))
    header = OWNER.read_text().partition(MARKER)[0].rstrip()
    lines = [header, "", MARKER, "## Applications needing you", ""]
    for key, fact in facts.items():
        lines.append(f'- {fact["question"]} ({key}, {len(fact["ids"])} jobs)')
    lines.extend("- " + t for t in tasks)
    if not facts and not tasks:
        lines.append("No outstanding application questions.")
    content = "\n".join(lines) + "\n"
    if OWNER.read_text() != content:
        save(OWNER, content)
    return {"status": status, "requeued": resumed, "facts": list(facts), "other_tasks": len(tasks)}


def inbox():
    cursor = WORK / "inbox.cursor"
    start = int(cursor.read_text()) if cursor.exists() else 0
    file = Path("INBOX.md")
    lines = file.read_text().splitlines() if file.exists() else []
    if not 0 <= start <= len(lines):
        raise ValueError("INBOX.md truncated. Reconcile work/inbox.cursor with processed answers.")
    return start, lines


def brief():
    rows = track.read_rows()
    status = track.campaign_status(rows)
    counts = collections.Counter(r["status"] for r in rows)
    facts, tasks, ready, legacy = pending(rows)
    uncertain = [r["id"] for r in rows if track.uncertain(r)]
    available = sum(r["status"] == "QUEUED" and not track.uncertain(r) for r in rows)
    start, messages = inbox()
    now = datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo(os.getenv("JOBS_TZ", "Europe/London")))
    stamps = load(WORK / "ticks.json")
    due = []
    if status in ("SETUP", "APPLYING"):
        if status == "SETUP":
            due.append("setup")
        if now.timestamp() - stamps.get("mail", 0) >= 1800:
            due.append("mail")
        if ready:
            due.append("sync")
        if uncertain:
            due.append("check_proof")
        if available and status == "APPLYING":
            due.append("apply")
        if available < 20 and now.timestamp() - stamps.get("search", 0) >= 900:
            due.append("search")
        if local.hour >= 20 and datetime.fromtimestamp(stamps.get("summary", 0), local.tzinfo).date() < local.date():
            due.append("summary")
    return {"status": status, "counts": counts, "available": available, "due": due,
            "unread": [{"line": i + 1, "message": messages[i]} for i in range(start, min(start + 25, len(messages)))],
            "questions": {k: f["question"] for k, f in facts.items()}, "other_tasks": len(tasks),
            "legacy_waiting": len(legacy), "review_waiting": legacy[:10], "check_proof": uncertain,
            "working": {r["id"]: r["worker"] for r in rows if r["status"] == "WORKING"},
            "source": load(WORK / "inputs.json").get("source")}


def run(args):
    cmd = args.cmd
    if cmd == "init":
        return init(args)
    if cmd == "brief":
        return brief()
    if cmd == "sync":
        return sync()
    if cmd == "ask":
        return ask(args)
    if cmd == "resolve":
        return resolve(args)
    if cmd == "tick":
        path = WORK / "ticks.json"
        stamps = load(path)
        stamps[args.task] = datetime.now(timezone.utc).timestamp()
        save(path, stamps)
        return {"completed": args.task}
    if cmd == "read-through":
        start, messages = inbox()
        if not start <= args.n <= min(len(messages), start + 25):
            raise ValueError("acknowledge only unread lines returned by brief")
        save(WORK / "inbox.cursor", str(args.n))
        return {"through": args.n}
    # Serialize transitions with take / begin. A recorded offer always wins.
    with track.locked() as box:
        status = track.campaign_status(box["rows"])
        if status not in ("APPLYING", "SETUP", "PAUSED"):
            raise ValueError(f"cannot {cmd} while {status}")
        if cmd == "pause":
            setup = status == "SETUP" or "STATUS: PAUSED [SETUP] " in STATE.read_text()
            change_status(("PAUSED [SETUP] " if setup else "PAUSED ") + line(args.reason))
        else:
            expected = "PAUSED" if cmd == "resume" else "SETUP"
            if status != expected:
                raise ValueError(f"{cmd} requires {expected}")
            paused_setup = cmd == "resume" and "STATUS: PAUSED [SETUP] " in STATE.read_text()
            change_status("SETUP" if paused_setup else "APPLYING")
    if cmd == "pause":
        end_share()
    return {"status": track.campaign_status(track.read_rows())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    p = commands.add_parser("init", help="copy the original CV and record the search")
    p.add_argument("--cv", type=Path, required=True)
    p.add_argument("--target", required=True)
    for name in ("brief", "start", "resume", "sync"):
        commands.add_parser(name)
    commands.add_parser("pause").add_argument("reason")
    commands.add_parser("tick").add_argument("task", choices=["mail", "search", "summary"])
    commands.add_parser("read-through").add_argument("n", type=int)
    p = commands.add_parser("ask", help="block one claimed job on reusable facts")
    p.add_argument("id")
    p.add_argument("--by", required=True)
    p.add_argument("--fact", action="append", required=True, metavar="KEY=QUESTION")
    p = commands.add_parser("resolve", help="record an owner's answer and release matching work")
    p.add_argument("key")
    p.add_argument("--answer", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        for path in (STATE, OWNER, PROFILE, Path(track.CSV_PATH)):
            if not path.is_file():
                raise ValueError("run setup.sh in a campaign folder first")
        WORK.mkdir(exist_ok=True)
        with (WORK / "campaign.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            print(json.dumps(run(args), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"campaign: {error}\n")


if __name__ == "__main__":
    main()
