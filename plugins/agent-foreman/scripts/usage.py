#!/usr/bin/env python3
"""Token use of the foreman's own conversations, for the retro.

Usage:
  usage.py collect --project OWNER/REPO [--transcript PATH --harness claude|codex]
  usage.py report --project OWNER/REPO [--days N] [--json]

`collect` reads the project's session registry (session.py adds each
foreman session at its first turn's end) and every transcript it lists.
--transcript with --harness adds one past session by hand to the registry
first. It reads each transcript from where the last collect stopped: the
session file keeps the byte offset and the running state, so collecting
twice equals collecting once. A session's numbers go to
`<project folder>/usage/<harness>-<session>.json`. They hold numbers,
category names, tool names, script basenames and file kinds; never message
text, command output, the person's words, account ids or full paths.

Per session it records the calls (model responses of the main thread),
their tokens by kind, the context each call read (Claude: input + cache
read + cache creation; Codex: input) as median, p95 and max, each
compaction with the context before and right after it, what started each
turn (the person, a background-task notification, a scheduled prompt, a
hook block, other) and the calls and context each kind of turn took, the
context's composition by category, and rereads of the same file or command.

Composition is an estimate. Characters of each category are counted in the
history each call carries, read in transcript order: a compaction restarts
it with the summary and the records Claude Code keeps (preservedMessages)
or Codex's replacement history, and Claude's request shape records add the
system prompt and tool definitions. A non-negative least-squares fit of
tokens = a*ASCII + b*non-ASCII + c*blocks + d*thinking tokens + e maps the
counts to the measured context; e stands for what the transcript does not
hold. A session of fewer than 50 calls scales a calibrated prior instead.
Shares are call-weighted: a category's tokens summed over every call that
carried it. The fit's median and p95 error per call are stored with it.

`report` adds up the sessions whose last call is in the last N days and
lists the ten largest sources of context by category and the ten largest
by tool or command family, as candidates for the retro, each with its share
and evidence.

A transcript in a format this script does not know is named with the byte
where reading stopped and what was wrong; its session file is left as it
was, the other sessions are still read, and the exit code is 1.

Exit codes: 1 = a transcript in an unknown format, 2 = bad arguments.
"""
import argparse
import calendar
import hashlib
import json
import os
import re
import sys
import time

from config import REPO, project_dir, read_json, write_json
from session import register, registry_path

VERSION = 1
HARNESSES = ("claude", "codex")
SESSION_ID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
LINE_TYPE = re.compile(rb'^\{\s*"type"\s*:\s*"([^"]+)"')
CLAUDE_TYPES = {"user", "assistant", "attachment", "system", "api-request-shape"}
CODEX_TYPES = {"session_meta", "response_item", "event_msg", "compacted"}
PREFIX = "harness/unseen prefix (fit intercept)"
SHAPE = "harness/system prompt + tool definitions"
TOP = 10  # report candidates per kind
NO_CALLS_BYTES = 1_000_000  # a transcript this long without one call's usage is not in a known format
TRIGGERS = ("person", "task notification", "scheduled prompt", "hook block", "other")
HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = {name[:-3] for name in os.listdir(HERE) if name.endswith(".py")}
NAME = re.compile(r"[^A-Za-z0-9_.:-]+")


class FormatError(Exception):
    pass


# ---------- classification: category names only, never the text itself ----------

def path_kind(p):
    """A coarse kind for a file the foreman reads."""
    if not p:
        return "other"
    name = p.rsplit("/", 1)[-1]
    if "plugins/agent-foreman" in p or "agent-foreman/bundles" in p or "skills/agent-foreman/" in p:
        if name == "SKILL.md":
            return "plugin SKILL.md"
        return "plugin docs (.md)" if name.endswith(".md") else "plugin code"
    if "/.claude/projects/" in p and "/memory/" in p or name == "MEMORY.md":
        return "claude auto-memory"
    if name == "memory.md":
        return "memory.md"
    if re.search(r"/tasks/[\w.-]+\.output$", p):
        return "background task output"
    if name in ("work.json", "ledger.md", "issue-graph.json"):
        return "work record"
    if "agent-foreman/projects/" in p:
        return "project " + name if name in ("log.jsonl", "project.json") else "project notes"
    if "agent-foreman/tasks/" in p or "agent-foreman/testing/" in p:
        return "task folder files"
    if "/.claude/projects/" in p and name.endswith(".jsonl") or "/.codex/sessions/" in p:
        return "session transcripts"
    if "agent-foreman/work/" in p:
        return "work clone files"
    return "other"


AF_SCRIPT = re.compile(r"(?:^|[\s/'\"])([a-z_][a-z0-9_]*)\.py\b(?:\s+([a-z][a-z_-]*)(?=[\s'\";|&)]|$))?")
GH = re.compile(r"\bgh\s+(pr|issue|run|api|repo|search|release|workflow|label)\b(?:\s+([a-z][a-z-]*)(?=\s|$))?")
GIT = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?([a-z][a-z-]*)")
READERS = re.compile(r"(?:^|[;&|(]\s*|\bdo\s+)(cat|tail|head|sed|cut|less|wc|jq|grep|rg|awk)\b")
PATHLIKE = re.compile(r"(/[\w.\-~/$%]+|~/[\w.\-/]+|[\w.-]+/[\w.\-/]+)")
PRIORITY = ["memory.md", "plugin SKILL.md", "plugin docs (.md)", "work record", "project log.jsonl",
            "project project.json", "project notes", "claude auto-memory", "background task output",
            "task folder files", "session transcripts", "work clone files", "plugin code", "other"]


GH_VERBS = {"view", "list", "create", "edit", "close", "comment", "merge", "checks", "diff", "ready", "reopen",
            "status", "review", "checkout", "download", "upload", "watch", "rerun", "cancel", "clone", "code",
            "issues", "prs", "repos", "delete", "develop", "lock", "unlock", "transfer", "update-branch"}
