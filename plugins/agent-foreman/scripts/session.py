#!/usr/bin/env python3
"""The foreman's place across sessions, kept by the plugin's hooks
(hooks/hooks.json), so a foreman started again picks up where the last one
of the project stopped.

  stop   (Stop hook, at the end of each turn) records where the foreman's
         conversation is: its session id, transcript, folder and time, in
         <state>/foreman/<owner>-<repo>.json. The project is the folder the
         session started in (CLAUDE_PROJECT_DIR), not where the turn ended. A session that never finishes a
         turn records nothing, so it does not hide the one before it. The
         first turn's end of each session also adds it to the project's
         registry, <owner>-<repo>.sessions.jsonl beside it, which usage.py
         reads to collect every foreman session's token use.
  start  (SessionStart hook, a new session only) adds the earlier foreman
         session's last exchanges to the new one, oldest first, and the path
         of its whole conversation; it names the session `foreman <project>`
         when it has no name.

Both read the hook's JSON on stdin and act only in a session started with
`claude --agent agent-foreman`, never in a subagent inside it. The project is
the `owner/repo` of the folder's git origin; outside a checkout, the folder.

Usage:
  guard  (PreToolUse hook) refuses a tool call that touches the project's
         work record (work.json), or the ledger.md and issue-graph.json it
         replaced, outside work.py. Exit 2 with the reason on stderr.
  stop   also runs the local part of `work.py check` for each project with a
         work record and blocks the turn's end once with what is off the
         DAG; with `stop_hook_active` set it lets the turn end.
  codex-guard is guard for the Codex Foreman (AF_FOREMAN_CHECKOUT).
  codex  (the Codex Foreman's SessionStart and Stop hooks) records its
         session in <state>/foreman/codex/ and adds it to the registry.

Usage:
  session.py stop|start|prompt|guard|codex|codex-guard < hook-input.json
  session.py handoff --project OWNER/REPO [--write] [--budget CHARS]
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from adapters.codex import native_id
from common import REPO, project_dir, read_json, state_dir, utc_now as now, write_json

RECORDS = re.compile(r"(?:work\.json|ledger\.md|issue-graph\.json)(?!\.migrated)")

AGENT = {"agent-foreman", "agent-foreman:agent-foreman"}  # as a plugin agent, with the plugin's name first
CONTEXT_MAX = 9000  # Claude Code moves a hook's added context over 10,000 characters to a file
MESSAGE_MAX = 1500
DEFAULT_CONTEXT_WARN_TOKENS = 200000
SKIP = ("<task-notification", "<command-", "<local-command", "<system-reminder", "[Request interrupted",
        "This session is being continued from a previous conversation")  # notices, not the person


def project(cwd):
    r = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True)
    m = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$", r.stdout.strip()) if r.returncode == 0 else None
    return m.group(1) if m else os.path.abspath(cwd)


def record_path(name):
    return os.path.join(state_dir(), "foreman", name.strip("/").replace("/", "-") + ".json")


def registry_path(name):
    """Every foreman session of the project, one JSON line each; usage.py reads it."""
    return os.path.join(state_dir(), "foreman", name.strip("/").replace("/", "-") + ".sessions.jsonl")


def register(name, entry):
    """Add a session to the project's registry unless it is there. The hook
    only appends a line; usage.py reads the transcripts later."""
    path = registry_path(name)
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    known = json.loads(line)
                except ValueError:
                    continue
                if isinstance(known, dict) and known.get("session") == entry["session"] \
                        and known.get("harness") == entry["harness"]:
                    return
    except FileNotFoundError:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def codex_record_path(cwd):
    key = hashlib.sha256(os.fsencode(os.path.realpath(cwd))).hexdigest()
    return os.path.join(state_dir(), "foreman", "codex", f"{key}.json")


def turn_usage_path(repo):
    """Per-turn foreman token usage and context size, one JSON line per turn."""
    return os.path.join(project_dir(repo), "turn-usage.jsonl")


def turn_usage_state_path(repo):
    return os.path.join(project_dir(repo), "turn-usage.state.json")


def rotation_handoff_path(repo):
    return os.path.join(project_dir(repo), "rotation-handoff.md")


def context_warn_threshold(repo):
    """Context token threshold that recommends session rotation (0 disables)."""
    env_val = os.environ.get("AF_CONTEXT_WARN_TOKENS")
    if env_val is not None and env_val.strip() != "":
        try:
            return max(0, int(env_val.strip()))
        except ValueError:
            pass
    try:
        import config
        val = config.load(repo).get("ops", {}).get("context_warn_tokens", DEFAULT_CONTEXT_WARN_TOKENS)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            return val
    except Exception:
        pass
    return DEFAULT_CONTEXT_WARN_TOKENS


def build_handoff(repo, budget=8000):
    """Compile a bounded session-rotation handoff packet from authoritative project
    records (work digest, open terminals, pending testers, pinned & active memories)."""
    sections = []
    omitted_mandatory = []

    last_ctx = None
    usage_file = turn_usage_path(repo)
    if os.path.isfile(usage_file):
        try:
            with open(usage_file, encoding="utf-8") as f:
                for raw in f:
                    try:
                        r = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(r, dict) and isinstance(r.get("context"), int):
                        last_ctx = r["context"]
        except OSError:
            pass
    # Stable prefix FIRST for cache reuse; volatile timestamp/context metadata goes in tail (F29).
    sections.append(f"# Session rotation handoff for {repo}")

    # 1. Mandatory pinned rules & active memories first (never dropped or truncated silently, F12).
    compile_error = None
    mandatory_section = ""
    try:
        import memory
        if os.path.isdir(memory.memories_dir(repo)):
            mem_budget = max(1000, min(budget // 2, 4000))
            compiled = memory.compile_context(repo, event="rotate", budget=mem_budget)
            omitted_mandatory = compiled.get("omitted_mandatory") or []
            if compiled.get("text"):
                mandatory_section = "## Pinned rules and active memories\n" + compiled["text"]
                if omitted_mandatory:
                    mandatory_section += (
                        "\n- WARNING omitted mandatory memories (read with memory.py get): "
                        + ", ".join(omitted_mandatory)
                    )
                sections.append(mandatory_section)
    except Exception as exc:
        compile_error = str(exc)
        sections.append(f"## Pinned rules and active memories\n- ERROR compiling mandatory memory: {compile_error}")

    # 2. Open terminals to reattach.
    term_dir = Path(project_dir(repo)) / "terminals"
    open_terms = []
    if term_dir.is_dir():
        for p in sorted(term_dir.glob("*.json")):
            try:
                ref = read_json(str(p))
            except ValueError:
                continue
            if isinstance(ref, dict) and ref.get("state") in ("opening", "open"):
                tag = " (adopted)" if ref.get("adopted") else ""
                open_terms.append(
                    f"- task `{ref.get('task') or p.stem}` · {ref.get('machine') or 'local'} · "
                    f"{ref.get('backend') or '?'} · pane `{ref.get('pane') or '-'}`{tag}"
                )
    if open_terms:
        sections.append("## Open terminals\n" + "\n".join(open_terms))

    # 3. Pending staging testers.
    try:
        import log as _log
        pending = _log.pending_testers(repo)
        if pending:
            lines = [f"- PR #{p.get('handoff', {}).get('data', {}).get('pr', '?')} ({p.get('state')})" for p in pending]
            sections.append("## Pending testers\n" + "\n".join(lines))
    except Exception:
        pass

    # 4. Work digest (if work.json exists).
    try:
        from common import work_path
        if os.path.isfile(work_path(repo)):
            import work as _work
            ns = argparse.Namespace(project=repo, gh=False)
            sections.append("## Work digest\n" + _work.cmd_digest(ns))
    except Exception:
        pass

    # 5. Volatile tail (timestamp and previous context size) placed last to keep prefix stable (F29).
    meta = f"## Session metadata\n- Generated: {now()}"
    if last_ctx is not None:
        meta += f"\n- Previous session context: {last_ctx:,} tokens"
    sections.append(meta)

    # Never post-truncate the mandatory prefix; trim only trailing non-mandatory sections (F12).
    prefix_parts = sections[: 2 if mandatory_section else 1]
    tail_parts = sections[len(prefix_parts) :]
    prefix_text = "\n\n".join(prefix_parts)
    if tail_parts:
        full_text = prefix_text + "\n\n" + "\n\n".join(tail_parts)
    else:
        full_text = prefix_text
    if len(full_text) > budget and len(prefix_text) < budget:
        suffix = "\n\n[truncated to budget; inspect work.py digest / memory.py stats for full records]"
        remaining = max(0, budget - len(prefix_text) - len(suffix) - 2)
        trimmed_tail = ("\n\n".join(tail_parts))[:remaining].rstrip()
        text = prefix_text + ("\n\n" + trimmed_tail if trimmed_tail else "") + suffix
    elif len(full_text) > budget:
        # Mandatory prefix alone exceeded budget; preserve intact and signal via compile_error/omitted.
        text = prefix_text
    else:
        text = full_text
    return {
        "repo": repo,
        "text": text,
        "chars": len(text),
        "bytes": len(text.encode("utf-8")),
        "omitted_mandatory": omitted_mandatory,
        "compile_error": compile_error,
    }


def handoff_cli(argv):
    ap = argparse.ArgumentParser(prog="session.py handoff")
    ap.add_argument("--project", required=True, metavar="OWNER/REPO")
    ap.add_argument("--write", action="store_true", help="save to rotation-handoff.md for the next SessionStart")
    ap.add_argument("--budget", type=int, default=8000)
    args = ap.parse_args(argv)
    if not REPO.fullmatch(args.project):
        print(f"session.py: --project must look like owner/name, not {args.project!r}", file=sys.stderr)
        return 2
    built = build_handoff(args.project, budget=max(500, args.budget))
    if args.write:
        dest = rotation_handoff_path(args.project)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            f.write(built["text"] + "\n")
        print(json.dumps({"path": dest, "chars": built["chars"],
                          "omitted_mandatory": built["omitted_mandatory"]}, ensure_ascii=False, indent=2))
    else:
        print(built["text"])
    return 0


def _extract_turn_usage(transcript, harness, cursor):
    """Read new model-call usage from `transcript` starting at byte `cursor['offset']`.
    Returns (summary_or_None, updated_cursor)."""
    size = os.path.getsize(transcript)
    if cursor.get("transcript") != transcript or not isinstance(cursor.get("offset"), int) or cursor["offset"] > size:
        cursor = {"transcript": transcript, "offset": 0, "last_message": None, "codex_total": None}
    offset = cursor["offset"]
    last_msg = cursor.get("last_message")
    codex_total = cursor.get("codex_total")
    calls = inp = cache_read = cache_write = out = 0
    last_ctx = None
    with open(transcript, "rb") as f:
        f.seek(offset)
        while True:
            pos = f.tell()
            raw = f.readline()
            if not raw:
                break
            if not raw.endswith(b"\n"):
                try:
                    entry = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    break  # incomplete trailing line; leave offset at pos
            else:
                try:
                    entry = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    offset = f.tell()
                    continue
            offset = f.tell()
            if not isinstance(entry, dict):
                continue
            if harness == "claude":
                if entry.get("isSidechain") or entry.get("type") != "assistant":
                    continue
                msg = entry.get("message")
                if not isinstance(msg, dict) or msg.get("model") == "<synthetic>":
                    continue
                u = msg.get("usage")
                if not isinstance(u, dict) or not isinstance(u.get("input_tokens"), int):
                    continue
                mid = msg.get("id") or entry.get("requestId")
                out_tok = u.get("output_tokens") if isinstance(u.get("output_tokens"), int) else 0
                if mid and isinstance(last_msg, dict) and last_msg.get("id") == mid:
                    prev_out = last_msg.get("output") or 0
                    if out_tok > prev_out:
                        out += out_tok - prev_out
                        last_msg = {"id": mid, "output": out_tok}
                else:
                    calls += 1
                    c_in = u["input_tokens"]
                    c_read = u.get("cache_read_input_tokens") or 0
                    c_write = u.get("cache_creation_input_tokens") or 0
                    inp += c_in
                    cache_read += c_read
                    cache_write += c_write
                    out += out_tok
                    last_ctx = c_in + c_read + c_write
                    last_msg = {"id": mid, "output": out_tok} if mid else None
            elif harness == "codex":
                payload = entry.get("payload")
                if not (entry.get("type") == "event_msg" and isinstance(payload, dict)
                        and payload.get("type") == "token_count" and isinstance(payload.get("info"), dict)):
                    continue
                info = payload["info"]
                last = info.get("last_token_usage")
                total = info.get("total_token_usage")
                if not isinstance(last, dict) or not isinstance(last.get("input_tokens"), int) \
                        or not isinstance(last.get("output_tokens"), int):
                    continue
                mark = [total.get(k) for k in sorted(total)] if isinstance(total, dict) else None
                if mark is not None and mark == codex_total:
                    continue
                codex_total = mark
                calls += 1
                c_in = last["input_tokens"]
                inp += c_in
                cache_read += last.get("cached_input_tokens") or 0
                cache_write += last.get("cache_write_input_tokens") or 0
                out += last["output_tokens"]
                last_ctx = c_in
    next_cursor = {"transcript": transcript, "offset": offset, "last_message": last_msg, "codex_total": codex_total}
    if calls == 0 and out == 0:
        return None, next_cursor
    return {"calls": calls, "input": inp, "cache_read": cache_read, "cache_write": cache_write,
            "output": out, "context": last_ctx}, next_cursor


def telemetry_capability(harness):
    """Return the declared usage telemetry capability mode for `harness` (F15, F33)."""
    from common import ensure_assay_path
    ensure_assay_path()
    from assay.harness import harness_capabilities
    try:
        return harness_capabilities(harness)["usage_telemetry"]
    except ValueError:
        return "UNAVAILABLE"


def record_turn_usage(name, session, transcript, harness, at):
    """Append one turn's token usage and last-call context size to the project's
    turn-usage.jsonl, persisting the event BEFORE advancing the byte cursor with
    stable event_id deduplication (F27)."""
    from common import ensure_assay_path
    ensure_assay_path()
    from assay.ledger import stable_event_id
    from assay.policy import file_lock

    if not (REPO.fullmatch(name) and session and isinstance(transcript, str) and os.path.isfile(transcript)):
        return None
    state_file = turn_usage_state_path(name)
    lock_file = Path(os.path.dirname(state_file)) / ".turn-usage.lock"
    with file_lock(lock_file):
        try:
            state = read_json(state_file)
        except ValueError:
            state = {}
        if not isinstance(state, dict):
            state = {}
        key = f"{harness}:{session}"
        cursor = state.get(key) if isinstance(state.get(key), dict) else {}
        try:
            summary, next_cursor = _extract_turn_usage(transcript, harness, cursor)
        except OSError:
            return None
        row = None
        if summary is not None:
            event_id = stable_event_id(f"{key}:{transcript}", next_cursor["offset"])
            row = {
                "event_id": event_id,
                "time": at,
                "session": session,
                "harness": harness,
                "telemetry_mode": telemetry_capability(harness),
                **summary,
            }
            threshold = context_warn_threshold(name)
            ctx = row.get("context")
            if threshold > 0 and isinstance(ctx, int) and ctx >= threshold:
                row["rotation_recommended"] = True
            path = turn_usage_path(name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            already_recorded = False
            if os.path.isfile(path):
                try:
                    with open(path, encoding="utf-8") as existing:
                        for raw in existing:
                            if event_id in raw:
                                try:
                                    if json.loads(raw).get("event_id") == event_id:
                                        already_recorded = True
                                        break
                                except ValueError:
                                    continue
                except OSError:
                    pass
            if not already_recorded:
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
        if next_cursor != cursor:
            state[key] = next_cursor
            write_json(state_file, state)
        return row


def record_codex(data):
    root = os.environ.get("AF_FOREMAN_CHECKOUT")
    cwd = data.get("cwd")
    session = native_id(data.get("session_id"))
    transcript = data.get("transcript_path")
    if (root and isinstance(cwd, str) and os.path.realpath(cwd) == root
            and session and isinstance(transcript, str) and os.path.isabs(transcript)):
        at = now()
        name = project(root)
        write_json(codex_record_path(root), {"session": session, "transcript": transcript, "cwd": root})
        register(name, {"session": session, "transcript": transcript, "harness": "codex", "cwd": root,
                        "at": at})
        record_turn_usage(name, session, transcript, "codex", at)
    return 0


def person_text(entry):
    """What the person typed, or None for tool results, notices and meta lines."""
    if entry.get("isMeta"):
        return None
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list):
        content = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
    text = (content or "").strip()
    return None if not text or text.startswith(SKIP) else text


def exchanges(transcript):
    """[(person, foreman's last answer)] per turn, from a transcript file."""
    turns = []
    with open(transcript, encoding="utf-8") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:  # a line cut off by the session's end
                continue
            if entry.get("isSidechain") or entry.get("type") not in ("user", "assistant"):
                continue
            if entry["type"] == "user":
                text = person_text(entry)
                if text:
                    turns.append([text, ""])
            elif turns:
                text = "\n".join(b.get("text", "") for b in (entry.get("message") or {}).get("content") or []
                                 if b.get("type") == "text").strip()
                if text:
                    turns[-1][1] = text
    return turns


def cut(text):
    return text if len(text) <= MESSAGE_MAX else text[:MESSAGE_MAX] + " [...]"


def context(saved, name):
    head = (f"agent-foreman: the earlier foreman session of {name} (session {saved['session']}, last turn "
            f"{saved['at']}, in {saved['cwd']}) has ended. Its last exchanges follow, oldest first; the whole "
            f"conversation is {saved['transcript']}. Follow the skill's \"Resume\" before the person's request.")
    lines, size = [], len(head)
    for person, foreman in reversed(exchanges(saved["transcript"])):
        part = f"\n\n[person] {cut(person)}" + (f"\n\n[foreman] {cut(foreman)}" if foreman else "")
        if size + len(part) > CONTEXT_MAX:
            break
        lines.insert(0, part)
        size += len(part)
    return head + "".join(lines)


def guarded(tool_input):
    """Why a tool call that writes or reads the work record by hand is refused, or None."""
    text = json.dumps(tool_input)
    projects = os.path.join(state_dir(), "projects")
    roots = {projects, projects.replace(os.path.expanduser("~"), "~", 1)}
    if any(root in text for root in roots) and RECORDS.search(text) and "work.py" not in text:
        return ("the work record changes only through work.py (show, read, update, record, link, claim, "
                "adopt); ledger.md and issue-graph.json are replaced by it (work.py migrate)")
    return None


def off_the_dag():
    """[(repo, violation)] from the local work.py check of every project with a work record."""
    import config
    import work
    found = []
    for path in sorted(Path(state_dir(), "projects").glob("*/work.json")):
        try:
            doc = config.read_json(str(path))
            batch = config.load(doc["repo"]).get("ops", {}).get("batch")
            found += [(doc["repo"], v) for v in work.violations(doc, batch, False)]
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "handoff":
        return handoff_cli(sys.argv[2:])
    if len(sys.argv) != 2 or sys.argv[1] not in ("stop", "start", "prompt", "codex", "guard", "codex-guard"):
        print(__doc__, file=sys.stderr)
        return 2
    data = json.load(sys.stdin)
    if sys.argv[1] == "codex":
        return record_codex(data)
    if sys.argv[1] == "codex-guard":
        reason = guarded(data.get("tool_input")) if os.environ.get("AF_FOREMAN_CHECKOUT") else None
        if reason:
            print(reason, file=sys.stderr)
            return 2
        return 0
    if data.get("agent_type") not in AGENT or data.get("agent_id"):
        return 0
    if sys.argv[1] == "guard":
        reason = guarded(data.get("tool_input"))
        if reason:
            print(reason, file=sys.stderr)
            return 2
        return 0
    # The folder the session started in: the foreman may end a turn after a `cd` elsewhere.
    cwd = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    name = project(cwd)
    path = record_path(name)
    if sys.argv[1] == "stop":
        entry = {"session": data["session_id"], "transcript": data["transcript_path"], "cwd": cwd, "at": now()}
        write_json(path, entry)
        register(name, {"session": entry["session"], "transcript": entry["transcript"], "harness": "claude",
                        "cwd": cwd, "at": entry["at"]})
        usage_row = record_turn_usage(name, entry["session"], entry["transcript"], "claude", entry["at"])
        if data.get("stop_hook_active"):
            return 0
        found = off_the_dag()
        if found:
            lines = [f"{repo} {v['id']}: {v['problem']} — {v['fix']}" for repo, v in found]
            print(json.dumps({"decision": "block",
                              "reason": "Work is off the DAG (work.py check). Fix these, or tell the person why "
                                        "they stay:\n" + "\n".join(lines)}, ensure_ascii=False))
            return 0
        if usage_row and usage_row.get("rotation_recommended"):
            limit = context_warn_threshold(name)
            print(json.dumps({
                "systemMessage": (
                    f"agent-foreman: context reached {usage_row['context']:,} tokens (threshold {limit:,}). "
                    f"Rotate cleanly with `session.py handoff --project {name} --write` and start a fresh foreman session."
                ),
            }, ensure_ascii=False))
        return 0
    if sys.argv[1] == "prompt":
        prompt_text = data.get("prompt") or ""
        if REPO.fullmatch(name) and isinstance(prompt_text, str) and prompt_text.strip():
            import memory
            if os.path.isdir(memory.memories_dir(name)):
                recalled = memory.recall_entries(name, prompt_text, session_id=data.get("session_id"),
                                                 budget=CONTEXT_MAX)
                if recalled["text"]:
                    print(json.dumps({"hookSpecificOutput": {
                        "hookEventName": "UserPromptSubmit",
                        "additionalContext": "Project memories recalled for this request:\n" + recalled["text"],
                    }}, ensure_ascii=False))
        return 0
    source = data.get("source")
    if source == "compact":
        if REPO.fullmatch(name):
            import memory
            if os.path.isdir(memory.memories_dir(name)):
                compiled = memory.compile_context(name, event="compact", session_id=data.get("session_id"),
                                                  budget=CONTEXT_MAX)
                if compiled["text"]:
                    print(json.dumps({"hookSpecificOutput": {
                        "hookEventName": "SessionStart",
                        "additionalContext": "Pinned rules and active memories (after compaction):\n" + compiled["text"],
                    }}, ensure_ascii=False))
        return 0
    if source != "startup":
        return 0
    out = {"hookEventName": "SessionStart"}
    if not data.get("session_title"):
        out["sessionTitle"] = f"foreman {name}"
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
    except FileNotFoundError:
        saved = None
    handoff_file = rotation_handoff_path(name) if REPO.fullmatch(name) else None
    if handoff_file and os.path.isfile(handoff_file):
        try:
            with open(handoff_file, encoding="utf-8") as f:
                handoff_text = f.read().strip()
        except OSError:
            handoff_text = ""
        if handoff_text:
            os.replace(handoff_file, handoff_file[:-3] + ".consumed.md")
            out["additionalContext"] = handoff_text[:CONTEXT_MAX]
            print(json.dumps({"hookSpecificOutput": out}, ensure_ascii=False))
            return 0
    parts = []
    if saved and saved["session"] != data["session_id"] and os.path.isfile(saved["transcript"]):
        parts.append(context(saved, name))
    if REPO.fullmatch(name):
        import memory
        if os.path.isdir(memory.memories_dir(name)):
            rem = max(0, CONTEXT_MAX - sum(len(p) for p in parts) - 64)
            if rem > 100:
                compiled = memory.compile_context(name, event="startup", session_id=data.get("session_id"), budget=rem)
                if compiled["text"]:
                    parts.append("Pinned rules and active memories:\n" + compiled["text"])
    if parts:
        out["additionalContext"] = "\n\n".join(parts)
    if len(out) > 1:
        print(json.dumps({"hookSpecificOutput": out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
