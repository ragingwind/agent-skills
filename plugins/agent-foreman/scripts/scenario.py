#!/usr/bin/env python3
"""Run a task's scenario.md and compare each step's output with its Expect lines.

  scenario.py run FILE [--dir DIR] [--write] [--timeout SECONDS]

A step is a `### N · <act>` heading with an `expect` block after **Expect**
and one or more `bash` blocks after **Do**:

    **Expect**

    ```expect
    platform: http://127.0.0.1:{n}
    {"status":"ok"}
    ```

Every step's commands run in order in one bash process started in DIR (the
default is the current directory), with `set -eo pipefail`: a variable set
in one step holds in the next, and the first failing command, also inside a
pipeline, fails its step and stops the run. Each Expect line must appear in
the step's output, in order, as part of a line; `{n}` stands for a number
and `{*}` for any text, for what changes from run to run (ids, times,
ports, versions).

Before running, a step with no command, no Expect line, or a `<...>`
placeholder in a command is a problem, and nothing runs.

It prints one JSON object: `steps` ({step, ok, exit, missing}), `ok`, `head`
(DIR's commit) and `problems`. --write fills each step's Agent block with its
output (the last LINES lines, saying how many were cut) and sets the Closing
section's `Verdict:` and `Ran at:` lines.

Exit 0 when every step passed, 1 when a step failed, 2 on problems or bad
arguments.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

STEP = re.compile(r"^###\s+(\d+)\s*·.*$", re.M)
FENCE = re.compile(r"^(`{3,})([\w-]*)[^\n]*\n(.*?)^\1[ \t]*$", re.M | re.S)
LABEL = re.compile(r"^\*\*(Expect|Do|Agent)\*\*", re.M)
PLACEHOLDER = re.compile(r"<[A-Za-z][^<>\n]*>")
LINES = 200


def steps(text):
    """[(number, start, end)] of each step's span in the text."""
    heads = list(STEP.finditer(text))
    closing = re.search(r"^##\s+Closing\b", text, re.M)
    out = []
    for i, head in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else (closing.start() if closing else len(text))
        out.append((int(head.group(1)), head.start(), end))
    return out


def parts(body):
    """{"Expect": [lines], "Do": [command blocks], "Agent": (start, end) of its fence body or None}."""
    found = {"Expect": [], "Do": [], "Agent": None}
    labels = list(LABEL.finditer(body))
    for i, label in enumerate(labels):
        end = labels[i + 1].start() if i + 1 < len(labels) else len(body)
        for fence in FENCE.finditer(body, label.end(), end):
            name, lang = label.group(1), fence.group(2)
            if name == "Expect" and lang == "expect":
                found["Expect"] += [l for l in fence.group(3).splitlines() if l.strip()]
            elif name == "Do" and lang in ("bash", "sh", "shell"):
                found["Do"].append(fence.group(3))
            elif name == "Agent" and found["Agent"] is None:
                found["Agent"] = (fence.start(3), fence.end(3))
    return found


def pattern(line):
    out = []
    for piece in re.split(r"(\{n\}|\{\*\})", line.strip()):
        out.append(r"-?\d+(?:[.,]\d+)*" if piece == "{n}" else ".*?" if piece == "{*}" else re.escape(piece))
    return re.compile("".join(out))


def missing(expect, output):
    """The Expect lines not found in order in the output."""
    lines, at, out = output.splitlines(), 0, []
    for want in expect:
        rx = pattern(want)
        hit = next((i for i in range(at, len(lines)) if rx.search(lines[i])), None)
        if hit is None:
            out.append(want)
        else:
            at = hit + 1
    return out


def plan(text):
    found, problems = [], []
    spans = steps(text)
    if not spans:
        problems.append("no numbered steps")
    for number, start, end in spans:
        p = parts(text[start:end])
        if not p["Do"]:
            problems.append(f"step {number} has no bash block under **Do**")
        if not p["Expect"]:
            problems.append(f"step {number} has no expect block under **Expect**")
        for block in p["Do"]:
            if m := PLACEHOLDER.search(block):
                problems.append(f"step {number} has the placeholder {m.group(0)} in a command")
        found.append((number, start, end, p))
    return found, problems