GIT_VERBS = {"add", "am", "apply", "blame", "branch", "checkout", "cherry-pick", "clean", "clone", "commit", "config",
             "describe", "diff", "fetch", "grep", "init", "log", "ls-files", "ls-remote", "merge", "merge-base", "mv",
             "pull", "push", "rebase", "remote", "reset", "restore", "rev-list", "rev-parse", "revert", "rm", "show",
             "stash", "status", "switch", "tag", "worktree"}
_subcommands = {}


def subcommand(script, word):
    """`word` when the plugin's script names it as a quoted string (its
    subcommands do), else ''; a word from prose that mentions the script is dropped."""
    if script not in _subcommands:
        try:
            with open(os.path.join(HERE, script + ".py"), encoding="utf-8") as f:
                _subcommands[script] = set(re.findall(r"""["']([a-z][a-z-]*)["']""", f.read()))
        except OSError:
            _subcommands[script] = set()
    return word if word in _subcommands[script] else ""


def script_kind(script, word):
    if script not in SCRIPTS:
        return f"script {script}.py"  # not the plugin's: its basename only
    return f"af {script}.py {subcommand(script, word)}".strip()


def bash_kind(cmd):
    """(kind, file the command reads or None). The kind names the command family."""
    c = cmd or ""
    scripts = [(s, sub) for s, sub in AF_SCRIPT.findall(c) if s not in ("python3", "python")]
    if scripts and not c.lstrip().startswith(("cat >", "cat <<")):
        s, sub = scripts[0]
        if s == "remote" and len(scripts) > 1:
            return "af remote.py -> " + script_kind(*scripts[1]).split(" ", 1)[1], None
        return script_kind(s, sub), None
    g = GH.search(c)
    if g:
        verb = g.group(2) if g.group(2) in GH_VERBS and g.group(1) != "api" else ""
        return f"gh {g.group(1)} {verb}".strip(), None
    if re.search(r"\bherdr\b", c):
        return "herdr", None
    if re.match(r"\s*rex\s", c) or re.search(r"\brex\s+(capture|run|send|list|ls|whoami|tabs|panes|block)\b", c):
        return "rex", None
    r = READERS.search(c)
    if r:
        paths = [p for p in PATHLIKE.findall(c) if "." in p.rsplit("/", 1)[-1] or "/tasks/" in p]
        paths.sort(key=lambda p: PRIORITY.index(path_kind(p)))
        kind = path_kind(paths[0]) if paths else "other"
        where = "ssh " if re.search(r"\bssh\b", c) else ""
        if r.group(1) in ("grep", "rg"):
            return f"{where}grep/search ({kind})", None
        file = paths[0] if paths and "$" not in c and "." in paths[0].rsplit("/", 1)[-1] else None
        return f"{where}read file via shell ({kind})", file
    gi = GIT.search(c)
    if gi:
        return f"git {gi.group(1)}" if gi.group(1) in GIT_VERBS else "git", None
    if re.search(r"\bssh\b", c):
        return "ssh (other)", None
    if re.search(r"python3?\s+-c", c):
        return "python -c (inline)", None
    if re.match(r"\s*(sleep|wait)\b", c):
        return "sleep/wait", None
    if re.match(r"\s*(ls|find)\b", c):
        return "ls/find", None
    return "other", None


def family(cat):
    """The tool or command family of a tool category, or None:
    `tool result/Bash: af status.py read` -> `Bash: af status.py`."""
    for top in ("tool result/", "tool call input/"):
        if cat.startswith(top):
            name = cat[len(top):]
            tool, _, kind = name.partition(": ")
            if not kind:
                return tool
            if kind.startswith(("af ", "script ", "gh ")):
                words = kind.split(" ")
                kind = " ".join(words[:2]) if not kind.startswith("af remote.py ->") else "af remote.py"
            elif kind.startswith("git "):
                kind = "git"
            return f"{tool}: {kind}"
    return None


SR = "<system-reminder>"


def classify_text(text, meta=False, origin=None, fired=False):
    """(category, trigger or None) of a text block that is not an assistant's."""
    s = text[len(SR):].lstrip() if text.startswith(SR) else text.lstrip()
    head = s[:600]
    if s.startswith("This session is being continued from a previous conversation") or s.startswith("Summary:\n") \
            or "<tools-used-before-summary>" in s[:300]:
        return "compaction/summary", None
    if "was read before the last conversation was summarized" in head or s.startswith("Called the Read tool") \
            or s.startswith("Result of calling the Read tool"):
        return "compaction/file restore", None
    if s.startswith("The following skills were invoked EARLIER"):
        return "skill/re-injected after compaction", None
    if "Base directory for this skill:" in s[:3000] or s.startswith("<skill>"):
        if re.search(r"plugins/agent-foreman|agent-foreman:agent-foreman|<name>agent-foreman</name>", s[:3000]):
            return "skill/agent-foreman SKILL.md load", None
        return "skill/other skill load", None
    if s.startswith("[SYSTEM NOTIFICATION") or "<task-notification>" in s[:2000] or origin == "task_notification":
        return "event/background task notification", "task notification"
    if s.startswith("Background shell") and "is still running" in head:
        return "event/background shell status", None
    if s.startswith(("Stop hook feedback", "Stop hook blocking error")):
        return "hook/Stop block", "hook block"
    if "hook additional context" in s[:200] or s.startswith("SessionStart"):
        return "hook/SessionStart", None
    if "<cross-session-message" in s[:400] or s.startswith("Another Claude session sent a message"):
        return "event/cross-session message", "task notification"
    if origin == "scheduled" or fired:
        return "scheduled prompt", "scheduled prompt"
    if s.startswith("The user sent a new message while you were working"):
        return "person/message sent mid-turn", "person"
    if s.startswith(("<command-name>", "<command-message>", "<local-command")):
        return "person/slash command", "person"
    if s.startswith("[Request interrupted"):
        return "person/interrupt", None
    if s.startswith(("# Environment", "<environment_context>")):
        return "harness/environment", None
    if s.startswith(("Codebase and user instructions are shown below", "# AGENTS.md", "<user_instructions>")):
        return "harness/instructions (CLAUDE.md, AGENTS.md)", None
    if s.startswith(("The following skills are available", "The following deferred tools", "<skills_instructions>",
                     "The following tools just became available", "Available agent types")):
        return "harness/skill + tool listings", None
    if s.startswith(("The following MCP servers", "# MCP Server Instructions")):
        return "harness/MCP instructions", None
    if s.startswith("The user hasn't heard from you"):
        return "harness/progress nudge", None
    if "changed on disk since you last read it" in head:
        return "harness/file changed notices", None
    if text.startswith(SR) or meta or s.startswith("<"):
        return "harness/reminders", None
    return "person/typed message", "person"


