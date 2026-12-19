#!/usr/bin/env python3
"""Per-project long-term memory with file-backed entries, SQLite FTS5 index,
session-aware recall, bounded context compilation, and offline evaluation.

Source of truth: `<state>/agent-foreman/projects/<owner>-<repo>/memories/<id>.md`
Cache index:     `<state>/agent-foreman/projects/<owner>-<repo>/memories/index.sqlite`

Usage:
  memory.py add --project OWNER/REPO --id ID --kind rule|decision|fact|lesson|event
                --title TEXT --body TEXT [--scope SCOPE] [--keywords WORDS]
                [--actions ACTS] [--subjects SUBJS]
                [--source TEXT] [--pinned] [--expires YYYY-MM-DD]
  memory.py get --project OWNER/REPO --id ID
  memory.py list --project OWNER/REPO [--include-inactive]
  memory.py supersede --project OWNER/REPO --id OLD_ID --by NEW_ID
  memory.py search --project OWNER/REPO --query TEXT [--limit N] [--scope SCOPE] [--include-inactive]
  memory.py recall --project OWNER/REPO --query TEXT [--session SID] [--limit N] [--budget CHARS]
  memory.py compile --project OWNER/REPO [--event startup|compact|turn|rotate] [--task TASK]
                    [--task-dir DIR] [--action ACT] [--subject SUBJ ...]
                    [--query TEXT] [--session SID] [--budget CHARS]
  memory.py pack --project OWNER/REPO --task TASK [--task-dir DIR] [--action ACT]
                 [--subject SUBJ ...] [--query TEXT] [--budget CHARS]
  memory.py reset-session --project OWNER/REPO --session SID
  memory.py eval --project OWNER/REPO --cases FILE [--limit N]
  memory.py stats --project OWNER/REPO
"""
import argparse
import datetime
import json
import os
import re
import sqlite3
import sys

from common import NAME, REPO, project_dir, utc_now

KINDS = ("rule", "decision", "fact", "lesson", "event")
STATUSES = ("active", "superseded", "expired")
DEFAULT_BUDGET = 9000
PACK_BUDGET = 2000
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def memories_dir(repo):
    return os.path.join(project_dir(repo), "memories")


def index_path(repo):
    return os.path.join(memories_dir(repo), "index.sqlite")


def entry_path(repo, entry_id):
    return os.path.join(memories_dir(repo), f"{entry_id}.md")


def _today_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


def _parse_bool(val):
    return str(val or "").strip().lower() in ("true", "yes", "1")


def _split_tags(val):
    if isinstance(val, (list, tuple, set)):
        raw = [str(x) for x in val]
    else:
        raw = re.split(r"[,;]", str(val or ""))
    out = []
    for item in raw:
        norm = item.strip().lower()
        if norm and norm not in out:
            out.append(norm)
    return out


