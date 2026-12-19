#!/usr/bin/env python3
"""Build a project's skill bundle and put it on a project machine once.

A bundle holds the selected local skills (each skill directory whole,
with its scripts), in the layout
each agent kind loads (its adapter's bundle_layout: a Claude Code plugin named
foreman-kit at the bundle's root, which codex reads too), the lead's guide,
launch.py with the project's launch settings and the adapters, and
transcript.py. One bundle serves every kind, so a task's agents may run
different kinds; `bundle.json` lists them. A skill of a plugin in the
settings' plugin_dirs goes with its plugin: the bundle carries that plugin's
whole directory under `plugins/<name>/`, and launch.py loads it with its own
--plugin-dir, so its agents, scripts and hooks come along and no machine needs
the plugin installed (codex reads only its skills). Its
name is a hash of its content: a machine that already holds it is not sent it
again, and any change makes a new one.

Usage:
  bundle.py build --project OWNER/REPO [--skills REF,...]
  bundle.py push MACHINE --project OWNER/REPO [--skills REF,...]

MACHINE is a project machine label, or `local`. --skills adds skills for one
task to the project's own. Prints one JSON object.

Exit codes: 1 = a machine could not be reached or written, 2 = bad
arguments, 3 = setup needed (project settings, an unknown skill).
"""
import argparse
import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile

import adapters
import loop as loops
from config import (EXIT_SETUP_NEEDED, LOCAL, REPO, SKILL_DIR, cache_dir, project_path, project_skills,
                    load, local_skills, machine_target, plugin_list, plugin_dirs, project_machines, settings_problems,
                    whole_plugins)

HERE = os.path.dirname(os.path.abspath(__file__))
REMOTE_CACHE = "~/.cache/agent-foreman"
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv"}
SKIP_FILES = {".DS_Store"}
SSH = ["ssh", "-o", "BatchMode=yes"]
TESTER_SKILL = "foreman-tester"
# The scripts an agent runs, and every module they import (config imports loop).
BUNDLED = ("common.py", "config.py", "loop.py", "launch.py", "transcript.py", "score.py", "gate.py", "status.py",
           "heartbeat.py", "hook.py", "clone.py", "fulltest.py", "events.py", "timing.py", "remote.py", "terminal.py",
           "terminal_wait.py", "herdr_terminal.py", "rex_terminal.py", "scenario.py")


def fail(code, message):
    print(f"bundle.py: {message}", file=sys.stderr)
    sys.exit(code)


class Executable(bytes):
    """A file's bytes when the file is executable, so the bundle keeps that bit."""


def _read(path):
    with open(path, "rb") as f:
        data = f.read()
    return Executable(data) if os.stat(path).st_mode & 0o100 else data


def _tree(src):
    """Every file under a skill directory: relative path -> bytes."""
    out = {}
    for root, dirs, names in os.walk(src, followlinks=True):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(names):
            if name in SKIP_FILES or name.endswith(".pyc"):
                continue
            out[os.path.relpath(os.path.join(root, name), src)] = _read(os.path.join(root, name))
    return out


def contents(cfg, skill_dirs, plugins=None):
    """Every file of the bundle: relative path -> bytes. `plugins` (name ->
    directory) are carried whole under plugins/<name>/ and named in
    config.json's `plugins`."""
    plugins = plugins or {}
    settings = {k: cfg[k] for k in ("gateways", "profiles", "launch", "difficulty")}
    if cfg.get("tier_effort"):
        settings["tier_effort"] = cfg["tier_effort"]
    if cfg.get("never_run"):
        settings["never_run"] = cfg["never_run"]
    settings["plugins"] = sorted(plugins)
    files = {
        "bundle.json": json.dumps({"agents": adapters.KINDS}).encode() + b"\n",
        "config.json": json.dumps(settings, indent=2, sort_keys=True).encode() + b"\n",
        "defaults.json": _read(os.path.join(SKILL_DIR, "defaults.json")),
        "loop.md": _read(os.path.join(SKILL_DIR, "skills", "agent-foreman", "loop.md")),
    }
    for name in BUNDLED:
        files[f"scripts/{name}"] = _read(os.path.join(HERE, name))
    for rel, data in _tree(os.path.join(HERE, "adapters")).items():
        files[f"scripts/adapters/{rel}"] = data
    assay_dir = os.path.join(SKILL_DIR, "skills", "foreman-assay", "scripts", "assay")
    if os.path.isdir(assay_dir):
        for rel, data in _tree(assay_dir).items():
            files[f"scripts/assay/{rel}"] = data
    skills = {ref.split(":")[-1]: _tree(src) for ref, src in skill_dirs.items()}
    for adapter in adapters.ADAPTERS.values():
        files.update(adapter.bundle_layout(skills))
    for name, src in sorted(plugins.items()):
        for rel, data in _tree(src).items():
            files[f"plugins/{name}/{rel}"] = data
    return files