ATTACHMENT = {
    "instructions": "harness/instructions (CLAUDE.md, AGENTS.md)",
    "session_context": "harness/reminders",
    "skill_listing": "harness/skill + tool listings",
    "deferred_tools_delta": "harness/skill + tool listings",
    "agent_listing_delta": "harness/skill + tool listings",
    "mcp_instructions_delta": "harness/MCP instructions",
    "invoked_skills": "skill/re-injected after compaction",
    "silent_turn_reminder": "harness/progress nudge",
    "edited_text_file": "harness/file changed notices",
    "task_status": "event/background shell status",
    "hook_blocking_error": "hook/Stop block",
    "hook_additional_context": "hook/SessionStart",
    "hook_success": "hook/SessionStart",
}


def charfeat(text):
    """[ASCII chars, non-ASCII chars]."""
    n = len(text)
    ascii_chars = n if text.isascii() else len(text.encode("ascii", "ignore"))
    return [ascii_chars, n - ascii_chars]


def short_hash(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]


def safe_name(name):
    return NAME.sub("_", str(name or "?"))[:60]


# ---------- the running state of one session ----------

def fresh(harness, session):
    return {"version": VERSION, "harness": harness, "session": session, "offset": 0, "first_at": None,
            "last_at": None, "calls": 0, "tokens": {}, "rows": [], "hist": {}, "htot": [0, 0, 0, 0],
            "weighted": {}, "trail": {"tool": False, "triggers": [], "summary": False}, "turn": None,
            "triggers": {}, "compactions": [], "pending_compaction": False, "last_ctx": None, "tools": {},
            "uses": {}, "keys": {}, "rereads": {}, "message": None, "fired": False, "codex_total": None,
            "pending": None, "output": False, "carried": {}, "shape": None, "records": 0}


class Tally:
    def __init__(self, state):
        self.s = state
        self.record = None  # the Claude record being read, whose part of the history a compaction may keep

    def add(self, cat, text="", blocks=1, think=0):
        f = charfeat(text) + [blocks, think]
        h = self.s["hist"].setdefault(cat, [0, 0, 0, 0])
        for i in range(4):
            h[i] += f[i]
            self.s["htot"][i] += f[i]
        if self.record:
            c = self.s["carried"].setdefault(self.record, {}).setdefault(cat, [0, 0, 0, 0])
            for i in range(4):
                c[i] += f[i]
        return f

    def think(self, tokens):
        self.add("assistant/thinking", blocks=0, think=tokens)

    def trigger(self, kind):
        if kind:
            self.s["trail"]["triggers"].append(kind)

    def tool_use(self, tool_id, label, key=None):
        """A tool call waiting for its result; `key` (kind, path or command) is kept only as a hash."""
        self.s["uses"][label] = self.s["uses"].get(label, 0) + 1
        if tool_id:
            self.s["tools"][tool_id] = [label, [key[0], short_hash(key[1])] if key else None]

    def tool_result(self, tool_id, text, blocks=1):
        label, key = self.s["tools"].pop(tool_id, None) or ["?", None]
        f = self.add("tool result/" + label, text, blocks)
        self.s["trail"]["tool"] = True
        if key:
            self.reread(key[0], key[1], text, f)

    def reread(self, kind, k, text, f):
        """An entry keyed by the hash `k`: a repeat when the key came before, identical when its text did too."""
        r = self.s["rereads"].setdefault(kind, [0, 0, 0, 0, 0, 0])  # entries, repeats, identical, A, N, blocks
        c = short_hash(text)
        if k in self.s["keys"]:
            r[1] += 1
            r[2] += self.s["keys"][k] == c
            for i in range(3):
                r[3 + i] += f[i]
        else:
            r[0] += 1
        self.s["keys"][k] = c

    def begin(self, at):
        """A model call starts: what its context carries and what started it.
        A call begun without usage yet (Codex reports it later) is kept open."""
        s = self.s
        if s["pending"] is not None:
            return
        s["first_at"] = s["first_at"] or at
        for cat, f in s["hist"].items():
            w = s["weighted"].setdefault(cat, [0, 0, 0, 0])
            for i in range(4):
                w[i] += f[i]
        shape = s["shape"]
        if shape:  # the request's system prompt and tools, when the transcript holds them
            w = s["weighted"].setdefault(SHAPE, [0, 0, 0, 0])
            for i in range(4):
                w[i] += shape[i]
        s["rows"].append([None] + [s["htot"][i] + (shape[i] if shape else 0) for i in range(4)])
        trail = s["trail"]
        if trail["tool"] or (not trail["triggers"] and (trail["summary"] or s["turn"])):
            kind = s["turn"] or "other"  # a tool's continuation, a retry, or a turn resumed after compaction
            new = s["turn"] is None
        else:
            kind = next((t for t in TRIGGERS if t in trail["triggers"]), "other")
            new = True
        s["triggers"].setdefault(kind, [0, 0, 0])[0] += new
        s["turn"] = kind
        s["trail"] = {"tool": False, "triggers": [], "summary": False}
        s["pending"] = kind

    def usage(self, at, ctx, tokens):
        """The open call's measured context and tokens."""
        s = self.s
        if s["pending"] is None:
            self.begin(at)
        s["calls"] += 1
        s["last_at"] = at or s["last_at"]
        for k, v in tokens.items():
            s["tokens"][k] = s["tokens"].get(k, 0) + v
        s["rows"][-1][0] = ctx
        t = s["triggers"][s["pending"]]
        t[1] += 1
        t[2] += ctx
        s["pending"] = None
        if s["pending_compaction"]:
            s["compactions"][-1]["after"] = ctx
            s["pending_compaction"] = False
        s["last_ctx"] = ctx

    def turn_ended(self):
        self.s["turn"] = None

    def compact(self, at, trigger, kept=()):
        """The history restarts; Claude Code keeps the `kept` records (preservedMessages) after the summary."""
        s = self.s
        s["compactions"].append({"at": at, "trigger": trigger if trigger in ("auto", "manual") else "other",
                                 "before": s["last_ctx"], "after": None})
        s["pending_compaction"] = True
        s["carried"] = {r: s["carried"][r] for r in kept if r in s["carried"]}
        s["hist"] = {}
        s["htot"] = [0, 0, 0, 0]
        for part in s["carried"].values():
            for cat, f in part.items():
                h = s["hist"].setdefault(cat, [0, 0, 0, 0])
                for i in range(4):
                    h[i] += f[i]
                    s["htot"][i] += f[i]