def parse_entry(path):
    """Parse one Markdown memory entry file with YAML-like frontmatter."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    meta = {}
    body = text
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            header = text[4:end]
            body = text[end + 5:].lstrip("\n")
            for line in header.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip()
    stem = os.path.splitext(os.path.basename(path))[0]
    entry_id = meta.get("id") or stem
    lines = body.splitlines()
    title = meta.get("title") or ""
    if not title and lines and lines[0].startswith("# "):
        title = lines[0][2:].strip()
        body = "\n".join(lines[1:]).lstrip("\n")
    if not title:
        title = entry_id
    status = meta.get("status") or "active"
    expires = meta.get("expires") or ""
    if status == "active" and DATE_RE.match(expires) and expires < _today_utc():
        status = "expired"
    summary_line = body.strip().splitlines()[0].strip() if body.strip() else ""
    one_line = f"{title} — {summary_line}" if summary_line and summary_line != title else title
    return {
        "id": entry_id,
        "kind": meta.get("kind") if meta.get("kind") in KINDS else "fact",
        "scope": meta.get("scope") or "project",
        "keywords": meta.get("keywords") or "",
        "actions": ", ".join(_split_tags(meta.get("actions") or "")),
        "subjects": ", ".join(_split_tags(meta.get("subjects") or "")),
        "source": meta.get("source") or "",
        "status": status if status in STATUSES else "active",
        "pinned": _parse_bool(meta.get("pinned")),
        "expires": expires,
        "superseded_by": meta.get("superseded_by") or "",
        "created": meta.get("created") or "",
        "title": title,
        "body": body.strip(),
        "summary": one_line[:240],
    }


def format_entry(entry):
    """Render one memory entry dict as a diff-friendly Markdown file."""
    front = [
        "---",
        f"id: {entry['id']}",
        f"kind: {entry['kind']}",
        f"scope: {entry.get('scope') or 'project'}",
        f"keywords: {entry.get('keywords') or ''}",
        f"actions: {', '.join(_split_tags(entry.get('actions') or ''))}",
        f"subjects: {', '.join(_split_tags(entry.get('subjects') or ''))}",
        f"source: {entry.get('source') or ''}",
        f"status: {entry.get('status') or 'active'}",
        f"pinned: {'true' if entry.get('pinned') else 'false'}",
        f"expires: {entry.get('expires') or ''}",
        f"superseded_by: {entry.get('superseded_by') or ''}",
        f"created: {entry.get('created') or utc_now()}",
        "---",
        f"# {entry['title']}",
        "",
        entry.get("body", "").strip(),
        "",
    ]
    return "\n".join(front)


def _manifest(folder):
    if not os.path.isdir(folder):
        return []
    out = []
    for name in sorted(os.listdir(folder)):
        if name.endswith(".md"):
            full = os.path.join(folder, name)
            try:
                st = os.stat(full)
                out.append([name, st.st_mtime_ns, st.st_size])
            except OSError:
                continue
    return out


SCHEMA_VERSION = "2"


def _open_db(repo):
    folder = memories_dir(repo)
    os.makedirs(folder, exist_ok=True)
    db = sqlite3.connect(index_path(repo))
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    ver = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
    if not ver or ver["value"] != SCHEMA_VERSION:
        with db:
            db.execute("DROP TABLE IF EXISTS entries")
            db.execute("DROP TABLE IF EXISTS entries_fts")
            db.execute("DELETE FROM meta WHERE key IN ('manifest', 'tokenizer')")
            db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema', ?)", (SCHEMA_VERSION,))
    db.execute(
        "CREATE TABLE IF NOT EXISTS entries ("
        "id TEXT PRIMARY KEY, kind TEXT, scope TEXT, keywords TEXT, actions TEXT, subjects TEXT, "
        "source TEXT, status TEXT, pinned INTEGER, expires TEXT, superseded_by TEXT, created TEXT, "
        "title TEXT, body TEXT, summary TEXT)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS shown ("
        "session_id TEXT, entry_id TEXT, shown_at TEXT, PRIMARY KEY (session_id, entry_id))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS recalls ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, session_id TEXT, query TEXT, "
        "returned_ids TEXT, chars INTEGER)"
    )
    return db


def _ensure_fts(db):
    row = db.execute("SELECT value FROM meta WHERE key = 'tokenizer'").fetchone()
    if row:
        return row["value"]
    for tok in ("trigram", "unicode61"):
        try:
            db.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5("
                f"id UNINDEXED, title, keywords, scope, body, tokenize='{tok}')"
            )
            db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('tokenizer', ?)", (tok,))
            return tok
        except sqlite3.OperationalError:
            continue
    return "none"


def sync_index(repo):
    """Rebuild the SQLite cache from `<project>/memories/*.md` whenever files change."""
    folder = memories_dir(repo)
    sig = json.dumps({"files": _manifest(folder), "day": _today_utc()})
    db = _open_db(repo)
    tok = _ensure_fts(db)
    cur = db.execute("SELECT value FROM meta WHERE key = 'manifest'").fetchone()
    if cur and cur["value"] == sig:
        return db, tok
    entries = []
    if os.path.isdir(folder):
        for name in sorted(os.listdir(folder)):
            if name.endswith(".md"):
                try:
                    entries.append(parse_entry(os.path.join(folder, name)))
                except OSError:
                    continue
    with db:
        db.execute("DELETE FROM entries")
        if tok != "none":
            db.execute("DELETE FROM entries_fts")
        for e in entries:
            db.execute(
                "INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (e["id"], e["kind"], e["scope"], e["keywords"], e["actions"], e["subjects"],
                 e["source"], e["status"], 1 if e["pinned"] else 0, e["expires"],
                 e["superseded_by"], e["created"], e["title"], e["body"], e["summary"]),
            )
            if tok != "none":
                db.execute(
                    "INSERT INTO entries_fts(id, title, keywords, scope, body) VALUES (?,?,?,?,?)",
                    (e["id"], e["title"], e["keywords"], e["scope"], e["body"]),
                )
        db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('manifest', ?)", (sig,))
    return db, tok


def _row_to_dict(row):
    d = dict(row)
    d["pinned"] = bool(d.get("pinned"))
    return d


def add_entry(repo, entry_id, kind, title, body, scope="project", keywords="", actions="", subjects="",
              source="", pinned=False, expires=""):
    if not NAME.fullmatch(entry_id):
        raise ValueError("id may hold letters, digits, '.', '_' and '-' only")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if expires and not DATE_RE.match(expires):
        raise ValueError("expires must be YYYY-MM-DD")
    folder = memories_dir(repo)
    os.makedirs(folder, exist_ok=True)
    entry = {
        "id": entry_id, "kind": kind, "scope": scope or "project", "keywords": keywords or "",
        "actions": ", ".join(_split_tags(actions)), "subjects": ", ".join(_split_tags(subjects)),
        "source": source or "", "status": "active", "pinned": bool(pinned),
        "expires": expires or "", "superseded_by": "", "created": utc_now(),
        "title": title.strip(), "body": body.strip(),
    }
    path = entry_path(repo, entry_id)
    with open(path, "w", encoding="utf-8") as f:
        f.write(format_entry(entry))
    db, _ = sync_index(repo)
    db.close()
    return parse_entry(path)


def get_entry(repo, entry_id):
    path = entry_path(repo, entry_id)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"no memory entry {entry_id!r}")
    return parse_entry(path)


def supersede_entry(repo, old_id, new_id):
    old_path = entry_path(repo, old_id)
    if not os.path.isfile(old_path):
        raise FileNotFoundError(f"no memory entry {old_id!r}")
    if not os.path.isfile(entry_path(repo, new_id)):
        raise FileNotFoundError(f"replacement entry {new_id!r} does not exist")
    entry = parse_entry(old_path)
    entry["status"] = "superseded"
    entry["superseded_by"] = new_id
    with open(old_path, "w", encoding="utf-8") as f:
        f.write(format_entry(entry))
    db, _ = sync_index(repo)
    db.close()
    return parse_entry(old_path)


def _tokens(query):
    return [t for t in re.findall(r"[0-9A-Za-z가-힣_.-]+", query or "") if len(t) >= 2]


def search_entries(repo, query, limit=5, scope=None, include_inactive=False):
    """Rank entries matching `query` via FTS5 BM25 (with token-substring fallback
    so short Korean/ASCII terms and multi-word queries always match cleanly)."""
    db, tok = sync_index(repo)
    try:
        terms = _tokens(query)
        scores = {}
        if tok != "none" and terms:
            # Trigram requires >=3 char tokens; build an OR query of quoted tokens.
            fts_terms = [t for t in terms if (len(t) >= 3 if tok == "trigram" else len(t) >= 2)]
            if fts_terms:
                fts_q = " OR ".join('"' + t.replace('"', '""') + '"' for t in fts_terms)
                try:
                    rows = db.execute(
                        "SELECT id, bm25(entries_fts, 4.0, 3.0, 2.0, 1.0) AS rank "
                        "FROM entries_fts WHERE entries_fts MATCH ? ORDER BY rank LIMIT ?",
                        (fts_q, max(limit * 4, 20)),
                    ).fetchall()
                    for r in rows:
                        # bm25 returns negative values (more negative = better match)
                        scores[r["id"]] = scores.get(r["id"], 0.0) + max(0.1, -float(r["rank"]) + 1.0)
                except sqlite3.OperationalError:
                    pass
        # Substring/token scoring covers <3-char Korean/English tokens and boosts exact keyword/scope hits
        all_rows = db.execute("SELECT * FROM entries").fetchall()
        out = []
        q_low = (query or "").casefold().strip()
        for row in all_rows:
            entry = _row_to_dict(row)
            if not include_inactive and entry["status"] != "active":
                continue
            if scope and scope.casefold() not in entry["scope"].casefold():
                continue
            sc = scores.get(entry["id"], 0.0)
            hay_title = entry["title"].casefold()
            hay_kw = entry["keywords"].casefold()
            hay_scope = entry["scope"].casefold()
            hay_body = entry["body"].casefold()
            for t in terms:
                tl = t.casefold()
                if tl in hay_kw:
                    sc += 3.0
                if tl in hay_title:
                    sc += 2.5
                if tl in hay_scope:
                    sc += 2.0
                if tl in hay_body:
                    sc += 1.0
            if q_low and len(q_low) >= 2 and q_low in (hay_title + " " + hay_kw):
                sc += 2.0
            if sc > 0:
                out.append({**entry, "score": round(sc, 3)})
        out.sort(key=lambda e: (-e["score"], -int(e["pinned"]), e["id"]))
        return out[:limit]
    finally:
        db.close()


def recall_entries(repo, query, session_id=None, limit=5, budget=DEFAULT_BUDGET):
    """Recall matching active entries for a prompt, skipping IDs already shown in `session_id`."""
    hits = search_entries(repo, query, limit=max(limit * 2, 10))
    db, _ = sync_index(repo)
    try:
        already = set()
        if session_id:
            already = {r["entry_id"] for r in db.execute(
                "SELECT entry_id FROM shown WHERE session_id = ?", (session_id,)).fetchall()}
        picked, lines, total_chars = [], [], 0
        for h in hits:
            if h["id"] in already:
                continue
            line = f"- [m:{h['id']}] ({h['kind']}, {h['scope']}) {h['summary']}"
            if total_chars + len(line) + 1 > budget:
                break
            picked.append(h)
            lines.append(line)
            total_chars += len(line) + 1
            if len(picked) >= limit:
                break
        at = utc_now()
        with db:
            if session_id and picked:
                for p in picked:
                    db.execute("INSERT OR IGNORE INTO shown(session_id, entry_id, shown_at) VALUES (?,?,?)",
                               (session_id, p["id"], at))
            db.execute(
                "INSERT INTO recalls(time, session_id, query, returned_ids, chars) VALUES (?,?,?,?,?)",
                (at, session_id or "", query or "", json.dumps([p["id"] for p in picked]), total_chars),
            )
        return {"entries": picked, "text": "\n".join(lines), "chars": total_chars}
    finally:
        db.close()


def reset_session(repo, session_id):
    db, _ = sync_index(repo)
    try:
        with db:
            cur = db.execute("DELETE FROM shown WHERE session_id = ?", (session_id,))
        return {"session": session_id, "cleared": cur.rowcount}
    finally:
        db.close()


def subjects_from_task_dir(task_dir):
    """Derive structured subjects (kinds, difficulty, machine, task, base) from `<task_dir>/loop.json`."""
    if not task_dir:
        return []
    path = os.path.join(os.path.expanduser(task_dir), "loop.json")
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return []
    if not isinstance(saved, dict):
        return []
    out = []
    triage = saved.get("triage") if isinstance(saved.get("triage"), dict) else {}
    for k in triage.get("kinds") or []:
        if isinstance(k, str) and k.strip():
            out.append(k.strip().lower())
    if isinstance(saved.get("difficulty"), str) and saved["difficulty"]:
        out.append(f"difficulty:{saved['difficulty'].lower()}")
    if isinstance(saved.get("machine"), str) and saved["machine"]:
        out.append(f"machine:{saved['machine'].lower()}")
    if isinstance(saved.get("task"), str) and saved["task"]:
        out.append(f"task:{saved['task'].lower()}")
    if isinstance(saved.get("base"), str) and saved["base"]:
        out.append(f"base:{saved['base'].lower()}")
    return _split_tags(out)


def match_structured(repo, action=None, subjects=(), limit=10):
    """Retrieve active entries by structured (action, subjects) rather than text words.
    An entry that declares both `actions` and `subjects` requires both to match when
    both are given; an entry declaring only one matches on that dimension."""
    want_action = (action or "").strip().lower()
    want_subjects = set(_split_tags(subjects))
    if not want_action and not want_subjects:
        return []
    db, _ = sync_index(repo)
    try:
        rows = [_row_to_dict(r) for r in db.execute(
            "SELECT * FROM entries WHERE status = 'active'").fetchall()]
    finally:
        db.close()
    scored = []
    for e in rows:
        e_actions = set(_split_tags(e.get("actions") or ""))
        e_subjects = set(_split_tags(e.get("subjects") or ""))
        if not e_actions and not e_subjects:
            continue
        act_hit = bool(want_action and want_action in e_actions)
        sub_hits = want_subjects & e_subjects
        # If an entry constrains both action and subject, both constraints must hold
        if e_actions and e_subjects:
            if not (act_hit and sub_hits):
                continue
            score = 10.0 + len(sub_hits) * 2.0
        elif e_actions:
            if not act_hit:
                continue
            score = 6.0
        else:
            if not sub_hits:
                continue
            score = 4.0 + len(sub_hits) * 2.0
        scored.append({**e, "score": round(score, 3), "matched_by": "structured"})
    scored.sort(key=lambda e: (-e["score"], -int(e["pinned"]), e["id"]))
    return scored if limit is None else scored[:limit]


def compile_context(repo, event="startup", task=None, task_dir=None, action=None, subjects=(),
                    query=None, session_id=None, budget=DEFAULT_BUDGET, strict=False):
    """Compile bounded working context: complete mandatory set (pinned + matching
    structured rules without a 10-item truncation cap) first, then optional
    structured matches, active task/scope entries, and query matches (F12).
    Verifies post-assembly inclusion of every required entry and raises
    ContextCompileError when `strict=True` and any mandatory rule is omitted."""
    from common import ensure_assay_path
    ensure_assay_path()
    from assay.context import ContextCompileError

    if event in ("compact", "rotate") and session_id:
        reset_session(repo, session_id)
    db, _ = sync_index(repo)
    try:
        active = [_row_to_dict(r) for r in db.execute(
            "SELECT * FROM entries WHERE status = 'active' ORDER BY pinned DESC, kind, id").fetchall()]
    finally:
        db.close()
    pinned = sorted((e for e in active if e["pinned"]), key=lambda e: e["id"])
    all_subjects = _split_tags(list(subjects or []) + subjects_from_task_dir(task_dir))
    if task:
        all_subjects = _split_tags(all_subjects + [f"task:{task}"])

    # Determine complete structured match set BEFORE applying any limit (F12).
    all_structured = match_structured(repo, action=action, subjects=all_subjects, limit=None)
    mandatory_structured = [
        e for e in all_structured
        if not e["pinned"] and e.get("kind") == "rule"
    ]
    optional_structured = [e for e in all_structured if e not in mandatory_structured][:10]

    included, omitted_mandatory, lines, chars = [], [], [], 0
    seen = set()
    mandatory_ids = []

    def try_add(e, mandatory=False):
        nonlocal chars
        if e["id"] in seen:
            return
        if mandatory:
            mandatory_ids.append(e["id"])
        line = f"- [m:{e['id']}] ({e['kind']}, {e['scope']}) {e['summary']}"
        if chars + len(line) + 1 > budget:
            if mandatory:
                omitted_mandatory.append(e["id"])
            return
        seen.add(e["id"])
        included.append(e)
        lines.append(line)
        chars += len(line) + 1

    # 1. Complete mandatory set first (all pinned + all matching structured rules, uncapped).
    for e in pinned:
        try_add(e, mandatory=True)
    for e in mandatory_structured:
        try_add(e, mandatory=True)

    # 2. Optional structured matches.
    for e in optional_structured:
        try_add(e)

    # 3. Task-scoped or active-work entries.
    if task:
        for e in search_entries(repo, str(task), limit=5):
            try_add(e)
    else:
        work_file = os.path.join(project_dir(repo), "work.json")
        if os.path.isfile(work_file):
            try:
                with open(work_file, encoding="utf-8") as f:
                    doc = json.load(f)
                active_ids = [i["id"] for i in doc.get("items", []) if isinstance(i, dict) and i.get("state") == "active"]
            except (OSError, ValueError):
                active_ids = []
            for tid in active_ids[:5]:
                for e in search_entries(repo, str(tid), limit=2):
                    try_add(e)

    # 4. Query-specific recall.
    if query:
        for e in search_entries(repo, query, limit=5):
            try_add(e)

    text = "\n".join(lines)
    # Post-serialization check: confirm every non-omitted mandatory ID is present in text (F12).
    for rid in mandatory_ids:
        if rid not in omitted_mandatory and f"[m:{rid}]" not in text:
            omitted_mandatory.append(rid)

    if strict and omitted_mandatory:
        raise ContextCompileError(f"mandatory memories omitted under budget {budget}: {', '.join(omitted_mandatory)}")

    return {
        "event": event,
        "budget": budget,
        "chars": chars,
        "bytes": len(text.encode("utf-8")),
        "action": action or "",
        "subjects": all_subjects,
        "entries": included,
        "mandatory_ids": mandatory_ids,
        "omitted_mandatory": omitted_mandatory,
        "text": text,
    }


def eval_cases(repo, cases_file, limit=5):
    """Evaluate recall@k, precision, staleness, mandatory misses, and chars on a regression JSON file.
    Each case may provide `query`, optional `action`, and optional `subjects`."""
    with open(cases_file, encoding="utf-8") as f:
        cases = json.load(f)
    if not isinstance(cases, list):
        raise ValueError("cases file must be a JSON list of {query, expected, mandatory?}")
    results = []
    recalls, precisions, char_counts = [], [], []
    stale_hits = mandatory_misses = 0
    for case in cases:
        q = case.get("query") or ""
        action = case.get("action")
        subjects = case.get("subjects") or []
        expected = set(case.get("expected") or [])
        mandatory = set(case.get("mandatory") or [])
        structured = match_structured(repo, action=action, subjects=subjects, limit=limit)
        text_hits = search_entries(repo, q, limit=limit) if q else []
        hits, seen = [], set()
        for h in structured + text_hits:
            if h["id"] not in seen:
                seen.add(h["id"])
                hits.append(h)
            if len(hits) >= limit:
                break
        hit_ids = [h["id"] for h in hits]
        hit_set = set(hit_ids)
        chars = sum(len(f"- [m:{h['id']}] ({h['kind']}, {h['scope']}) {h['summary']}\n") for h in hits)
        rec = (len(expected & hit_set) / len(expected)) if expected else 1.0
        prec = (len(expected & hit_set) / len(hit_ids)) if hit_ids else (1.0 if not expected else 0.0)
        missed_mand = sorted(mandatory - hit_set)
        stale = [h["id"] for h in hits if h["status"] != "active"]
        recalls.append(rec)
        precisions.append(prec)
        char_counts.append(chars)
        mandatory_misses += len(missed_mand)
        stale_hits += len(stale)
        results.append({
            "query": q, "action": action or "", "subjects": _split_tags(subjects),
            "expected": sorted(expected), "returned": hit_ids,
            "recall": round(rec, 3), "precision": round(prec, 3),
            "mandatory_missed": missed_mand, "stale": stale, "chars": chars,
        })
    n = len(cases) or 1
    return {
        "cases_count": len(cases),
        "recall_at_k": round(sum(recalls) / n, 3),
        "precision": round(sum(precisions) / n, 3),
        "staleness": stale_hits,
        "mandatory_misses": mandatory_misses,
        "mean_chars": round(sum(char_counts) / n, 1),
        "cases": results,
    }


def memory_stats(repo):
    db, tok = sync_index(repo)
    try:
        rows = [_row_to_dict(r) for r in db.execute("SELECT * FROM entries").fetchall()]
        recall_row = db.execute("SELECT COUNT(*) AS n, COALESCE(SUM(chars), 0) AS chars FROM recalls").fetchone()
    finally:
        db.close()
    by_kind, by_status = {}, {}
    pinned = [r for r in rows if r["pinned"] and r["status"] == "active"]
    for r in rows:
        by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    pinned_chars = sum(len(f"- [m:{r['id']}] ({r['kind']}, {r['scope']}) {r['summary']}\n") for r in pinned)
    out = {
        "project": repo,
        "tokenizer": tok,
        "entries": len(rows),
        "by_kind": by_kind,
        "by_status": by_status,
        "pinned": len(pinned),
        "pinned_chars": pinned_chars,
        "recalls": recall_row["n"],
        "recall_chars_total": recall_row["chars"],
    }
    usage_file = os.path.join(project_dir(repo), "turn-usage.jsonl")
    if os.path.isfile(usage_file):
        from log import usage_report
        out["turn_usage"] = usage_report(repo, by="turn")["totals"]
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="memory.py", description="Per-project long-term memory")
    ap.add_argument("command", choices=["add", "get", "list", "supersede", "search", "recall",
                                        "compile", "pack", "reset-session", "eval", "stats"])
    ap.add_argument("--project", required=True, metavar="OWNER/REPO")
    ap.add_argument("--id")
    ap.add_argument("--by")
    ap.add_argument("--kind", choices=KINDS, default="fact")
    ap.add_argument("--title", default="")
    ap.add_argument("--body", default="")
    ap.add_argument("--scope", default="project")
    ap.add_argument("--keywords", default="")
    ap.add_argument("--actions", default="", help="add: comma-separated structured actions (e.g. launch_qa,request_merge)")
    ap.add_argument("--subjects", default="", help="add: comma-separated structured subjects (e.g. ui,api,machine:m1)")
    ap.add_argument("--source", default="")
    ap.add_argument("--pinned", action="store_true")
    ap.add_argument("--expires", default="")
    ap.add_argument("--query", default="")
    ap.add_argument("--session", default=None)
    ap.add_argument("--task", default=None)
    ap.add_argument("--task-dir", default=None, help="compile, pack: read triage kinds/machine/difficulty from loop.json")
    ap.add_argument("--action", default=None, help="compile, pack: structured action trigger (e.g. launch_qa)")
    ap.add_argument("--subject", action="append", default=[], help="compile, pack: structured subject (repeatable)")
    ap.add_argument("--event", choices=("startup", "compact", "turn", "rotate"), default="startup")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--budget", type=int, default=None)
    ap.add_argument("--include-inactive", action="store_true")
    ap.add_argument("--cases", help="eval: path to regression cases JSON file")
    args = ap.parse_args(argv)
    if not REPO.fullmatch(args.project):
        print(f"memory.py: --project must look like owner/name, not {args.project!r}", file=sys.stderr)
        return 2
    try:
        cmd = args.command
        if cmd == "add":
            if not (args.id and args.title):
                ap.error("add needs --id and --title")
            res = add_entry(args.project, args.id, args.kind, args.title, args.body,
                            scope=args.scope, keywords=args.keywords, actions=args.actions,
                            subjects=args.subjects, source=args.source,
                            pinned=args.pinned, expires=args.expires)
        elif cmd == "get":
            if not args.id:
                ap.error("get needs --id")
            res = get_entry(args.project, args.id)
        elif cmd == "list":
            db, _ = sync_index(args.project)
            try:
                rows = [_row_to_dict(r) for r in db.execute("SELECT * FROM entries ORDER BY pinned DESC, id").fetchall()]
            finally:
                db.close()
            res = [r for r in rows if args.include_inactive or r["status"] == "active"]
        elif cmd == "supersede":
            if not (args.id and args.by):
                ap.error("supersede needs --id and --by")
            res = supersede_entry(args.project, args.id, args.by)
        elif cmd == "search":
            res = search_entries(args.project, args.query, limit=args.limit,
                                 scope=None if args.scope == "project" else args.scope,
                                 include_inactive=args.include_inactive)
        elif cmd == "recall":
            res = recall_entries(args.project, args.query, session_id=args.session,
                                 limit=args.limit, budget=args.budget or DEFAULT_BUDGET)
        elif cmd == "compile":
            res = compile_context(args.project, event=args.event, task=args.task, task_dir=args.task_dir,
                                  action=args.action, subjects=args.subject, query=args.query,
                                  session_id=args.session, budget=args.budget or DEFAULT_BUDGET)
        elif cmd == "pack":
            if not args.task:
                ap.error("pack needs --task")
            res = compile_context(args.project, event="turn", task=args.task, task_dir=args.task_dir,
                                  action=args.action, subjects=args.subject, query=args.query,
                                  budget=args.budget or PACK_BUDGET)
        elif cmd == "reset-session":
            if not args.session:
                ap.error("reset-session needs --session")
            res = reset_session(args.project, args.session)
        elif cmd == "eval":
            if not args.cases:
                ap.error("eval needs --cases FILE")
            res = eval_cases(args.project, args.cases, limit=args.limit)
        else:
            res = memory_stats(args.project)
    except (OSError, ValueError) as exc:
        print(f"memory.py: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
