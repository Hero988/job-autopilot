#!/usr/bin/env python3
"""Rank public listings for agent review. Reads the campaign's search.json and applications.csv.

Never adds jobs to the tracker or contacts employers. Use --input for local feed replay without
a network connection. See guides/search.md for the plan format and the checks before queueing.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

import jobs
import track


def plan(data):
    """Validate before sending a search to any provider."""
    defaults = dict(queries=[], boards=[], sources=list(jobs.SOURCES), where="anywhere",
                    remote=False, level="any", pages=2, days=14, prefer=[], exclude=[], locations=[])
    if not isinstance(data, dict):
        raise ValueError("search plan must be a JSON object")
    extra = set(data) - defaults.keys()
    if extra:
        raise ValueError("unknown plan fields: " + ", ".join(sorted(extra)))
    cfg = {**defaults, **data}
    for key in ("queries", "boards", "sources", "prefer", "exclude", "locations"):
        values = cfg[key]
        if not isinstance(values, list) or not all(isinstance(s, str) and s.strip() for s in values):
            raise ValueError(f"{key} must be an array of nonempty strings")
        cfg[key] = list(dict.fromkeys(s.strip() for s in values))
    if not cfg["queries"]:
        raise ValueError("queries needs at least one job title or phrase")
    if cfg["where"] not in ("uk", "europe", "anywhere"):
        raise ValueError("where must be uk, europe or anywhere")
    if cfg["level"] not in ("entry", "mid", "senior", "any"):
        raise ValueError("level must be entry, mid, senior or any")
    if type(cfg["remote"]) is not bool:
        raise ValueError("remote must be true or false")
    for key, low, high in (("days", 0, 3650), ("pages", 1, 10)):
        if type(cfg[key]) is not int or not low <= cfg[key] <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
    if set(cfg["sources"]) - jobs.SOURCES.keys():
        raise ValueError("sources must be selected from " + ", ".join(jobs.SOURCES))
    for board in cfg["boards"]:
        ats, _, token = board.partition(":")
        if ats not in jobs.BOARDS or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", token):
            raise ValueError("use ats:company tokens in boards, e.g. greenhouse:acme")
    return cfg


def live(cfg):
    jobs.load_keys()
    args = dict(cfg, q=cfg["queries"])
    tasks = jobs.search_tasks(args, cfg["sources"])
    for board in cfg["boards"]:
        ats, token = board.split(":")
        tasks.append((board, jobs.BOARDS[ats], (token, cfg["queries"])))
    if not tasks:
        raise ValueError("no enabled sources or boards available")
    rows, fetched, errors = jobs.collect(tasks)
    return rows, fetched, errors, [s for s in jobs.keyed_off() if s in cfg["sources"]]


def replay(data):
    rows = data.get("jobs") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError("input must be a jobs.py result or an array of listings")
    return rows, {"input": len(rows)}, [], []


def listing(row):
    """Unify search results, board feeds and pasted alerts. Drop malformed records in isolation."""
    if not isinstance(row, dict):
        return None
    url = row.get("url")
    if not isinstance(url, str) or re.search(r"[\s\\]", url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
            return None
        if parts.port == 0:
            return None
    except ValueError:
        return None
    if not all(isinstance(row.get(k), str) and jobs.text(row[k]) for k in ("title", "company")):
        return None
    if row.get("remote") is not None and type(row["remote"]) is not bool:
        return None
    # Public API adapters already provide normalised records. Local JSON is untrusted.
    return jobs.job(row["title"], row["company"], row.get("location"), row.get("remote"),
                    url, row.get("posted"), str(row.get("source") or "input"), row.get("salary"),
                    row.get("_desc") or row.get("description") or row.get("snippet"), str(row.get("seniority") or ""))


def normal(value):
    return re.sub(r"[\s/–—-]+", " ", value.casefold()).strip()


def phrases(values):
    return [(v, re.compile(r"(?<!\w)" + re.escape(normal(v)) + r"(?!\w)")) for v in values]


def shortlist(rows, cfg, limit):
    tracked, roles = jobs.tracked()
    dropped = Counter()
    today = datetime.now(timezone.utc).date()
    too_senior = jobs.TOO_SENIOR.get(cfg["level"])
    patterns = {key: phrases(cfg[key]) for key in ("queries", "prefer", "exclude", "locations")}

    def matches(key, text):
        return [v for v, pattern in patterns[key] if pattern.search(text)]

    ranked = []
    for row in rows:
        item = listing(row)
        if not item:
            dropped["invalid"] += 1
            continue
        if jobs.norm_url(item["url"]) in tracked:
            dropped["tracked"] += 1
            continue
        title, location, desc = map(normal, (item["title"], item["location"], item["_desc"]))
        title_hits = matches("queries", title)
        hits = title_hits or matches("queries", desc)
        if not hits:
            dropped["query"] += 1
            continue
        text = f"{title}\n{location}\n{desc}"
        age = (today - datetime.fromtimestamp(item["_t"], timezone.utc).date()).days if item["posted"] else None
        if cfg["days"] and age is not None and age > cfg["days"]:
            dropped["age"] += 1
        elif jobs.COMMISSION.search(text):
            dropped["commission_only"] += 1
        elif matches("exclude", text + "\n" + normal(item["company"])):
            dropped["exclude"] += 1
        elif too_senior and too_senior.search(title + " | " + item["seniority"]):
            dropped["level"] += 1
        elif not (matches("locations", location) if cfg["locations"] else jobs.eligible(location, cfg["where"])):
            dropped["location"] += 1
        elif cfg["remote"] and (item["remote"] is False or not (item["remote"] or jobs.REMOTE_TXT.search(text))):
            dropped["remote"] += 1
        else:
            match = "title" if title_hits else "description"
            reasons = [f"{match}: {hits[0]}"]
            score = 50 if title_hits else 20
            for phrase in matches("prefer", text)[:5]:
                score += 4
                reasons.append(f"preferred: {phrase}")
            if age is not None and 0 <= age < 7:
                score += 7 - age
                reasons.append(f"posted {age}d ago")
            if cfg["remote"]:
                reasons.append("remote flag" if item["remote"] else "remote wording, verify terms")
            ranked.append(dict(item, match=match, score=score, reasons=reasons))

    # Group exact URL equivalents only. An employer may advertise the same role in several cities.
    ranked.sort(key=lambda j: (-j["score"], -j["_t"], -len(j["_desc"]), j["url"]))
    seen, results = set(), []
    for item in ranked:
        url = jobs.norm_url(item["url"])
        if url in seen:
            dropped["duplicate"] += 1
            continue
        seen.add(url)
        role = jobs.norm_key(item["company"], item["title"])
        if role in roles:
            item["possible_duplicate"] = True
        roles.add(role)
        if len(results) < limit:
            results.append({k: v for k, v in item.items() if not k.startswith("_")})
    return dict(count=len(results), available=len(seen), jobs=results, dropped=dict(dropped))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("search.json"))
    parser.add_argument("--input", type=Path, help="offline JSON array or jobs.py result")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    try:
        if args.limit < 1:
            raise ValueError("--limit must be positive")
        cfg = plan(json.loads(args.config.read_text(encoding="utf-8")))
        if args.input:
            result = replay(json.loads(args.input.read_text(encoding="utf-8")))
        else:
            status = track.campaign_status(track.read_rows())
            if status in ("PAUSED", "OFFER", "INVALID"):
                jobs.out({"error": f"Campaign status {status}, cannot start a live search"}, 1)
            result = live(cfg)
        rows, fetched, errors, off = result
        summary = shortlist(rows, cfg, args.limit)
        jobs.out(dict(summary, fetched=fetched, errors=errors, keyed_sources_off=off),
                 1 if errors and not fetched else 0)
    except (OSError, ValueError) as exc:
        jobs.out({"error": str(exc)}, 2)


if __name__ == "__main__":
    main()