# ---------- Claude Code transcripts ----------

def shell_label(tool, cmd):
    """(label, reread key) of a shell command: the file it reads, or the command itself."""
    kind, file = bash_kind(cmd)
    if file:
        return f"{tool}: {kind}", ("file: " + path_kind(file), file)
    return f"{tool}: {kind}", ("command: " + family(f"tool result/{tool}: {kind}"), re.sub(r"\s+", " ", cmd).strip())


def claude_tool_label(name, inp):
    """(label, reread key or None) of a tool call."""
    inp = inp if isinstance(inp, dict) else {}
    if name == "Bash":
        cmd = inp.get("command") if isinstance(inp.get("command"), str) else ""
        return shell_label("Bash", cmd)
    if name == "Read":
        fp = inp.get("file_path") if isinstance(inp.get("file_path"), str) else ""
        rng = f"@{inp.get('offset')}+{inp.get('limit')}" if inp.get("offset") or inp.get("limit") else ""
        return "Read: " + path_kind(fp), ("file: " + path_kind(fp), fp + rng)
    return safe_name(name), None


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(x.get("text", "") for x in content if isinstance(x, dict) and isinstance(x.get("text"), str))
    return ""


def claude_record(t, d, where):
    """One transcript record into the tally."""
    s = t.s
    kind = d.get("type")
    if d.get("isSidechain") or kind not in CLAUDE_TYPES:
        return
    t.record = d.get("uuid") if isinstance(d.get("uuid"), str) else None
    if kind == "system":
        if d.get("subtype") == "compact_boundary":
            meta = d.get("compactMetadata") if isinstance(d.get("compactMetadata"), dict) else {}
            kept = (meta.get("preservedMessages") or {}).get("uuids") or []
            t.compact(d.get("timestamp"), meta.get("trigger"), [u for u in kept if isinstance(u, str)])
            s["message"] = None
        elif d.get("subtype") == "scheduled_task_fire":
            s["fired"] = True
        return
    if kind == "api-request-shape":
        shape = d.get("shape") if isinstance(d.get("shape"), dict) else {}
        system = [b.get("text") or "" for b in shape.get("system") or [] if isinstance(b, dict)]
        tools = shape.get("tools") or []
        f = charfeat("".join(system) + json.dumps(tools, ensure_ascii=False))
        s["shape"] = f + [len(system) + len(tools), 0]
        return
    if kind == "attachment":
        a = d.get("attachment") if isinstance(d.get("attachment"), dict) else {}
        rendered = d.get("rendered")
        if not rendered:
            return
        parts = [rendered] if isinstance(rendered, str) else [
            r.get("content") if isinstance(r, dict) and isinstance(r.get("content"), str) else
            json.dumps(r, ensure_ascii=False) for r in rendered] if isinstance(rendered, list) else []
        for text in parts:
            cat = ATTACHMENT.get(a.get("type"))
            trig = None
            if cat is None:
                cat, trig = classify_text(text, meta=True)
            elif cat == "hook/Stop block":
                trig = "hook block"
            t.add(cat, text)
            t.trigger(trig)
            s["trail"]["summary"] |= cat.startswith("compaction/")
            if cat.startswith("skill/"):
                f = charfeat(text) + [1]
                t.reread("skill text", short_hash(cat), text, f)
        return
    m = d.get("message")
    if not isinstance(m, dict):
        raise FormatError(f"{where}: a {kind} record without a message object")
    content = m.get("content")
    if kind == "user":
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if not isinstance(content, list):
            raise FormatError(f"{where}: a user message whose content is neither text nor a list")
        origin = d.get("turnOrigin") if isinstance(d.get("turnOrigin"), str) else None
        for b in content:
            if not isinstance(b, dict):
                continue
            bt = b.get("type")
            if bt == "tool_result":
                c = b.get("content")
                images = sum(1 for x in c if isinstance(x, dict) and x.get("type") == "image") \
                    if isinstance(c, list) else 0
                t.tool_result(b.get("tool_use_id"), text_of(c), 1 + images)
            elif bt == "text":
                text = b.get("text") or ""
                if d.get("isCompactSummary"):
                    cat, trig = "compaction/summary", None
                elif d.get("hookText"):
                    cat, trig = "hook/Stop block", "hook block"
                else:
                    cat, trig = classify_text(text, bool(d.get("isMeta")), origin, s["fired"] and bool(d.get("isMeta")))
                if trig == "scheduled prompt":
                    s["fired"] = False
                t.add(cat, text)
                t.trigger(trig)
                s["trail"]["summary"] |= cat == "compaction/summary"
                if cat.startswith("skill/"):
                    t.reread("skill text", short_hash(cat), text, charfeat(text) + [1])
            elif bt == "image":
                t.add("person/image")
            else:
                t.add("other/" + safe_name(bt), json.dumps(b, ensure_ascii=False))
        return
    # assistant
    if m.get("model") == "<synthetic>":
        return
    u = m.get("usage")
    if not isinstance(u, dict) or not isinstance(u.get("input_tokens"), int):
        raise FormatError(f"{where}: an assistant record without message.usage input_tokens")
    mid = m.get("id") or d.get("requestId")
    thinking = ((u.get("output_tokens_details") or {}).get("thinking_tokens")) or 0
    cur = s["message"]
    if cur is None or cur["id"] != mid:
        t.begin(d.get("timestamp"))
        cur = s["message"] = {"id": mid, "output": None, "thinking": 0, "has_thinking": False}
    if isinstance(u.get("output_tokens"), int):  # a streamed record may carry only part of the usage
        if cur["output"] is None:
            tokens = {"input": u["input_tokens"], "cache read": u.get("cache_read_input_tokens") or 0,
                      "cache creation": u.get("cache_creation_input_tokens") or 0, "output": u["output_tokens"]}
            t.usage(d.get("timestamp"), tokens["input"] + tokens["cache read"] + tokens["cache creation"], tokens)
            cur["output"] = u["output_tokens"]
        elif u["output_tokens"] > cur["output"]:
            s["tokens"]["output"] += u["output_tokens"] - cur["output"]
            cur["output"] = u["output_tokens"]
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        bt = b.get("type")
        if bt == "text":
            t.add("assistant/text", b.get("text") or "")
        elif bt in ("thinking", "redacted_thinking"):
            t.add("assistant/thinking", b.get("thinking") or "")
            cur["has_thinking"] = True
        elif bt == "tool_use":
            label, key = claude_tool_label(b.get("name"), b.get("input"))
            t.add("tool call input/" + label, json.dumps(b.get("input"), ensure_ascii=False))
            t.tool_use(b.get("id"), label, key)
        else:
            t.add("assistant/other", json.dumps(b, ensure_ascii=False))
    if cur["has_thinking"] and thinking > cur["thinking"]:
        t.think(thinking - cur["thinking"])
        cur["thinking"] = thinking
    if m.get("stop_reason") == "end_turn":
        t.turn_ended()