def run(found, where, timeout):
    """{number: (exit or None when not reached, output)}."""
    with tempfile.TemporaryDirectory(prefix="scenario-") as tmp:
        driver = ["set -eo pipefail"]
        for number, _, _, p in found:
            script = os.path.join(tmp, f"{number}.sh")
            with open(script, "w", encoding="utf-8") as f:
                f.write("\n".join(p["Do"]))
            out, rc = os.path.join(tmp, f"{number}.out"), os.path.join(tmp, f"{number}.rc")
            driver += [f"exec >{out} 2>&1 </dev/null", f": >{rc}.started", f". {script}", f"echo 0 >{rc}"]
        with open(os.path.join(tmp, "driver.sh"), "w", encoding="utf-8") as f:
            f.write("\n".join(driver) + "\n")
        try:
            done = subprocess.run(["bash", "--noprofile", "--norc", os.path.join(tmp, "driver.sh")], cwd=where,
                                  timeout=timeout, stdin=subprocess.DEVNULL)
            code = done.returncode
        except subprocess.TimeoutExpired:
            code = 124
        results = {}
        for number, _, _, _ in found:
            base = os.path.join(tmp, f"{number}")
            output = open(base + ".out", encoding="utf-8", errors="replace").read() \
                if os.path.exists(base + ".out") else ""
            if os.path.exists(base + ".rc"):
                results[number] = (0, output)
            elif os.path.exists(base + ".rc.started"):
                results[number] = (code or 1, output)
            else:
                results[number] = (None, "")
        return results


def head(where):
    out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=where, capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else None


def fill(text, found, results, ok, commit):
    edits = []
    for number, start, _, p in found:
        exit_code, output = results[number]
        if p["Agent"] is None:
            continue
        lines = output.rstrip("\n").splitlines()
        if exit_code is None:
            lines = ["(not run: an earlier step failed)"]
        elif len(lines) > LINES:
            lines = [f"({len(lines) - LINES} earlier lines cut)"] + lines[-LINES:]
        if exit_code not in (None, 0):
            lines.append(f"(exit {exit_code})")
        edits.append((start + p["Agent"][0], start + p["Agent"][1], "\n".join(lines) + "\n"))
    for a, b, new in sorted(edits, reverse=True):
        text = text[:a] + new + text[b:]
    verdict = f"Verdict: {'pass' if ok else 'fail'}\nRan at: {commit or 'unknown'}"
    closing = re.search(r"^##\s+Closing\b[^\n]*\n", text, re.M)
    if not closing:
        return text.rstrip("\n") + f"\n\n## Closing\n\n{verdict}\n"
    body = text[closing.end():]
    body = re.sub(r"^\s*Ran at:.*\n?", "", body, flags=re.M)
    if re.search(r"^\s*Verdict:.*$", body, re.M):
        body = re.sub(r"^\s*Verdict:.*$", verdict, body, count=1, flags=re.M)
    else:
        body = f"\n{verdict}\n" + body
    return text[:closing.end()] + body


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("run",))
    ap.add_argument("file")
    ap.add_argument("--dir", default=".")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--timeout", type=float, default=3600)
    args = ap.parse_args(argv)
    try:
        with open(args.file, encoding="utf-8") as f:
            text = f.read()
    except OSError as error:
        print(f"scenario.py: {error}", file=sys.stderr)
        return 2
    if not os.path.isdir(args.dir):
        print(f"scenario.py: no directory {args.dir}", file=sys.stderr)
        return 2
    found, problems = plan(text)
    if problems:
        print(json.dumps({"ok": False, "problems": problems, "steps": []}))
        return 2
    results = run(found, args.dir, args.timeout)
    report = []
    for number, _, _, p in found:
        exit_code, output = results[number]
        lost = p["Expect"] if exit_code is None else missing(p["Expect"], output)
        report.append({"step": number, "ok": exit_code == 0 and not lost, "exit": exit_code, "missing": lost})
    ok = all(r["ok"] for r in report)
    commit = head(args.dir)
    if args.write:
        with open(args.file, "w", encoding="utf-8") as f:
            f.write(fill(text, found, results, ok, commit))
    print(json.dumps({"ok": ok, "head": commit, "steps": report, "problems": []}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
