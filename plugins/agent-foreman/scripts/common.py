"""Zero-dependency foundation helpers shared across agent-foreman scripts.

Kept free of internal script imports so leaf and core modules can share paths,
JSON I/O, identifiers, and UTC timestamps without circular dependencies.
"""
import copy
import datetime
import json
import os
import re
import sys
import tempfile
import time

APP = "agent-foreman"
LOCAL = "local"
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SSH_TARGET = re.compile(r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?(?:[A-Za-z0-9_][A-Za-z0-9_.-]*|\[[0-9A-Fa-f:]+\])")

# Exit codes shared by the scripts, so the foreman can tell the cases apart.
EXIT_SETUP_NEEDED = 3
EXIT_TOKEN_MISSING = 4
EXIT_AGENT_ERROR = 5  # a prompt-mode run failed: a usage limit, a gateway error, or no result

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(HERE)
# This skill, which is also the plugin's root: the foreman's own, never bundled
# for agents, whether it is installed as a plugin or as a user skill.
SELF = "agent-foreman"
SELF_DIR = SKILL_DIR
ASSAY_SCRIPTS = os.path.join(SKILL_DIR, "skills", "foreman-assay", "scripts")


def ensure_assay_path():
    """Ensure the self-contained `skills/foreman-assay/scripts` package root is on sys.path."""
    if os.path.isdir(ASSAY_SCRIPTS) and ASSAY_SCRIPTS not in sys.path:
        sys.path.insert(0, ASSAY_SCRIPTS)
    return ASSAY_SCRIPTS


def _xdg(var, fallback):
    return os.environ.get(var) or os.path.join(os.path.expanduser("~"), fallback)


def defaults_path():
    return os.path.join(SKILL_DIR, "defaults.json")


def user_path():
    return os.path.join(_xdg("XDG_CONFIG_HOME", ".config"), APP, "config.json")


def providers_path():
    return os.path.join(_xdg("XDG_CONFIG_HOME", ".config"), APP, "providers.json")


def state_dir():
    return os.path.join(_xdg("XDG_STATE_HOME", os.path.join(".local", "state")), APP)


def cache_dir():
    return os.path.join(_xdg("XDG_CACHE_HOME", ".cache"), APP)


def project_dir(repo):
    """The project's state folder. `owner/name` becomes `owner-name`, so two
    names can share one folder (acme-core/api and acme/core-api); the folder
    belongs to the repository its settings name, and the other is refused."""
    path = os.path.join(state_dir(), "projects", repo.replace("/", "-"))
    try:
        with open(os.path.join(path, "project.json"), encoding="utf-8") as f:
            owner = json.load(f).get("repo")
    except (OSError, ValueError, AttributeError):
        owner = None
    if isinstance(owner, str) and owner != repo:
        raise SystemExit(f"agent-foreman: {repo} maps to the state folder {path}, which belongs to {owner}; "
                         "two repositories whose names differ only in where '-' and '/' fall cannot share one Foreman")
    return path


def project_path(repo):
    return os.path.join(project_dir(repo), "project.json")


def work_path(repo):
    """The work record (work.py): every item of work, its order, state and run."""
    return os.path.join(project_dir(repo), "work.json")


def log_path(repo):
    return os.path.join(project_dir(repo), "log.jsonl")


def memory_path(repo):
    """What only this project has (tag format, docs steps, disk floor); the foreman keeps it."""
    return os.path.join(project_dir(repo), "memory.md")


def read_json(path, default=None):
    if not os.path.exists(path):
        return copy.deepcopy(default) if default is not None else {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp.", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def utc_now(seconds=None, *, microsecond=False):
    if microsecond:
        dt = (datetime.datetime.now(datetime.timezone.utc) if seconds is None
              else datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc))
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))