# ---------- Codex transcripts ----------

CODEX_SHELL = {"exec_command", "shell", "local_shell", "container.exec", "shell_command"}
JS_CMD = re.compile(r"""\bcmd\s*:\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`)""")


def codex_tool_label(name, args):
    cmd = None
    if name in CODEX_SHELL:
        try:
            a = json.loads(args) if isinstance(args, str) else args
        except ValueError:
            a = {}
        a = a if isinstance(a, dict) else {}
        c = a.get("cmd") if "cmd" in a else a.get("command")
        cmd = " ".join(map(str, c)) if isinstance(c, list) else c if isinstance(c, str) else None
    elif name == "exec" and isinstance(args, str):
        m = JS_CMD.search(args)
        if m:
            try:
                cmd = json.loads(m.group(1)) if m.group(1)[0] == '"' else m.group(1)[1:-1]
            except ValueError:
                cmd = m.group(1)[1:-1]
    if cmd is None:
        return safe_name(name), None
    return shell_label("shell", cmd)


OUTPUT_ITEMS = {"reasoning", "function_call", "custom_tool_call", "local_shell_call"}


def codex_item(t, it, replay=False, at=None):
    """One response item (or one item of a compaction's replacement history).
    The first model output after anything else begins a call; its usage
    (token_count) may come after the tool output it led to."""
    s = t.s
    kind = it.get("type")
    output = kind in OUTPUT_ITEMS or kind == "message" and it.get("role") == "assistant"
    if not replay:
        if output and not s["output"]:
            t.begin(at)
        s["output"] = output
    if kind == "message":
        text = "".join(c.get("text", "") for c in it.get("content") or [] if isinstance(c, dict)
                       and isinstance(c.get("text"), str))
        role = it.get("role")
        if role == "assistant":
            t.add("assistant/text", text)
            return
        if role in ("developer", "system"):
            cat, trig = classify_text(text, meta=True)
            if cat in ("harness/reminders", "person/typed message"):
                cat = "harness/system prompt"
            t.add(cat, text)
            return
        cat, trig = classify_text(text)
        t.add(cat, text)
        if not replay:
            t.trigger(trig)
    elif kind == "additional_tools":
        t.add("harness/tool definitions", json.dumps(it.get("tools"), ensure_ascii=False))
    elif kind == "reasoning":
        summary = "".join(x.get("text", "") for x in it.get("summary") or [] if isinstance(x, dict))
        t.add("assistant/thinking", summary)
    elif kind in ("function_call", "custom_tool_call", "local_shell_call"):
        name = it.get("name") or ("local_shell" if kind == "local_shell_call" else "?")
        args = it.get("arguments") if kind == "function_call" else it.get("input") if kind == "custom_tool_call" \
            else (it.get("action") or {}).get("command")
        label, key = codex_tool_label(name, args)
        t.add("tool call input/" + label, args if isinstance(args, str) else json.dumps(args, ensure_ascii=False))
        if replay:
            s["tools"][it.get("call_id")] = [label, None]
        else:
            t.tool_use(it.get("call_id"), label, key)
    elif kind in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
        out = it.get("output")
        text = out if isinstance(out, str) else text_of(out) if isinstance(out, list) else \
            json.dumps(out, ensure_ascii=False)
        if replay:
            label = (s["tools"].get(it.get("call_id")) or ["?"])[0]
            t.add("tool result/" + label, text)
        else:
            t.tool_result(it.get("call_id"), text)
    elif kind == "compaction":
        t.add("compaction/summary", it.get("encrypted_content") or "")
        s["trail"]["summary"] = True
    else:
        t.add("other/" + safe_name(kind), json.dumps(it, ensure_ascii=False))