def digest(files):
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode() + b"\0" + files[rel] + (b"\1" if isinstance(files[rel], Executable) else b"\0"))
    return h.hexdigest()[:16]


def write_local(bundle_hash, files):
    """Unpack the bundle into this machine's cache once. Returns (path, status)."""
    root = os.path.join(cache_dir(), "bundles")
    path = os.path.join(root, bundle_hash)
    if os.path.isfile(os.path.join(path, "bundle.json")):
        return path, "cached"
    os.makedirs(root, exist_ok=True)
    tmp = tempfile.mkdtemp(dir=root, prefix=f".{bundle_hash}.")
    for rel, data in files.items():
        dest = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(data)
        if isinstance(data, Executable):
            os.chmod(dest, os.stat(dest).st_mode | 0o111)
    try:
        os.rename(tmp, path)
    except OSError:
        shutil.rmtree(tmp)  # another run put the same bundle there first
    return path, "built"


def tarred(files):
    """The bundle as a gzipped tar, which keeps each file's executable bit."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for rel in sorted(files):
            info = tarfile.TarInfo(rel)
            info.size = len(files[rel])
            info.mode = 0o755 if isinstance(files[rel], Executable) else 0o644
            t.addfile(info, io.BytesIO(files[rel]))
    return buf.getvalue()


def ssh(target, command):
    r = subprocess.run(SSH + [target, command], capture_output=True, text=True)
    if r.returncode != 0:
        fail(1, f"ssh {target} failed ({r.returncode}): {r.stderr.strip()[:300]}")
    return r.stdout


def push_remote(target, bundle_hash, files):
    """Put the bundle on a remote machine once. Returns (absolute path, status)."""
    h = shlex.quote(bundle_hash)
    probe = (f"mkdir -p {REMOTE_CACHE}/bundles && cd {REMOTE_CACHE}/bundles && pwd && "
             f"if test -f {h}/bundle.json; then echo cached; else echo missing; fi")
    lines = ssh(target, probe).split()
    if len(lines) != 2:
        fail(1, f"unexpected answer from {target}: {lines!r}")
    remote_root, state = lines
    path = f"{remote_root}/{bundle_hash}"
    if state == "cached":
        return path, "cached"
    with tempfile.NamedTemporaryFile(suffix=".tgz") as tmp:
        tmp.write(tarred(files))
        tmp.flush()
        r = subprocess.run(["scp", "-q", "-o", "BatchMode=yes", tmp.name,
                            f"{target}:{remote_root}/{bundle_hash}.tgz"], capture_output=True, text=True)
        if r.returncode != 0:
            fail(1, f"scp to {target} failed: {r.stderr.strip()[:300]}")
    ssh(target, f"cd {shlex.quote(remote_root)} && rm -rf {h}.tmp && mkdir {h}.tmp && tar -xzf {h}.tgz -C {h}.tmp && "
                f"{{ test -d {h} || mv {h}.tmp {h}; }} && rm -rf {h}.tmp {h}.tgz && "
                f"test -f {h}/bundle.json")
    return path, "uploaded"


def build(repo, extra, project_names=()):
    """The bundle for a project: (hash, files, skills it carries, warnings).

    Every skill the project's loops name is looked up
    the way an agent will find it: a project skill (in `project_names`, the
    checkout's `.claude/skills` and `.claude/commands`) is used where it is
    and not bundled; a skill of a plugin in plugin_dirs brings its whole
    plugin into the bundle; otherwise the person's skill of that name is
    bundled. A loop skill found nowhere is
    a warning; a skill named in `extra` or in bundle.skills must exist.
    Projects with Tester routing also carry the built-in Tester skill.
    """
    if not os.path.exists(project_path(repo)):
        fail(EXIT_SETUP_NEEDED, f"project {repo} has no settings yet; run /agent-foreman:foreman-setup")
    cfg = load(repo)
    problems = settings_problems(cfg, repo=repo, project=True)
    if problems:
        fail(EXIT_SETUP_NEEDED, f"project {repo}: {problems[0]}")
    names = project_skills(cfg, extra)
    plugins = plugin_list(plugin_dirs(cfg)) if names else []
    available = local_skills(plugins) if names else {}
    whole = whole_plugins(cfg, plugins) if names else {}
    required = set(extra) | set(cfg.get("bundle", {}).get("skills", []))
    refs, plugin_refs, carried, warnings = [], [], {}, []
    if "qa" in cfg.get("ops", {}):
        tester_ref = f"agent-foreman:{TESTER_SKILL}"
        available[tester_ref] = os.path.join(SKILL_DIR, "skills", TESTER_SKILL)
        refs.append(tester_ref)
    for name in names:
        source, value = loops.resolve_skill(name, project_names, available, whole)
        if source == "plugin" and value not in plugin_refs:
            plugin_refs.append(value)
            plugin = value.split(":")[0]
            if plugin == adapters.PLUGIN:
                fail(EXIT_SETUP_NEEDED, f"plugin {plugin} has the name of the bundle's own plugin; it cannot go along")
            carried[plugin] = os.path.expanduser(whole[plugin])
        elif source == "bundle" and value not in refs:
            refs.append(value)
        elif source == "missing":
            if name in required:
                fail(EXIT_SETUP_NEEDED, f"skill not available on this machine: {value} (config.py skills lists the "
                                        f"ones that are; a plugin loaded with --plugin-dir goes in plugin_dirs: "
                                        f"/agent-foreman:foreman-setup)")
            warnings.append(value)
    shorts = [r.split(":")[-1] for r in refs]
    if len(set(shorts)) != len(shorts):
        fail(EXIT_SETUP_NEEDED, f"two skills share one name in the bundle: {', '.join(refs)}")
    files = contents(cfg, {r: available[r] for r in refs}, carried)
    call = adapters.get(adapters.DEFAULT).skill_name
    return digest(files), files, [call(r) for r in refs] + plugin_refs, warnings


def main(argv):
    ap = argparse.ArgumentParser(prog="bundle.py", description="agent-foreman skill bundles")
    ap.add_argument("command", choices=["build", "push"])
    ap.add_argument("machine", nargs="?")
    ap.add_argument("--project", required=True, metavar="OWNER/REPO")
    ap.add_argument("--skills", default="", metavar="REF,...")
    args = ap.parse_args(argv)
    if not REPO.match(args.project):
        fail(2, f"--project must look like owner/name, not {args.project!r}")
    if args.command == "push" and not args.machine:
        fail(2, "push needs a machine label, or local")
    extra = [s.strip() for s in args.skills.split(",") if s.strip()]

    machine = LOCAL if args.command == "build" else args.machine
    cfg = load(args.project)
    hosts = cfg.get("machines", {})
    machines = None
    project_names = []
    if machine in hosts:
        machines = project_machines(cfg=cfg, machine=machine) if machine != LOCAL else {}
        try:
            project_names = loops.project_skill_names(machine, hosts[machine], machines)
        except (ValueError, RuntimeError) as e:
            fail(1, f"cannot list the project's skills on {machine}: {e}")
    bundle_hash, files, skills, warnings = build(args.project, extra, project_names)
    out = {"hash": bundle_hash, "agents": adapters.KINDS, "skills": skills, "project_skills": project_names,
           "missing": warnings}
    for w in warnings:
        print(f"bundle.py: missing skill: {w}", file=sys.stderr)
    if args.command == "build" or args.machine == LOCAL:
        path, status = write_local(bundle_hash, files)
        out.update(machine=LOCAL, path=path, status=status, cache=cache_dir())
    else:
        try:
            target = machine_target(project_machines(cfg=cfg, machine=machine) if machines is None else machines, machine)
        except ValueError as e:
            fail(2, str(e))
        path, status = push_remote(target, bundle_hash, files)
        out.update(machine=args.machine, path=path, status=status, cache=os.path.dirname(os.path.dirname(path)),
                   target=target)
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