def codex_record(t, d, where):
    s = t.s
    kind = d.get("type")
    p = d.get("payload")
    if kind not in CODEX_TYPES:
        return
    if not isinstance(p, dict):
        raise FormatError(f"{where}: a {kind} record without a payload object")
    if kind == "response_item":
        codex_item(t, p, at=d.get("timestamp"))
    elif kind == "compacted":
        t.compact(d.get("timestamp"), "auto")
        for it in p.get("replacement_history") or []:
            if isinstance(it, dict):
                codex_item(t, it, replay=True)
        s["trail"]["summary"] = True
    elif kind == "event_msg" and p.get("type") == "token_count" and p.get("info") is not None:
        info = p["info"]
        last = info.get("last_token_usage") if isinstance(info, dict) else None
        total = info.get("total_token_usage") if isinstance(info, dict) else None
        if not isinstance(last, dict) or not isinstance(last.get("input_tokens"), int) \
                or not isinstance(last.get("output_tokens"), int):
            raise FormatError(f"{where}: a token_count event without last_token_usage input_tokens and output_tokens")
        mark = [total.get(k) for k in sorted(total)] if isinstance(total, dict) else None
        if mark is not None and mark == s["codex_total"]:
            return  # the same usage repeated (a rate-limit update)
        s["codex_total"] = mark
        tokens = {"input": last["input_tokens"], "cached": last.get("cached_input_tokens") or 0,
                  "cache write": last.get("cache_write_input_tokens") or 0, "output": last["output_tokens"],
                  "reasoning": last.get("reasoning_output_tokens") or 0}
        t.usage(d.get("timestamp"), tokens["input"], tokens)
        if tokens["reasoning"]:
            t.think(tokens["reasoning"])
    elif kind == "event_msg" and p.get("type") in ("task_complete", "turn_aborted"):
        t.turn_ended()


# ---------- reading a transcript from where the last collect stopped ----------

def parse(state, path):
    """Read the new complete lines of `path` into `state`. Raises FormatError."""
    t = Tally(state)
    harness = state["harness"]
    handle = claude_record if harness == "claude" else codex_record
    known = CLAUDE_TYPES if harness == "claude" else CODEX_TYPES
    seen = 0
    with open(path, "rb") as f:
        f.seek(state["offset"])
        offset = state["offset"]
        for raw in f:
            if not raw.endswith(b"\n"):
                break  # a line still being written; the next collect reads it
            where = f"{os.path.basename(path)} byte {offset}"
            offset += len(raw)
            state["offset"] = offset  # a failed read is never saved, so this may run ahead of the handling
            if not raw.strip():
                continue
            m = LINE_TYPE.match(raw)
            if m and m.group(1).decode() not in known and state["records"] + seen > 0:
                continue  # a record this script does not read (api-request, data-flow-records, ...)
            try:
                d = json.loads(raw)
            except ValueError:
                raise FormatError(f"{where}: not a JSON line") from None
            if not isinstance(d, dict) or not isinstance(d.get("type"), str):
                raise FormatError(f"{where}: a record without a type")
            if state["records"] + seen == 0:
                first = d["type"]
                if harness == "claude" and first in CODEX_TYPES - CLAUDE_TYPES:
                    raise FormatError(f"{where}: this is a Codex transcript, not a Claude Code one")
                if harness == "codex" and first != "session_meta":
                    raise FormatError(f"{where}: a Codex transcript starts with session_meta, not {first!r}")
            if d["type"] in known:
                seen += 1
            handle(t, d, where)
    if state["records"] + seen == 0 and state["offset"] > 0:
        raise FormatError(f"{os.path.basename(path)}: no {harness} records in {state['offset']} bytes")
    if state["calls"] == 0 and state["offset"] >= NO_CALLS_BYTES:
        raise FormatError(f"{os.path.basename(path)}: no model call with token usage in {state['offset']} bytes")
    state["records"] += seen


# ---------- the fit and the numbers kept per session ----------

def solve(rows, cols):
    """Non-negative least squares of ctx ~ the given columns of [features..., 1]:
    solve, drop the most negative coefficient, solve again."""
    active = list(cols)
    while active:
        k = len(active)
        scale = [max(1.0, max(abs(r[1 + c]) for r in rows)) for c in active]
        ata = [[0.0] * k for _ in range(k)]
        atb = [0.0] * k
        for r in rows:
            x = [r[1 + c] / scale[i] for i, c in enumerate(active)]
            for i in range(k):
                xi = x[i]
                atb[i] += xi * r[0]
                row = ata[i]
                for j in range(k):
                    row[j] += xi * x[j]
        coef = gauss(ata, atb)
        if coef is None:
            return None
        coef = [c / scale[i] for i, c in enumerate(coef)]
        if min(coef) >= 0:
            return dict(zip(active, coef))
        active.pop(coef.index(min(coef)))
    return None


def gauss(a, b):
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            return None
        m[col], m[piv] = m[piv], m[col]
        for r in range(n):
            if r != col and m[r][col]:
                f = m[r][col] / m[col][col]
                m[r] = [x - f * y for x, y in zip(m[r], m[col])]
    return [m[i][n] / m[i][i] for i in range(n)]


FEATURES = ("ascii", "non-ascii", "blocks", "thinking", "intercept")
# tables.md's calibration over 17,820 Claude calls (issue #82): the coefficients
# a session with too few calls to fit its own uses, with only the intercept fitted.
PRIOR = (0.3302, 1.2026, 97.7, 1.191)
MIN_FIT_CALLS = 50


def percentile(values, q):
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, max(0, int(round(q * len(v) + 0.5)) - 1))]


def fit(rows):
    """{coef, calls, method, median_error, p95_error, median_signed_error} or None.
    A session with MIN_FIT_CALLS calls or more gets its own coefficients; a
    shorter one scales PRIOR and fits only that scale and the intercept."""
    rows = [r + [1] for r in rows if r[0]]
    if not rows:
        return None
    coef = None
    method = "least squares"
    if len(rows) >= MIN_FIT_CALLS:
        coef = solve(rows, [i for i in range(5) if any(r[1 + i] for r in rows)])
    if coef is None:
        method = "prior"
        prior = [[r[0], sum(PRIOR[i] * r[1 + i] for i in range(4)), 1] for r in rows]
        two = solve(prior, [0, 1]) if len(rows) > 1 else None
        if two is None:
            two = {0: sum(r[0] for r in prior) / max(1, sum(r[1] for r in prior))}
        coef = {i: PRIOR[i] * two.get(0, 0.0) for i in range(4)} | {4: two.get(1, 0.0)}
    full = [coef.get(i, 0.0) for i in range(5)]
    errors = [(sum(full[i] * r[1 + i] for i in range(5)) - r[0]) / r[0] for r in rows]
    absolute = [abs(e) for e in errors]
    return {"coef": {FEATURES[i]: round(full[i], 4) for i in range(5)}, "calls": len(rows), "method": method,
            "median_error": round(percentile(absolute, 0.5), 4), "p95_error": round(percentile(absolute, 0.95), 4),
            "median_signed_error": round(percentile(errors, 0.5), 4)}


def summary(state):
    """The numbers of one session, recomputed from its running state."""
    s = state
    ctx = [r[0] for r in s["rows"] if r[0] is not None]
    f = fit(s["rows"])
    tokens_by_cat = {}
    if f:
        c = [f["coef"][k] for k in FEATURES[:4]]
        for cat, w in s["weighted"].items():
            tokens_by_cat[cat] = sum(c[i] * w[i] for i in range(4))
        tokens_by_cat[PREFIX] = f["coef"]["intercept"] * s["calls"]
    total_est = sum(tokens_by_cat.values()) or 1
    total_ctx = sum(ctx)
    composition = {k: round(v / total_est, 5) for k, v in sorted(tokens_by_cat.items(), key=lambda kv: -kv[1])
                   if v > 0}
    rereads = {}
    for kind, r in sorted(s["rereads"].items()):
        est = sum(f["coef"][FEATURES[i]] * r[3 + i] for i in range(3)) if f else None
        rereads[kind] = {"entries": r[0], "repeats": r[1], "identical": r[2],
                         "repeat_tokens": round(est) if est is not None else None}
    triggers = {k: {"turns": v[0], "calls": v[1], "context": v[2],
                    "share_of_calls": round(v[1] / s["calls"], 4) if s["calls"] else 0,
                    "share_of_context": round(v[2] / total_ctx, 4) if total_ctx else 0}
                for k, v in sorted(s["triggers"].items(), key=lambda kv: -kv[1][1])}
    return {
        "calls": s["calls"], "first_at": s["first_at"], "last_at": s["last_at"], "tokens": s["tokens"],
        "context": {"total": total_ctx, "first": ctx[0] if ctx else None, "median": percentile(ctx, 0.5),
                    "p95": percentile(ctx, 0.95), "max": max(ctx) if ctx else None},
        "compactions": s["compactions"], "triggers": triggers, "composition": composition, "fit": f,
        "rereads": rereads, "tool_calls": dict(sorted(s["uses"].items(), key=lambda kv: -kv[1])),
    }


def session_path(repo, harness, session):
    return os.path.join(project_dir(repo), "usage", f"{harness}-{session}.json")


def collect_one(repo, entry):
    harness, session, transcript = entry["harness"], entry["session"], entry["transcript"]
    path = session_path(repo, harness, session)
    saved = read_json(path)
    state = saved.get("state") if saved.get("version") == VERSION else None
    state = state or fresh(harness, session)
    before = state["offset"]
    if not os.path.isfile(transcript):
        return {"session": session, "harness": harness, "status": "transcript gone" if before else "no transcript"}
    if os.path.getsize(transcript) < before:
        raise FormatError(f"{os.path.basename(transcript)}: shorter than the {before} bytes already read")
    parse(state, transcript)
    if state["offset"] != before or not saved:
        write_json(path, {"version": VERSION, "harness": harness, "session": session, **summary(state), "state": state})
    return {"session": session, "harness": harness, "status": "read", "bytes": state["offset"] - before,
            "calls": state["calls"]}


def registry(repo):
    entries, seen = [], set()
    try:
        with open(registry_path(repo), encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict) or e.get("harness") not in HARNESSES \
                        or not isinstance(e.get("transcript"), str) or not SESSION_ID.fullmatch(str(e.get("session"))):
                    continue
                if (e["harness"], e["session"]) not in seen:
                    seen.add((e["harness"], e["session"]))
                    entries.append(e)
    except FileNotFoundError:
        pass
    return entries


def collect(repo, transcript=None, harness=None):
    if transcript:
        found = SESSION_ID.findall(os.path.basename(transcript))
        if not found:
            print(f"usage.py: {transcript}: the file name holds no session id", file=sys.stderr)
            return 2
        if not os.path.isfile(transcript):
            print(f"usage.py: {transcript}: no such file", file=sys.stderr)
            return 2
        register(repo, {"session": found[-1].lower(), "transcript": os.path.abspath(transcript), "harness": harness,
                        "cwd": None, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    results, failed = [], 0
    for entry in registry(repo):
        try:
            results.append(collect_one(repo, entry))
        except FormatError as e:
            failed += 1
            print(f"usage.py: {e}. The transcript format is not one usage.py knows; its numbers were not "
                  f"changed. Update usage.py for this {entry['harness']} version.", file=sys.stderr)
            results.append({"session": entry["session"], "harness": entry["harness"], "status": "unknown format"})
    print(json.dumps({"project": repo, "sessions": results}, indent=2))
    return 1 if failed else 0


# ---------- report ----------

def epoch(at):
    try:
        return calendar.timegm(time.strptime(at[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


def report(repo, days=None, top=TOP):
    folder = os.path.join(project_dir(repo), "usage")
    since = time.time() - days * 86400 if days else None
    sessions = []
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not name.endswith(".json"):
            continue
        doc = read_json(os.path.join(folder, name))
        if doc.get("version") != VERSION or not doc.get("calls"):
            continue
        if since and (epoch(doc.get("last_at")) or 0) < since:
            continue
        sessions.append(doc)
    ctx_all = sorted(r[0] for d in sessions for r in d["state"]["rows"] if r[0] is not None)
    total_ctx = sum(ctx_all)
    tokens, triggers, cats, fams, uses, rereads = {}, {}, {}, {}, {}, {}
    for d in sessions:
        for k, v in d["tokens"].items():
            tokens[f"{d['harness']} {k}"] = tokens.get(f"{d['harness']} {k}", 0) + v
        for k, v in d["triggers"].items():
            t = triggers.setdefault(k, [0, 0, 0])
            t[0] += v["turns"]
            t[1] += v["calls"]
            t[2] += v["context"]
        for cat, share in d["composition"].items():
            est = share * d["context"]["total"]  # the estimate scaled to the session's measured context
            cats[cat] = cats.get(cat, 0) + est
            fam = family(cat)
            if fam:
                fams[fam] = fams.get(fam, 0) + est
        for label, n in d["tool_calls"].items():
            fam = family("tool result/" + label)
            uses[fam] = uses.get(fam, 0) + n
        for kind, r in d["rereads"].items():
            x = rereads.setdefault(kind, [0, 0, 0])
            x[0] += r["repeats"]
            x[1] += r["identical"]
            x[2] += r["repeat_tokens"] or 0
    calls = sum(d["calls"] for d in sessions)
    compactions = [c for d in sessions for c in d["compactions"]]
    after = [c["after"] for c in compactions if c.get("after")]
    est_total = sum(cats.values()) or 1

    def reread_for(fam):
        for kind, (repeats, identical, tok) in rereads.items():
            if kind.startswith("command: ") and kind[len("command: "):] == fam:
                return {"repeats": repeats, "identical": identical, "repeat_tokens": round(tok)}
        return None

    candidates = []
    for cat, est in sorted(cats.items(), key=lambda kv: -kv[1])[:top]:
        ev = {"tokens_read": round(est), "sessions": sum(1 for d in sessions if cat in d["composition"])}
        if cat == "skill/re-injected after compaction":
            ev["compactions"] = len(compactions)
        if cat in ("assistant/thinking",):
            ev["calls"] = calls
        candidates.append({"kind": "category", "source": cat, "share": round(est / est_total, 4), "evidence": ev})
    for fam, est in sorted(fams.items(), key=lambda kv: -kv[1])[:top]:
        ev = {"tokens_read": round(est), "tool_calls": uses.get(fam, 0)}
        rr = reread_for(fam)
        if rr and rr["repeats"]:
            ev["rereads"] = rr
        candidates.append({"kind": "family", "source": fam, "share": round(est / est_total, 4), "evidence": ev})
    return {
        "project": repo, "days": days, "sessions": len(sessions), "calls": calls, "tokens": tokens,
        "context": {"total": total_ctx, "median": percentile(ctx_all, 0.5), "p95": percentile(ctx_all, 0.95),
                    "max": ctx_all[-1] if ctx_all else None},
        "compactions": {"count": len(compactions), "median_context_after": percentile(after, 0.5)},
        "triggers": {k: {"turns": v[0], "calls": v[1], "share_of_calls": round(v[1] / calls, 4) if calls else 0,
                         "share_of_context": round(v[2] / total_ctx, 4) if total_ctx else 0}
                     for k, v in sorted(triggers.items(), key=lambda kv: -kv[1][1])},
        "candidates": candidates,
        "fit": [{"session": d["session"], "harness": d["harness"], **{k: (d["fit"] or {}).get(k) for k in
                                                                       ("calls", "median_error", "p95_error")}}
                for d in sessions],
    }


def k(n):
    return "-" if n is None else f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}k" if n >= 1e3 else str(n)


def pct(x):
    return f"{100 * x:.1f}%"


def show(r):
    lines = [f"{r['project']}: {r['sessions']} foreman sessions, {r['calls']} calls"
             + (f" in the last {r['days']} days" if r["days"] else ""),
             "tokens: " + ", ".join(f"{name} {k(v)}" for name, v in r["tokens"].items()),
             f"context per call: median {k(r['context']['median'])}, p95 {k(r['context']['p95'])}, "
             f"max {k(r['context']['max'])}; {r['compactions']['count']} compactions, median context after "
             f"{k(r['compactions']['median_context_after'])}",
             "turns started by: " + ", ".join(f"{name} {v['turns']} turns / {pct(v['share_of_calls'])} of calls / "
                                               f"{pct(v['share_of_context'])} of context"
                                               for name, v in r["triggers"].items()),
             "", "largest context sources (estimate, call-weighted share):"]
    for c in r["candidates"]:
        ev = ", ".join(f"{name} {json.dumps(v) if isinstance(v, dict) else k(v) if name == 'tokens_read' else v}"
                       for name, v in c["evidence"].items())
        lines.append(f"  {pct(c['share']):>6}  {c['kind']:<8} {c['source']}  ({ev})")
    lines.append("")
    lines.append("estimate error per call: " + "; ".join(
        f"{f['harness']} {f['session'][:8]} median {pct(f['median_error'])} p95 {pct(f['p95_error'])}"
        if f["median_error"] is not None else f"{f['harness']} {f['session'][:8]} no fit" for f in r["fit"]))
    return "\n".join(lines)


def main(argv):
    ap = argparse.ArgumentParser(prog="usage.py", description="token use of the foreman's own sessions")
    ap.add_argument("command", choices=["collect", "report"])
    ap.add_argument("--project", required=True, metavar="OWNER/REPO")
    ap.add_argument("--transcript", help="collect: add this past session's transcript to the registry first")
    ap.add_argument("--harness", choices=HARNESSES, help="collect: the harness that wrote --transcript")
    ap.add_argument("--days", type=int, help="report: only sessions whose last call is in the last N days")
    ap.add_argument("--json", action="store_true", help="report: print JSON")
    args = ap.parse_args(argv)
    if not REPO.match(args.project):
        print(f"usage.py: --project must look like owner/name, not {args.project!r}", file=sys.stderr)
        return 2
    if args.command == "collect":
        if bool(args.transcript) != bool(args.harness):
            print("usage.py: --transcript and --harness go together", file=sys.stderr)
            return 2
        return collect(args.project, args.transcript, args.harness)
    if args.transcript or args.harness:
        print("usage.py: --transcript and --harness are for collect", file=sys.stderr)
        return 2
    if args.days is not None and args.days < 1:
        print("usage.py: --days takes a positive number", file=sys.stderr)
        return 2
    r = report(args.project, args.days)
    print(json.dumps(r, indent=2) if args.json else show(r))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
