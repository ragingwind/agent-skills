#!/usr/bin/env python3
"""Settings of agent-foreman: standard values, user settings and project settings.

Three levels, each laid over the one before:

  standard  defaults.json in this skill's directory
  user      $XDG_CONFIG_HOME/agent-foreman/config.json   (~/.config/...)
  project   $XDG_STATE_HOME/agent-foreman/projects/<owner>-<repo>/project.json

The user and project files hold only the values that differ from the level
below; a missing key falls back. Settings hold token variable names only,
never token values.

The models are in one file the person edits, by provider:
$XDG_CONFIG_HOME/agent-foreman/providers.json. When it exists, it replaces
the standard gateways, profiles and tiers whole; `providers --init` copies
providers.json.sample, which holds the standard's models, when it is missing.
A provider's `agent` names the agent kind its models run (default claude). A
provider without `base_url` is that agent's own login: Claude Code's
(gateway kind anthropic) or Codex's (openai). One with it is
anthropic-compatible, for claude only, and needs `auth`, `token_env` (the
variable's name) and each model's `context`:

  {"providers": [
     {"id": "anthropic", "models": [{"id": "opus"}, {"id": "sonnet"}, {"id": "haiku"}]},
     {"id": "openai", "agent": "codex", "models": [{"id": "gpt-5.5", "name": "gpt"}]},
     {"id": "tf", "base_url": "https://...", "auth": "bearer", "token_env": "TF_API_TOKEN",
      "models": [{"id": "example-org/Model-Flash", "name": "flash", "context": 200000}]}],
   "tiers": {"low": ["haiku"], "mid": ["flash", "sonnet"], "high": ["opus", "gpt", "sonnet"]}}

A model's `name` (default: its `id`) is its profile name, the one tiers use.
`roles` maps a subagent's opus, sonnet and haiku to models of the same
provider (default: the model itself); a model's own `agent` overrides its
provider's.

Usage:
  config.py paths [--project OWNER/REPO]
  config.py providers [--init]   (the models file: its path and problems; --init copies the sample when missing)
  config.py show [--project OWNER/REPO]
  config.py report [--project OWNER/REPO] [--language LANGUAGE]   (resolve the report template)
  config.py check [--project OWNER/REPO] [--models]
  config.py save user|project [--project OWNER/REPO] [--dry-run]   (full settings as JSON on stdin)
  config.py check-machine MACHINE PATH --project OWNER/REPO   (is the machine ready for the project's agents)
  config.py plugin-dir-candidates   (this session's --plugin-dir directories, agent-foreman left out, then
      plugins installed on this machine but not enabled here; one directory a line, what each is on stderr)
  config.py skills [--plugin-dir DIR ...]   (skills with these directories added, nothing saved)
  config.py tier --difficulty low|mid|high --role ROLE [--skip PROFILE,...]
      (roles prefer other profiles from their tier or above before any allowed lead-profile fallback)
  config.py machines [--project OWNER/REPO]
  config.py profiles | projects | skills

`check --models` also asks each provider with a base_url for its model list
(`<base_url>/v1/models`, with the provider's auth and the key from its
token_env, never printed) and prints each model as listed, not listed, or
unknown. Only a model missing from a list the provider gave is a problem. A
provider without a list there, a missing key or a network error leaves its
models unknown. It uses the network; plain `check` does not.

`plugin_dirs` in the settings lists plugin directories the person loads with
`--plugin-dir` (often through a `claude` shell wrapper). Skill lookups pass
them to `claude plugin list`, so their skills count as available. A plugin
whose skill the loops use goes to the agents whole: the bundle carries its
directory. `plugin-dir-candidates` also lists plugins installed on this
machine but not enabled here, whose directory can go in plugin_dirs.
"""
import argparse
import copy
import json
import os
import re
import shutil
import string
import subprocess
import sys
import tempfile

import adapters
from common import (APP, ENV_NAME, EXIT_AGENT_ERROR, EXIT_SETUP_NEEDED, EXIT_TOKEN_MISSING, HERE, LOCAL, NAME, REPO,
                    SELF, SELF_DIR, SKILL_DIR, SSH_TARGET, _xdg, cache_dir, defaults_path, log_path, memory_path,
                    project_dir, project_path, providers_path, read_json, state_dir, user_path, work_path, write_json)
import gate as gates
import loop as loops

KINDS = ["anthropic", "anthropic-compatible", "openai"]
OWN_LOGIN = ["anthropic", "openai"]  # gateway kinds with no base_url: the agent's own login
AUTHS = ["bearer", "x-api-key"]
ROLES = ["opus", "sonnet", "haiku"]
PERMISSIONS = ["auto", "default", "bypass"]
PLACEMENTS = ["least-busy", "ask"]
PUBLISH_TARGETS = ["pr", "branch", "local"]
# Events the foreman handles. Only the ones that rename a tab take a label.
EVENTS = ["started", "stage", "done", "blocked", "stalled", "exited",
          "owner-decision", "approved", "merged", "all-approved"]
LABEL_EVENTS = ["blocked", "exited", "owner-decision"]
PLACEHOLDERS = ["task", "issue", "stage", "round", "machine", "profile", "project"]
SECTIONS = ["plugin_dirs", "gateways", "profiles", "tiers", "tier_effort", "difficulty", "launch", "bundle", "skills",
            "loop", "labels", "report", "ops"]
PROJECT_KEYS = ["repo", "workspace", "machines", "tests", "gate", "post_answers", "terminal", "ssh_targets",
                "never_run", "publish"]
MODEL_KEYS = ["gateways", "profiles", "tiers", "tier_effort"]  # from providers.json, never from config.json or project.json
PROVIDER_KEYS = ["id", "name", "agent", "base_url", "auth", "token_env", "models"]
MODEL_ENTRY_KEYS = ["id", "name", "context", "roles", "agent"]
# Model tiers, lowest first. The red team and QA take one tier above the lead.
TIERS = loops.LEVELS
EFFORTS = ["none", "minimal", "low", "medium", "high", "max", "xhigh"]
ROLE_STEP = {"redteam": 1, "qa": 1}  # when the settings' loop.roles do not say


def providers_sample_path(agent=adapters.DEFAULT):
    """The models file to start from: the standard's models, by provider."""
    filename = "providers.codex.json.sample" if agent == "codex" else "providers.json.sample"
    return os.path.join(SKILL_DIR, filename)


def provider_sample(agent):
    path = providers_sample_path(agent)
    with open(path, encoding="utf-8") as sample:
        text = sample.read()
    if agent != "codex":
        return text
    try:
        models = json.loads(os.environ.get("AF_FOREMAN_CODEX_MODELS", "[]"))
    except ValueError:
        return text
    if not isinstance(models, list):
        return text
    names = list(dict.fromkeys(model for model in models
                               if isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9_.-]+", model)))
    if len(names) < 2:
        return text
    lead, alternate = names[:2]
    draft = {"providers": [{"id": "openai", "agent": "codex",
                            "models": [{"id": lead}, {"id": alternate}]}],
             "tiers": {"low": [alternate, lead], "mid": [lead, alternate], "high": [lead, alternate]}}
    return json.dumps(draft, indent=2) + "\n"


def read_settings(path):
    """A settings file the person may edit by hand (config.json, providers.json,
    project.json); {} when missing. A file that is not valid JSON stops the
    script with where the error is, as a setup problem."""
    try:
        return read_json(path)
    except json.JSONDecodeError as e:
        print(f"{path}: not valid JSON at line {e.lineno}, column {e.colno}: {e.msg}. Fix the file and run again.",
              file=sys.stderr)
        raise SystemExit(EXIT_SETUP_NEEDED)


def _id_list(value):
    return isinstance(value, list) and bool(value) and all(isinstance(x, dict) and "id" in x for x in value)


def _merge_ids(base, over):
    """Lists of {"id": ...} items merge item by item: a matching id is laid
    over, {"id", "remove": true} drops one, and a new id goes after its
    "after" id (or first, when "after" is null, or last, without it)."""
    items = [copy.deepcopy(b) for b in base]
    for o in over:
        ids = [x["id"] for x in items]
        if o.get("remove"):
            items = [x for x in items if x["id"] != o["id"]]
        elif o["id"] in ids:
            i = ids.index(o["id"])
            items[i] = merge(items[i], {k: v for k, v in o.items() if k != "after"})
        else:
            new = {k: copy.deepcopy(v) for k, v in o.items() if k != "after"}
            if "after" not in o:
                items.append(new)
            elif o["after"] is None:
                items.insert(0, new)
            else:
                items.insert(ids.index(o["after"]) + 1 if o["after"] in ids else len(items), new)
    return items


def merge(base, over):
    """`over` laid on `base`: dicts merge key by key, lists of {"id": ...}
    items merge by id, anything else replaces."""
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        elif isinstance(value, list) and _id_list(out.get(key)) and all(isinstance(x, dict) and "id" in x for x in value):
            out[key] = _merge_ids(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _diff_ids(base, full):
    """The id-list form of the change from `base` to `full`; None when they
    are the same. A changed order of existing items is not kept."""
    out = []
    full_ids = [x["id"] for x in full]
    by_id = {x["id"]: x for x in base}
    for b in base:
        if b["id"] not in full_ids:
            out.append({"id": b["id"], "remove": True})
    for i, item in enumerate(full):
        if item["id"] in by_id:
            sub = diff(by_id[item["id"]], item)
            if sub:
                out.append({"id": item["id"], **sub})
        else:
            out.append({**copy.deepcopy(item), "after": full_ids[i - 1] if i else None})
    return out or None


def diff(base, full):
    """The part of `full` that differs from `base`, so that merge(base, diff) == full
    for every key `full` has."""
    out = {}
    for key, value in full.items():
        if key not in base:
            out[key] = copy.deepcopy(value)
        elif isinstance(value, dict) and isinstance(base[key], dict):
            sub = diff(base[key], value)
            if sub:
                out[key] = sub
        elif _id_list(value) and _id_list(base[key]):
            sub = _diff_ids(base[key], value)
            if sub:
                out[key] = sub
        elif value != base[key]:
            out[key] = copy.deepcopy(value)
    return out


def standard():
    return read_json(defaults_path())


def _entries(value):
    """The dict items of a list, so a broken entry is skipped here and named
    by providers_problems()."""
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def url_ok(url):
    """An http(s) URL with a host name, not a placeholder such as https://..."""
    from urllib.parse import urlparse
    try:
        parsed = urlparse(str(url))
        host = parsed.hostname or ""
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(re.search(r"[A-Za-z0-9]", host)) and ".." not in host


def from_providers(data):
    """providers.json as the gateways, profiles and tiers the scripts use."""
    gateways, profiles = {}, {}
    for p in _entries(data.get("providers")):
        if not isinstance(p.get("id"), str):
            continue
        models = [m for m in _entries(p.get("models")) if isinstance(m.get("id"), str)]
        names = {m["id"]: m.get("name") or m["id"] for m in models}
        agent = p.get("agent", adapters.DEFAULT)
        if not p.get("base_url"):
            own = adapters.ADAPTERS[agent].GATEWAY_KINDS[0] if agent in adapters.ADAPTERS else "anthropic"
            gateways[p["id"]] = {"kind": own}
        else:
            gateways[p["id"]] = {"kind": "anthropic-compatible", "base_url": p["base_url"], "auth": p.get("auth"),
                                 "token_env": p.get("token_env"),
                                 "models": {names[m["id"]]: {"id": m["id"], "context": m.get("context")}
                                            for m in models}}
        for m in models:
            name = names[m["id"]]
            profile = {"gateway": p["id"], "model": m["id"] if not p.get("base_url") else name}
            if p.get("base_url"):
                roles = m.get("roles") if isinstance(m.get("roles"), dict) else {}
                profile["roles"] = {r: roles.get(r, name) for r in ROLES}
            if "agent" in m or "agent" in p:
                profile["agent"] = m.get("agent", agent)
            profiles[name] = profile
    tiers = data.get("tiers") if isinstance(data.get("tiers"), dict) else {}
    effort = data.get("tier_effort") if isinstance(data.get("tier_effort"), dict) else {}
    return {"gateways": gateways, "profiles": profiles, "tiers": copy.deepcopy(tiers),
            "tier_effort": copy.deepcopy(effort)}


def _tier_effort_problems(effort, prefix):
    """Problems in a tier_effort mapping (optional; when set, maps low/mid/high to an effort level)."""
    if effort is None:
        return []
    if not isinstance(effort, dict):
        return [f"{prefix}: tier_effort must map {', '.join(TIERS)} to effort levels"]
    problems = []
    for tier, level in effort.items():
        if tier not in TIERS:
            problems.append(f"{prefix}: tier_effort: unknown tier {tier!r}; use {', '.join(TIERS)}")
        elif not isinstance(level, str) or level not in EFFORTS:
            problems.append(f"{prefix}: tier_effort: {tier} must be one of {', '.join(EFFORTS)}, not {level!r}")
    return problems


def providers_problems(data):
    """Problems in providers.json, in its own terms."""
    if not isinstance(data, dict):
        return ["providers.json must be an object with providers and tiers"]
    problems = [f"providers.json: unknown key {k!r}; it holds providers, tiers and optional tier_effort" for k in data
                if k not in ("providers", "tiers", "tier_effort")]
    providers = data.get("providers")
    if not isinstance(providers, list) or not providers:
        problems.append("providers.json: providers must list at least one provider")
        providers = []
    ids, names = set(), set()
    for i, p in enumerate(providers, 1):
        if not isinstance(p, dict) or not isinstance(p.get("id"), str) or not NAME.match(p["id"]):
            problems.append(f"provider {i}: needs an id of letters, digits, '.', '_' and '-'")
            continue
        where = f"provider {p['id']}"
        if p["id"] in ids:
            problems.append(f"{where}: another provider has the same id")
        ids.add(p["id"])
        problems += [f"{where}: unknown key {k!r}" for k in p if k not in PROVIDER_KEYS]
        compatible = bool(p.get("base_url"))
        agent = p.get("agent", adapters.DEFAULT)
        if agent not in adapters.KINDS:
            problems.append(f"{where}: agent must be one of {', '.join(adapters.KINDS)}, not {agent!r}")
        elif compatible and "anthropic-compatible" not in adapters.get(agent).GATEWAY_KINDS:
            problems.append(f"{where}: {agent} runs only on its own login; remove base_url, auth and token_env")
        if compatible:
            if not url_ok(p["base_url"]):
                problems.append(f"{where}: base_url must be the provider's http:// or https:// address, "
                                f"not {p['base_url']!r}")
            if p.get("auth") not in AUTHS:
                problems.append(f"{where}: auth must be one of {', '.join(AUTHS)}")
            if not ENV_NAME.match(str(p.get("token_env", ""))):
                problems.append(f"{where}: token_env must name the environment variable that holds the key "
                                f"(the name only, never the key)")
        else:
            problems += [f"{where}: {k} applies only to a provider with base_url" for k in ("auth", "token_env")
                         if k in p]
        models = p.get("models")
        if not isinstance(models, list) or not models:
            problems.append(f"{where}: models must list at least one model")
            continue
        own = {m.get("name") or m.get("id") for m in models if isinstance(m, dict)}
        for j, m in enumerate(models, 1):
            if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"].strip():
                problems.append(f"{where}: model {j} needs an id, the model the provider knows")
                continue
            name = m.get("name") or m["id"]
            mwhere = f"{where}: model {m['id']}"
            problems += [f"{mwhere}: unknown key {k!r}" for k in m if k not in MODEL_ENTRY_KEYS]
            if not NAME.match(str(name)):
                problems.append(f"{mwhere}: needs a name of letters, digits, '.', '_' and '-'; tiers use it")
            elif name in names:
                problems.append(f"{mwhere}: the name {name} is taken by another model")
            names.add(name)
            if compatible:
                if not isinstance(m.get("context"), int) or isinstance(m["context"], bool) or m["context"] <= 0:
                    problems.append(f"{mwhere}: context must be the model's context size in tokens")
            elif "context" in m or "roles" in m:
                problems.append(f"{mwhere}: context and roles apply only to a provider with base_url")
            roles = m.get("roles", {})
            if not isinstance(roles, dict):
                problems.append(f"{mwhere}: roles must map opus, sonnet and haiku to models of {p['id']}")
                continue
            for role, target in roles.items():
                if role not in ROLES:
                    problems.append(f"{mwhere}: roles: {role!r} is not one of {', '.join(ROLES)}")
                elif target not in own:
                    problems.append(f"{mwhere}: roles: {role} names {target!r}, which is not a model of {p['id']}")
    tiers = data.get("tiers")
    if not isinstance(tiers, dict):
        problems.append(f"providers.json: tiers must map {', '.join(TIERS)} to lists of model names")
        tiers = {}
    for tier in TIERS:
        if tier not in tiers:
            problems.append(f"providers.json: tiers: {tier} is missing")
    for tier, listed in tiers.items():
        if tier not in TIERS:
            problems.append(f"providers.json: tiers: unknown tier {tier!r}; use {', '.join(TIERS)}")
        elif not isinstance(listed, list) or not listed:
            problems.append(f"providers.json: tiers: {tier} must list at least one model")
        else:
            problems += [f"providers.json: tiers: {tier} names {n!r}, which no provider has" for n in listed
                         if n not in names]
    if "tier_effort" in data:
        problems += _tier_effort_problems(data["tier_effort"], "providers.json")
    return problems


def _model_ids(url, headers, opener):
    """Every model id the provider lists at url, following Anthropic's pages (has_more, last_id)."""
    import urllib.parse
    import urllib.request
    ids, after = [], None
    for _ in range(20):
        query = {"limit": 1000, **({"after_id": after} if after else {})}
        request = urllib.request.Request(f"{url}?{urllib.parse.urlencode(query)}", headers=headers)
        with opener(request, timeout=15) as response:
            page = json.loads(response.read().decode("utf-8"))
        data = page.get("data") if isinstance(page, dict) else None
        if not isinstance(data, list):
            raise ValueError("the answer has no data list")
        ids += [m["id"] for m in data if isinstance(m, dict) and isinstance(m.get("id"), str)]
        if not (page.get("has_more") and page.get("last_id")):
            return ids
        after = page["last_id"]
    return ids


def model_lists(cfg, env=None, opener=None):
    """For each anthropic-compatible gateway's model: (gateway, profile name, model id, state, why). state is
    listed, not listed or unknown. The key is read from the gateway's token_env and only sent to its base_url."""
    import urllib.error
    import urllib.request
    env = os.environ if env is None else env
    opener = opener or urllib.request.urlopen
    out = []
    for gw_name, gw in sorted(cfg.get("gateways", {}).items()):
        if gw.get("kind") != "anthropic-compatible":
            continue
        models = sorted((name, m.get("id", name)) for name, m in (gw.get("models") or {}).items())
        url = gw["base_url"].rstrip("/") + "/v1/models"
        token = env.get(gw.get("token_env") or "")
        ids, why = None, ""
        if not token:
            why = f"token variable {gw.get('token_env')} is not set"
        else:
            headers = {"anthropic-version": "2023-06-01", "Accept": "application/json"}
            if gw.get("auth") == "x-api-key":
                headers["x-api-key"] = token
            else:
                headers["Authorization"] = f"Bearer {token}"
            try:
                ids = set(_model_ids(url, headers, opener))
            except urllib.error.HTTPError as e:
                why = f"{url} answered HTTP {e.code}"
            except (urllib.error.URLError, OSError, ValueError) as e:
                why = f"no model list from {url}: {getattr(e, 'reason', e)}"
        for name, model_id in models:
            if ids is None:
                out.append((gw_name, name, model_id, "unknown", why))
            else:
                out.append((gw_name, name, model_id, "listed" if model_id in ids else "not listed",
                            "" if model_id in ids else f"{url} lists {len(ids)} models, not this one"))
    return out


def with_providers(cfg):
    """`cfg` with the models of providers.json, when the file exists."""
    if not os.path.exists(providers_path()):
        return cfg
    return {**cfg, **from_providers(read_settings(providers_path()))}


def models_file_problems(repo=None):
    """Problems in providers.json, and model settings left in config.json or
    the project's file, where they would never be read."""
    problems = []
    if os.path.exists(providers_path()):
        problems += providers_problems(read_settings(providers_path()))
    for path in [user_path()] + ([project_path(repo)] if repo else []):
        held = [k for k in MODEL_KEYS if k in read_settings(path)]
        if held:
            problems.append(f"{path}: {', '.join(held)} belong in {providers_path()}; remove them here")
    return problems


def settings_problems(cfg, repo=None, saved=None, skills=None, project=False):
    """validate(), with the models file's own problems first. While that file
    has problems, the rest is checked against the standard models, so each
    model problem is named once, in the file's terms."""
    file_problems = models_file_problems(repo)
    if file_problems:
        std = standard()
        cfg = {**cfg, **{k: std[k] for k in MODEL_KEYS}}
    return file_problems + validate(cfg, saved=saved, skills=skills, project=project)


def _without_models(settings):
    """A user or project file without model settings, which only providers.json holds."""
    return {k: v for k, v in settings.items() if k not in MODEL_KEYS}


def _workflow_settings(*layers, warnings=None, explicit=None):
    """Resolve legacy kit slots after merging both settings scopes."""
    cfg = standard()
    for group, steps in loops.LEGACY_STEP_SKILLS.items():
        for step in cfg["loop"][group]:
            step["skills"] = [(name,) for name in steps.get(step["id"], [])]
    for layer in layers:
        layer = copy.deepcopy(layer)
        workflow = layer.get("loop", {})
        if isinstance(workflow, dict):
            legacy = workflow.get("version") != loops.SETTINGS_VERSION
            for group in loops.LOOPS:
                if not isinstance(workflow.get(group), list):
                    continue
                for step in workflow[group]:
                    if not isinstance(step, dict):
                        continue
                    direct = step.pop("skills_version", None) == loops.SETTINGS_VERSION
                    if legacy and not direct and isinstance(step.get("skills"), list):
                        step["skills"] = [(name,) if name in loops.LEGACY_SKILLS else name for name in step["skills"]]
        cfg = merge(cfg, layer)
    overrides = cfg.get("skills", {})
    if not isinstance(overrides, dict):
        overrides = {}
    elif all(k in loops.LEGACY_SKILLS and isinstance(v, str) and v.strip() for k, v in overrides.items()):
        cfg.pop("skills", None)
    local_overrides = layers[-1].get("skills", {})
    if not isinstance(local_overrides, dict):
        local_overrides = {}
    mapped = set()
    if isinstance(cfg["loop"], dict):
        for group in loops.LOOPS:
            if not isinstance(cfg["loop"].get(group), list):
                continue
            for step in cfg["loop"][group]:
                if isinstance(step, dict) and isinstance(step.get("skills"), list):
                    skills = []
                    for ref in step["skills"]:
                        if isinstance(ref, tuple):
                            slot = ref[0]
                            if slot not in overrides:
                                continue
                            mapped.add(slot)
                            if explicit is not None and slot in local_overrides and isinstance(step.get("id"), str):
                                explicit.add((group, step["id"]))
                            ref = overrides[slot]
                        if ref not in skills:
                            skills.append(ref)
                    step["skills"] = skills
    if warnings is not None:
        warnings.extend(f"legacy skill {slot!r} has no step binding; review it during setup"
                        for slot in local_overrides if slot in overrides and slot not in mapped)
    return cfg


def load(repo=None, *, warnings=None, project_file=None):
    """Settings in effect: standard, then user, then the project's when `repo`
    is given (or `project_file` in its place, such as a candidate for a
    retro's replay); the models from providers.json."""
    layers = [_without_models(read_settings(user_path()))]
    if repo or project_file:
        layers.append(_without_models(read_settings(project_file or project_path(repo))))
    cfg = with_providers(_workflow_settings(*layers, warnings=warnings))
    if repo:
        cfg.setdefault("repo", repo)
        cfg.setdefault("workspace", repo.split("/", 1)[1])
    return cfg


def report_problems(report):
    if not isinstance(report, dict):
        return ["report: must be an object"]
    problems = [f"report: {key} must be text" for key in ("language", "address")
                if not isinstance(report.get(key, ""), str)]
    template = report.get("template")
    if template is not None and (not isinstance(template, str) or not template.strip()):
        problems.append("report: template must be non-empty text or null")
    templates = report.get("templates")
    if template is None and (not isinstance(templates, dict) or "en" not in templates):
        problems.append("report: templates must include an English fallback (en)")
    elif templates is not None and (not isinstance(templates, dict) or any(
            not isinstance(path, str) or not re.fullmatch(r"i18n/[A-Za-z0-9_-]+\.json", path)
            for path in templates.values())):
        problems.append("report: template paths must name JSON files in i18n/")
    return problems


def report_settings(report, language=None):
    """Select the template at report time so a settings preview can be saved as-is."""
    problems = report_problems(report)
    if problems:
        raise ValueError(problems[0])
    selected = report.get("language", "").strip()
    if selected.casefold() in ("", "auto", "the person's language"):
        selected = (language or "").strip() or "en"
    template = report.get("template")
    if template is None:
        templates = report["templates"]
        code = selected.casefold().replace("_", "-").split("-", 1)[0]
        locale = {"english": "en", "korean": "ko", "한국어": "ko", "한글": "ko"}.get(code, code)
        ref = templates.get(locale, templates["en"])
        try:
            data = read_json(os.path.join(SKILL_DIR, ref))
        except (OSError, ValueError) as error:
            raise ValueError(f"{ref}: {error}") from error
        lines = data.get("template") if isinstance(data, dict) else None
        if (not isinstance(lines, list) or not all(isinstance(line, str) for line in lines)
                or not any(line.strip() for line in lines)):
            raise ValueError(f"{ref}: template must contain text lines")
        template = "\n".join(lines)
    return {"language": selected, "address": report.get("address", ""), "template": template}


def _placeholders(fmt):
    return [field for _, field, _, _ in string.Formatter().parse(fmt) if field is not None]


def validate_launch(cfg):
    """Problems in the settings launch.py needs: gateways, profiles, launch."""
    problems = []
    gateways = cfg.get("gateways", {})
    profiles = cfg.get("profiles", {})
    for name, g in gateways.items():
        if g.get("kind") not in KINDS:
            problems.append(f"gateway {name}: unknown kind {g.get('kind')!r}")
            continue
        if g["kind"] in OWN_LOGIN:
            continue
        if not url_ok(g.get("base_url", "")):
            problems.append(f"gateway {name}: base_url must be an http:// or https:// address")
        if not ENV_NAME.match(str(g.get("token_env", ""))):
            problems.append(f"gateway {name}: token_env must be an environment variable name")
        if g.get("auth") not in AUTHS:
            problems.append(f"gateway {name}: auth must be one of {', '.join(AUTHS)}")
        for alias, m in g.get("models", {}).items():
            if not m.get("id"):
                problems.append(f"gateway {name}: model {alias} has no id")
            if not isinstance(m.get("context"), int) or m["context"] <= 0:
                problems.append(f"gateway {name}: model {alias} needs a positive context size")
    for name, p in profiles.items():
        if adapters.kind_of(p) not in adapters.KINDS:
            problems.append(f"profile {name}: agent {adapters.kind_of(p)!r} is not supported; "
                            f"supported: {', '.join(adapters.KINDS)}")
        g = gateways.get(p.get("gateway"))
        if g is None:
            problems.append(f"profile {name}: gateway {p.get('gateway')!r} does not exist")
            continue
        kind = adapters.kind_of(p)
        if kind in adapters.KINDS and g.get("kind") not in adapters.get(kind).GATEWAY_KINDS:
            problems.append(f"profile {name}: {kind} cannot run on gateway {p['gateway']} (kind {g.get('kind')}); "
                            f"it runs on {', '.join(adapters.get(kind).GATEWAY_KINDS)}")
            continue
        if g.get("kind") in OWN_LOGIN:
            if not p.get("model"):
                problems.append(f"profile {name}: model is empty")
            continue
        models = g.get("models", {})
        if p.get("model") not in models:
            problems.append(f"profile {name}: model {p.get('model')!r} is not on gateway {p['gateway']}")
        for role in ROLES:
            if p.get("roles", {}).get(role) not in models:
                problems.append(f"profile {name}: role {role} has no model of gateway {p['gateway']}")

    tiers = cfg.get("tiers", {})
    if not isinstance(tiers, dict):
        problems.append("tiers must map low, mid and high to lists of profiles")
        tiers = {}
    for tier, names in tiers.items():
        if tier not in TIERS:
            problems.append(f"tiers: unknown tier {tier!r}; use {', '.join(TIERS)}")
            continue
        if not isinstance(names, list) or not names:
            problems.append(f"tiers: {tier} must list at least one profile")
            continue
        for name in names:
            if name not in profiles:
                problems.append(f"tiers: {tier} names profile {name!r}, which does not exist")

    if "tier_effort" in cfg:
        problems += _tier_effort_problems(cfg["tier_effort"], "settings")

    launch = cfg.get("launch", {})
    problems += [f"launch: unknown key {k!r}" + ("; name the profile when an agent starts" if k == "profile" else "")
                 for k in launch if k != "permission"]
    if launch.get("permission") not in PERMISSIONS:
        problems.append(f"launch: permission must be one of {', '.join(PERMISSIONS)}")
    return problems


def validate(cfg, saved=None, skills=None, project=False):
    """Problems in merged settings, as lines. `machines` (label -> info) and
    `skills` (ref -> path) are checked against when given."""
    problems = []
    allowed = SECTIONS + (PROJECT_KEYS if project else [])
    for key in cfg:
        if key not in allowed:
            problems.append(f"unknown setting {key!r}")
    problems += validate_launch(cfg)
    profiles = cfg.get("profiles", {})

    dirs = cfg.get("plugin_dirs", [])
    if not isinstance(dirs, list) or not all(isinstance(d, str) for d in dirs):
        problems.append("plugin_dirs must be a list of directory paths")
    else:
        for d in dirs:
            if not os.path.isfile(os.path.join(os.path.expanduser(d), ".claude-plugin", "plugin.json")):
                problems.append(f"plugin_dirs: {d} has no .claude-plugin/plugin.json")
            elif is_self(d):
                problems.append(f"plugin_dirs: {d} is agent-foreman itself; its skills are the foreman's, "
                                f"not the agents'")

    problems += loops.validate_loop(cfg.get("loop", {}))

    overrides = cfg.get("skills", {})
    if not isinstance(overrides, dict):
        problems.append("skills must map a default skill's name to the skill that replaces it")
    else:
        for name, ref in overrides.items():
            if name not in loops.LEGACY_SKILLS:
                problems.append(f"skills: {name!r} is not a default skill ({', '.join(loops.LEGACY_SKILLS)})")
            elif not (isinstance(ref, str) and ref.strip()):
                problems.append(f"skills: {name} must name the skill that replaces it")
    if isinstance(cfg.get("loop"), dict) and isinstance(cfg.get("tiers"), dict) and not loops.validate_loop(cfg["loop"]):
        problems += candidate_problems(cfg)

    diff = cfg.get("difficulty", {})
    for key in ("lines", "files", "top_dirs", "fix_days"):
        if not isinstance(diff.get(key), int) or isinstance(diff.get(key), bool) or diff[key] <= 0:
            problems.append(f"difficulty: {key} must be a positive whole number")
    for key in ("fix_words", "critical", "public", "docs_tests", "docs"):
        value = diff.get(key)
        if not isinstance(value, list) or not all(isinstance(x, str) and x for x in value):
            problems.append(f"difficulty: {key} must be a list of patterns or words")
    approval = diff.get("approval_labels", [])
    if not isinstance(approval, list) or not all(isinstance(label, str) and label.strip() for label in approval):
        problems.append("difficulty: approval_labels must be a list of label names")
    from score import IMPORTANCE
    importance = diff.get("importance_labels", {})
    if not isinstance(importance, dict) or any(
        level not in IMPORTANCE or not isinstance(labels, list)
        or not all(isinstance(label, str) and label.strip() for label in labels)
        for level, labels in importance.items()
    ):
        problems.append(f"difficulty: importance_labels must map {', '.join(IMPORTANCE)} to lists of label names")
    stage_names = loops.stage_ids(cfg.get("loop", {})) if isinstance(cfg.get("loop"), dict) else []

    refs = list(cfg.get("bundle", {}).get("skills", []))
    if not isinstance(cfg.get("bundle", {}).get("skills", []), list):
        problems.append("bundle: skills must be a list")
        refs = []
    seen = {}
    for ref in refs:
        short = str(ref).split(":")[-1]
        if seen.get(short, ref) != ref:
            problems.append(f"skills {seen[short]} and {ref} would share the name {short} in the bundle")
        seen[short] = ref
        if skills is not None and ref not in skills:
            problems.append(f"skill {ref!r} is not available on this machine")

    labels = cfg.get("labels", {})
    formats = {"default": labels.get("default", "")}
    for event, fmt in labels.get("events", {}).items():
        if event not in stage_names and event not in LABEL_EVENTS:  # a tab follows the stages, not the steps
            problems.append(f"labels: {event!r} is neither a stage nor one of {', '.join(LABEL_EVENTS)}")
        formats[event] = fmt
    for event, fmt in formats.items():
        if not str(fmt).strip():
            problems.append(f"labels: {event} is empty")
            continue
        try:
            fields = _placeholders(str(fmt))
        except ValueError as e:
            problems.append(f"labels: {event}: {e}")
            continue
        for field in fields:
            if field not in PLACEHOLDERS:
                problems.append(f"labels: {event} uses {{{field}}}; use only "
                                + ", ".join("{" + p + "}" for p in PLACEHOLDERS))

    problems += report_problems(cfg.get("report", {}))

    ops = cfg.get("ops", {})
    for key in ("check_minutes", "report_minutes", "stall_minutes", "start_minutes",
                "step_alert_minutes", "task_budget_minutes", "turn_idle_minutes"):
        if not isinstance(ops.get(key), int) or isinstance(ops[key], bool) or ops[key] <= 0:
            problems.append(f"ops: {key} must be a positive whole number")
    if (isinstance(ops.get("report_minutes"), int) and isinstance(ops.get("stall_minutes"), int)
            and ops["stall_minutes"] <= ops["report_minutes"]):
        problems.append("ops: stall_minutes must be more than report_minutes, or every report interval is a stall")
    backoff = ops.get("backoff", {})
    if not isinstance(backoff.get("first_hours"), (int, float)) or backoff["first_hours"] <= 0:
        problems.append("ops: backoff.first_hours must be a positive number")
    if not isinstance(backoff.get("factor"), (int, float)) or backoff["factor"] < 1:
        problems.append("ops: backoff.factor must be 1 or more")
    batch = ops.get("batch")
    if batch is not None and (not isinstance(batch, int) or isinstance(batch, bool) or batch <= 0):
        problems.append("ops: batch must be a positive whole number or null")
    if ops.get("placement") not in PLACEMENTS:
        problems.append(f"ops: placement must be one of {', '.join(PLACEMENTS)}")
    if not isinstance(ops.get("disk_check"), bool):
        problems.append("ops: disk_check must be true or false")
    floor = ops.get("disk_min_free_gb")
    if not isinstance(floor, (int, float)) or isinstance(floor, bool) or floor < 0:
        problems.append("ops: disk_min_free_gb must be a number of gigabytes, 0 or more")
    if not isinstance(ops.get("after_merge", []), list):
        problems.append("ops: after_merge must be a list of steps")
    if "context_warn_tokens" in ops:
        cwt = ops["context_warn_tokens"]
        if not isinstance(cwt, int) or isinstance(cwt, bool) or cwt < 0:
            problems.append("ops: context_warn_tokens must be a whole number of tokens (0 to disable)")

    if project:
        qa_policy = ops.get("qa")
        if "qa" in ops:
            if not isinstance(qa_policy, dict) or qa_policy.keys() - {"default", "staging_environment"}:
                problems.append("project: ops.qa may only name default and staging_environment")
            else:
                timing = qa_policy.get("default", "before-merge")
                environment = qa_policy.get("staging_environment", "")
                if timing not in loops.QA_TIMINGS:
                    problems.append("project: ops.qa.default must be before-merge or after-merge")
                if not isinstance(environment, str):
                    problems.append("project: ops.qa.staging_environment must be text")
                elif timing == "after-merge" and not environment.strip():
                    problems.append("project: after-merge QA needs ops.qa.staging_environment")
        tests = cfg.get("tests", {})
        if not isinstance(tests, dict) or tests.keys() - {"full", "full_mode"}:
            problems.append("project: tests may only name full and full_mode")
        else:
            if "full" in tests and not (isinstance(tests["full"], str) and tests["full"].strip()):
                problems.append("project: tests.full must be a command")
            mode = tests.get("full_mode", "inline")
            if mode not in ("inline", "qa-replay"):
                problems.append("project: tests.full_mode must be inline or qa-replay")
            elif mode == "qa-replay" or isinstance(qa_policy, dict):
                if mode == "qa-replay" and "full" not in tests:
                    problems.append("project: qa-replay needs tests.full")
                workflow = cfg.get("loop", {})
                if not loops.validate_loop(workflow):
                    qa = workflow.get("roles", {}).get("qa", {})
                    prompt = workflow.get("prompts", {}).get(qa.get("prompt"), "")
                    checks = [[step for step in loops.plan(workflow, difficulty, trivial, "check", complex_task=complex_task)
                               if step["actor"] == "qa"] for difficulty in TIERS for trivial in (False, True)
                              for complex_task in (False, True)]
                    if qa.get("mode") != "prompt" or any(len(steps) != 1 for steps in checks):
                        label = "qa-replay" if mode == "qa-replay" else "ops.qa"
                        problems.append(f"project: {label} needs one prompt QA step for every task variant")
                    elif mode == "qa-replay" and any(
                            "<full test command>" not in prompt + steps[0]["does"] for steps in checks):
                        problems.append("project: qa-replay needs <full test command> in the QA prompt or step instructions")
        problems += [f"project: {p}" for p in gates.project_check_problems(cfg.get("gate", []))]
        if not isinstance(cfg.get("post_answers", False), bool):
            problems.append("project: post_answers must be true or false")
        if "never_run" in cfg:
            patterns = cfg["never_run"]
            if not isinstance(patterns, list) or not all(isinstance(p, str) and p.strip() for p in patterns):
                problems.append("project: never_run must be a list of non-empty command patterns")
            else:
                for p in patterns:
                    try:
                        re.compile(p)
                    except re.error as err:
                        problems.append(f"project: never_run: invalid pattern {p!r}: {err}")
        if not REPO.match(str(cfg.get("repo", ""))):
            problems.append("project: repo must look like owner/name")
        if not str(cfg.get("workspace", "")).strip():
            problems.append("project: workspace label is empty")
        hosts = cfg.get("machines")
        if not isinstance(hosts, dict) or not hosts:
            problems.append("project: machines must name at least one machine and the project path there")
            hosts = {}
        if "publish" in cfg:
            pub = cfg["publish"]
            if pub not in PUBLISH_TARGETS:
                problems.append(f"project: publish must be one of {', '.join(PUBLISH_TARGETS)}, not {pub!r}")
            elif pub == "local" and isinstance(hosts, dict) and set(hosts) != {LOCAL}:
                problems.append("project: publish 'local' (no remote) works on machine 'local' only")
        problems += terminal_problems(cfg, hosts)
        targets = cfg.get("ssh_targets", {})
        if not isinstance(targets, dict):
            problems.append("project: ssh_targets must map machine labels to SSH host names or aliases")
            targets = {}
        for label, target in targets.items():
            if label == LOCAL or label not in hosts:
                problems.append(f"project: ssh_targets: {label} must name a remote in machines")
            elif not valid_ssh_target(target):
                problems.append(f"project: ssh_targets: {label} must be an SSH host name or alias")
        for label, path in hosts.items():
            if not str(path).startswith(("/", "~")):
                problems.append(f"project: machine {label}: project path must start with / or ~")
            if label == LOCAL:
                continue
            backend = terminal_settings(cfg, label, environ={}).get("backend")
            if backend == "rex":
                if label not in targets:
                    problems.append(f"project: machine {label} needs an entry in ssh_targets")
                continue
            if backend != "herdr" or saved is None:
                continue
            if label not in saved:
                problems.append(f"project: machine {label} is not a saved herdr machine (herdr machine list)")
            elif not saved[label]["enabled"]:
                problems.append(f"project: machine {label} is disabled in herdr")
    return problems


def herdr_machines():
    """Saved herdr machines: label -> {"target": ssh target, "enabled": bool}."""
    if shutil.which("herdr") is None:
        print("herdr is not on PATH: install it (https://herdr.dev) and run again.", file=sys.stderr)
        raise SystemExit(EXIT_SETUP_NEEDED)
    out = subprocess.run(["herdr", "machine", "list"], capture_output=True, text=True, check=True)
    machines = {}
    for line in out.stdout.splitlines():
        cols = line.split("\t")
        if len(cols) >= 5:
            machines[cols[1]] = {"target": cols[2], "enabled": cols[4].strip() == "enabled"}
    return machines


def foreman_terminal_backend(environ=None):
    """The terminal backend the Foreman itself runs in (`REX_SERVER` -> rex, `HERDR_ENV` -> herdr)."""
    env = os.environ if environ is None else environ
    if isinstance(env.get("REX_SERVER"), str) and env["REX_SERVER"].strip():
        return "rex"
    if isinstance(env.get("HERDR_ENV"), str) and env["HERDR_ENV"].strip():
        return "herdr"
    return "herdr"


def terminal_settings(cfg, machine=LOCAL, *, environ=None):
    """The backend and server selected for a new task on one machine.
    With no explicit override in `terminal`, follows the Foreman's environment."""
    item = cfg.get("terminal", {})
    if not isinstance(item, dict):
        return {}
    overrides = item.get("backends", {})
    if not isinstance(overrides, dict):
        return {}
    env = os.environ if environ is None else environ
    if machine in overrides:
        backend, explicit = overrides[machine], True
    elif "backend" in item:
        backend, explicit = item["backend"], True
    elif item:
        backend, explicit = "herdr", True
    else:
        backend, explicit = foreman_terminal_backend(env), False
    if backend != "rex":
        return {"backend": backend}
    hosts = cfg.get("machines")
    default = item.get("server") if machine == LOCAL or isinstance(hosts, dict) and len(hosts) == 1 else None
    servers = item.get("servers", {})
    server = servers.get(machine, default) if isinstance(servers, dict) else None
    if not server and machine == LOCAL and not explicit:
        env_server = env.get("REX_SERVER")
        if isinstance(env_server, str) and env_server.strip():
            server = env_server.strip()
    return {"backend": backend, "server": server}


def valid_rex_server(server):
    return isinstance(server, str) and bool(server.strip()) and "\0" not in server and not server.startswith("-")


def terminal_problems(cfg, hosts):
    terminal = cfg.get("terminal", {})
    if not isinstance(terminal, dict) or terminal.keys() - {"backend", "backends", "server", "servers"}:
        return ["project: terminal may only name backend, backends, server and servers"]
    backend = terminal.get("backend", "herdr")
    if backend not in ("herdr", "rex"):
        return ["project: terminal.backend must be herdr or rex"]
    overrides = terminal.get("backends", {})
    if not isinstance(overrides, dict):
        return ["project: terminal.backends must map machine labels to herdr or rex"]
    problems = []
    for machine, selected in overrides.items():
        if machine not in hosts:
            problems.append(f"project: terminal.backends: {machine} must name a machine in machines")
        if selected not in ("herdr", "rex"):
            problems.append(f"project: terminal.backends.{machine} must be herdr or rex")
    rex_hosts = {machine for machine in hosts if terminal_settings(cfg, machine, environ={}).get("backend") == "rex"}
    if not rex_hosts and terminal.keys() & {"server", "servers"}:
        return [*problems, "project: terminal.server and terminal.servers are only used by Rex"]
    if "server" in terminal and not valid_rex_server(terminal["server"]):
        problems.append("project: terminal.server must be a Rex server selector")
    servers = terminal.get("servers", {})
    if not isinstance(servers, dict):
        return [*problems, "project: terminal.servers must map machine labels to Rex server selectors"]
    for machine, server in servers.items():
        if machine not in hosts:
            problems.append(f"project: terminal.servers: {machine} must name a machine in machines")
        elif machine not in rex_hosts:
            problems.append(f"project: terminal.servers.{machine} requires the Rex backend")
        elif not valid_rex_server(server):
            problems.append(f"project: terminal.servers: {machine} must name a Rex server")
    for machine in sorted(rex_hosts):
        if valid_rex_server(terminal_settings(cfg, machine, environ={})["server"]):
            continue
        setting = f"terminal.servers.{machine}" if machine != LOCAL and len(hosts) > 1 else "terminal.server"
        problems.append(f"project: machine {machine} needs a Rex server in {setting}")
    return problems


def valid_ssh_target(target):
    return isinstance(target, str) and SSH_TARGET.fullmatch(target) is not None


def _has_explicit_backend(cfg, label):
    terminal = cfg.get("terminal", {})
    return isinstance(terminal, dict) and bool(terminal)


def project_machines(repo=None, *, cfg=None, machine=None):
    """Resolve SSH targets from each machine's backend, or list the legacy catalog."""
    cfg = cfg if cfg is not None else load(repo) if repo else {}
    terminal = cfg.get("terminal", {})
    if not isinstance(terminal, dict):
        return {}
    hosts = cfg.get("machines", {})
    targets = cfg.get("ssh_targets", {})
    if not isinstance(hosts, dict) or not hosts:
        if terminal.get("backends", {}) == {} and terminal.get("backend", "herdr") == "herdr":
            return herdr_machines()
        return {}
    if (terminal.get("backends", {}) == {} and terminal.get("backend", "herdr") == "herdr"
            and (bool(terminal) or foreman_terminal_backend() == "herdr")
            and not (isinstance(targets, dict) and targets)):
        return herdr_machines()
    if machine is not None and machine not in hosts:
        return {}
    labels = hosts if machine is None else [machine]
    catalog = None
    result = {}
    for label in labels:
        if label == LOCAL:
            continue
        backend = terminal_settings(cfg, label).get("backend")
        if backend == "herdr":
            if catalog is None:
                catalog = herdr_machines()
            if label in catalog:
                result[label] = catalog[label]
        elif backend == "rex":
            if isinstance(targets, dict) and valid_ssh_target(targets.get(label)):
                result[label] = {"target": targets[label], "enabled": True}
            elif not _has_explicit_backend(cfg, label):
                if catalog is None:
                    try:
                        catalog = herdr_machines()
                    except (SystemExit, OSError, subprocess.SubprocessError):
                        catalog = {}
                if label in catalog:
                    result[label] = catalog[label]
    return result


def settings_machines(cfg):
    """Project settings that name only local checkouts need no catalog."""
    machines = cfg.get("machines")
    return project_machines(cfg=cfg) if isinstance(machines, dict) and machines.keys() - {LOCAL} else {}


def machine_target(machines, label):
    item = machines.get(label)
    if item is None:
        raise ValueError(f"{label} is not a configured remote machine")
    if not item.get("enabled", True):
        raise ValueError(f"remote machine {label} is disabled")
    return item["target"]


# Runs on the machine, in its login shell: argv = path, owner/repo, agent
# executable, token variable names. Prints what a project machine needs.
MACHINE_PROBE = """
import json, os, re, shutil, subprocess, sys
path, repo, exe, names = os.path.expanduser(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4:]
out = {"checkout": os.path.exists(os.path.join(path, ".git")), "origin": "", "origin_matches": False}
if out["checkout"]:
    r = subprocess.run(["git", "-C", path, "remote", "get-url", "origin"], capture_output=True, text=True)
    out["origin"] = r.stdout.strip()
    url = re.sub(r"\\.git$", "", out["origin"].rstrip("/"))
    out["origin_matches"] = bool(re.search(r"[:/]" + re.escape(repo) + "$", url, re.I))
out["tools"] = {t: bool(shutil.which(t)) for t in exe.split(",") + ["git", "gh", "python3"]}
out["tokens"] = {n: bool(os.environ.get(n)) for n in names}
print(json.dumps(out))
"""


def token_names(cfg):
    """The token variables the tiers' profiles need, by name."""
    names = []
    for tier in cfg.get("tiers", {}).values():
        for profile in tier:
            gateway = cfg["gateways"].get(cfg["profiles"].get(profile, {}).get("gateway"), {})
            if gateway.get("token_env") and gateway["token_env"] not in names:
                names.append(gateway["token_env"])
    return names


def machine_state(label, path, repo, cfg, machines=None):
    """Whether a machine is ready for the project's agents: the checkout at
    `path` is there and its origin is `repo`; the agent program, git, gh and
    python3 are on PATH; the tiers' token variables are set (names only).
    A remote machine is checked inside its login shell, as agents start
    there. Returns the probe's answer with "ready" and "problems"."""
    from remote import remote_argv
    tiered = {p for tier in cfg.get("tiers", {}).values() for p in tier if p in cfg.get("profiles", {})}
    exes = sorted({adapters.get(adapters.kind_of(cfg["profiles"][p])).EXECUTABLE for p in tiered}
                  or {adapters.get(adapters.DEFAULT).EXECUTABLE})
    args = [path, repo, ",".join(exes), *token_names(cfg)]
    if label == LOCAL:
        argv = [sys.executable, "-c", MACHINE_PROBE, *args]
    else:
        machines = project_machines(cfg=cfg, machine=label) if machines is None else machines
        argv = remote_argv(machine_target(machines, label), ["python3", "-c", MACHINE_PROBE, *args])
    out = subprocess.run(argv, capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"{label}: {out.stderr.strip()[-300:]}")
    state = json.loads(out.stdout.strip().splitlines()[-1])  # a login shell may print lines first
    problems = []
    if not state["checkout"]:
        problems.append(f"no git checkout at {path}")
    elif not state["origin_matches"]:
        problems.append(f"the checkout's origin is {state['origin'] or 'not set'}, not {repo}")
    problems += [f"{tool} is not on PATH in the login shell" for tool, ok in state["tools"].items() if not ok]
    problems += [f"token variable {name} is not set in the login shell" for name, ok in state["tokens"].items()
                 if not ok]
    return {**state, "ready": not problems, "problems": problems}


def is_self(plugin_dir):
    """Whether a plugin directory is this plugin (by path or by manifest name)."""
    path = os.path.realpath(os.path.expanduser(plugin_dir))
    if path == os.path.realpath(SELF_DIR):
        return True
    manifest = read_json(os.path.join(path, ".claude-plugin", "plugin.json"))
    return manifest.get("name") == SELF


def session_plugin_dirs(cmdline=None):
    """The --plugin-dir directories the Claude Code session running this script
    was started with (a `claude` shell wrapper's flags show up here too), kept
    to real plugin directories, agent-foreman left out."""
    if cmdline is None:
        pid = os.environ.get("CLAUDE_PID", "")
        if not pid.isdigit():
            return []
        proc = f"/proc/{pid}/cmdline"
        if os.path.exists(proc):
            with open(proc, "rb") as f:
                args = [a.decode() for a in f.read().split(b"\0") if a]
        else:
            out = subprocess.run(["ps", "-o", "command=", "-p", pid], capture_output=True, text=True)
            args = out.stdout.split()
    else:
        args = list(cmdline)
    found = []
    for i, a in enumerate(args):
        if a == "--plugin-dir" and i + 1 < len(args):
            d = args[i + 1]
        elif a.startswith("--plugin-dir="):
            d = a.split("=", 1)[1]
        else:
            continue
        if os.path.isfile(os.path.join(os.path.expanduser(d), ".claude-plugin", "plugin.json")) \
                and not is_self(d) and d not in found:
            found.append(d)
    return found


def plugin_list(plugin_dirs=()):
    """Claude Code's plugin list, with the settings' `plugin_dirs` loaded the
    way `claude --plugin-dir` loads them for a session."""
    argv = ["claude"]
    for d in plugin_dirs:
        argv += ["--plugin-dir", os.path.expanduser(d)]
    try:
        out = subprocess.run(argv + ["plugin", "list", "--json"], capture_output=True, text=True, check=True)
    except FileNotFoundError:
        plugins = []
        for directory in plugin_dirs:
            path = os.path.realpath(os.path.expanduser(directory))
            manifest = read_settings(os.path.join(path, ".claude-plugin", "plugin.json"))
            name = manifest.get("name")
            if isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", name):
                plugins.append({"id": name, "installPath": path, "enabled": True, "scope": "session"})
        return plugins
    return json.loads(out.stdout)


def local_skills(plugins=None, user_skills_dir=None, agent=None):
    """Skills this machine's Claude Code can load: ref -> skill directory.

    A plugin skill is `plugin:skill`; a plugin with `SKILL.md` at its root and
    no `skills/` is one skill, `plugin:plugin`. A user skill in
    ~/.claude/skills is `skill`. A link that points nowhere is left out, and
    so is this skill, however it is installed.
    """
    plugins = plugin_list() if plugins is None else plugins
    user_skills_dir = user_skills_dir or os.path.join(
        os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude"), "skills")
    found = {}
    for p in plugins:
        if not p.get("enabled") or not p.get("installPath"):
            continue
        name = p["id"].split("@", 1)[0]
        if name == SELF or is_self(p["installPath"]):
            continue
        root = os.path.join(p["installPath"], "skills")
        if not os.path.isdir(root):
            if os.path.isfile(os.path.join(p["installPath"], "SKILL.md")):
                found[f"{name}:{name}"] = p["installPath"]
            continue
        for entry in sorted(os.listdir(root)):
            if os.path.isfile(os.path.join(root, entry, "SKILL.md")):
                found[f"{name}:{entry}"] = os.path.join(root, entry)
    roots = [user_skills_dir]
    native = os.path.join(os.path.expanduser("~"), ".agents", "skills")
    if native != user_skills_dir and (agent == "codex" or os.environ.get("AF_FOREMAN_CHECKOUT")):
        roots.insert(0, native)
    for root in reversed(roots):
        if not os.path.isdir(root):
            continue
        for entry in sorted(os.listdir(root)):
            path = os.path.realpath(os.path.join(root, entry))
            if os.path.isfile(os.path.join(path, "SKILL.md")) and entry != SELF and path != os.path.realpath(SELF_DIR):
                found[entry] = path
    return found


def whole_plugins(cfg, plugins=None):
    """Plugin name -> its entry in the settings' plugin_dirs, for each plugin
    loaded from there."""
    entries = {os.path.realpath(os.path.expanduser(d)): d for d in plugin_dirs(cfg)}
    plugins = plugin_list(plugin_dirs(cfg)) if plugins is None else plugins
    out = {}
    for p in plugins:
        entry = entries.get(os.path.realpath(p.get("installPath") or ""))
        if p.get("scope") == "session" and p.get("enabled") and entry:
            out[p["id"].split("@", 1)[0]] = entry
    return out


def installed_elsewhere(plugins=None):
    """(plugin id, directory) of each plugin installed on this machine but not
    enabled for this folder, such as one installed for another project."""
    plugins = plugin_list() if plugins is None else plugins
    enabled_names = {p["id"].split("@", 1)[0] for p in plugins if p.get("enabled")}
    return [(p["id"], p["installPath"]) for p in plugins
            if not p.get("enabled") and p.get("installPath") and p["id"].split("@", 1)[0] not in enabled_names
            and not is_self(p["installPath"])]


def project_skills(cfg, extra=()):
    """Every skill name the project's agents may need: bundle.skills, each
    loop stage's skills, then `extra`, without repeats, in that order."""
    refs = list(cfg.get("bundle", {}).get("skills", []))
    for which in loops.LOOPS:
        for st in cfg.get("loop", {}).get(which, []):
            refs += st.get("skills", [])
    refs += list(extra)
    seen = []
    for ref in refs:
        if ref not in seen:
            seen.append(ref)
    return seen


def role_tier(difficulty, role="lead", cfg=None):
    """The model tier a role takes for a task of that difficulty: the
    difficulty's tier raised by the role's `step` (loop.roles), capped at high.
    Standard: the red team and QA one above, every other role the same."""
    if difficulty not in TIERS:
        raise ValueError(f"difficulty must be one of {', '.join(TIERS)}")
    roles = (cfg or {}).get("loop", {}).get("roles", {})
    step = roles[role].get("step", 0) if role in roles else ROLE_STEP.get(role, 0)
    return TIERS[min(len(TIERS) - 1, TIERS.index(difficulty) + step)]


def lead_profile(cfg, difficulty):
    """The profile a lead starts with: the first of the difficulty's tier."""
    profiles = tier_profiles(cfg, difficulty)
    return profiles[0] if profiles else None


def role_candidates(cfg, difficulty, role, skip=(), lead=None):
    """Rank eligible alternatives first and include the lead last if allowed."""
    lead = lead or lead_profile(cfg, difficulty)
    top = TIERS.index(role_tier(difficulty, role, cfg))
    out = []
    for tier in TIERS[top:]:
        out += [p for p in tier_profiles(cfg, tier, skip) if p not in out]
    if lead in out:
        out.remove(lead)
        if cfg.get("loop", {}).get("roles_may_share_lead_profile") is True:
            out.append(lead)
    return out


def candidate_problems(cfg):
    """Report missing lead or role candidates for each difficulty."""
    problems = []
    loop = cfg.get("loop", {})
    roles = sorted({s["actor"] for w in ("work", "check") for s in loop.get(w, [])
                    if isinstance(s, dict) and s.get("actor") in loop.get("roles", {})})
    for difficulty in TIERS:
        if not tier_profiles(cfg, difficulty):
            problems.append(f"tiers: {difficulty} has no profile for the lead")
            continue
        for role in roles:
            if not role_candidates(cfg, difficulty, role):
                missing = ("no eligible profile" if loop.get("roles_may_share_lead_profile") is True
                           else f"no profile other than the lead's ({lead_profile(cfg, difficulty)})")
                problems.append(f"tiers: at {difficulty} difficulty, role {role} has {missing}; "
                                f"add one to tier {role_tier(difficulty, role, cfg)} or above")
    return problems


def tier_profiles(cfg, tier, skip=()):
    """The tier's profiles in order, without the skipped ones (a usage limit or
    a gateway error moves on to the next)."""
    return [p for p in cfg.get("tiers", {}).get(tier, []) if p not in skip]


def tier_effort(cfg, tier):
    """The configured model effort for `tier`, or None when unset."""
    effort = cfg.get("tier_effort", {})
    if not isinstance(effort, dict):
        return None
    level = effort.get(tier)
    return level if isinstance(level, str) and level in EFFORTS else None


def role_effort(cfg, difficulty, role="lead"):
    """The configured model effort for `role` at `difficulty`, or None when unset."""
    return tier_effort(cfg, role_tier(difficulty, role, cfg))


def label(cfg, event, **values):
    """Tab label for an event or a stage, from the project's label formats."""
    fmt = cfg["labels"].get("events", {}).get(event) or cfg["labels"]["default"]
    fields = {p: "" for p in PLACEHOLDERS}
    fields.update({k: str(v) for k, v in values.items()})
    return " ".join(fmt.format(**fields).split())


def _steps_by_id(workflow, group):
    steps = workflow.get(group)
    return {s["id"]: s for s in steps} if _id_list(steps) else {}


def _step_patch(written, group, step_id):
    steps = written.setdefault("loop", {}).setdefault(group, [])
    for step in steps:
        if step["id"] == step_id:
            return step
    step = {"id": step_id}
    steps.append(step)
    return step


def _keep_legacy_user_bindings(previous, full, written):
    """Keep unchanged legacy user slots available to older projects."""
    old_loop = previous.get("loop", {})
    if "skills" in full or not isinstance(old_loop, dict):
        return False
    if not previous.get("skills") and (not old_loop or old_loop.get("version") == loops.SETTINGS_VERSION):
        return False
    old_settings = _workflow_settings(previous)
    if "skills" in old_settings:
        return False
    before = old_settings["loop"]
    desired = full.get("loop", {})
    if not isinstance(before, dict) or not isinstance(desired, dict):
        return False
    for group in loops.LOOPS:
        old_steps = _steps_by_id(old_loop, group)
        effective = _steps_by_id(before, group)
        patches = _steps_by_id(written.get("loop", {}), group)
        for step_id, step in _steps_by_id(desired, group).items():
            raw = old_steps.get(step_id, {})
            refs = step.get("skills", [])
            if refs != effective.get(step_id, {}).get("skills", []):
                patch = _step_patch(written, group, step_id)
                patch.update(skills=refs, skills_version=loops.SETTINGS_VERSION)
            elif "skills" in raw:
                patch = _step_patch(written, group, step_id)
                patch.update({k: raw[k] for k in ("skills", "skills_version") if k in raw})
            elif step_id in patches:
                patches[step_id].pop("skills", None)
        if group in written.get("loop", {}) and patches:
            steps = [s for s in written["loop"][group] if len(s) > 1]
            if steps:
                written["loop"][group] = steps
            else:
                del written["loop"][group]
    if written.get("loop") == {}:
        del written["loop"]
    if old_loop.get("version") == loops.SETTINGS_VERSION and "loop" in written:
        written["loop"]["version"] = loops.SETTINGS_VERSION
    if "skills" in previous:
        written["skills"] = previous["skills"]
    return True


def _keep_explicit_project_bindings(inherited, previous, full, written):
    """Keep project choices even when they equal the current user settings."""
    stored = previous.get("loop", {})
    desired = full.get("loop", {})
    if not isinstance(stored, dict) or not isinstance(desired, dict):
        return
    explicit = {(group, s["id"]) for group in loops.LOOPS for s in _steps_by_id(stored, group).values()
                if "skills" in s}
    if previous.get("skills"):
        _workflow_settings(inherited, previous, explicit=explicit)
    for group, step_id in sorted(explicit):
        step = _steps_by_id(desired, group).get(step_id, {})
        if "skills" in step:
            _step_patch(written, group, step_id)["skills"] = step["skills"]


def save(level, full, repo=None, saved=None, skills=None, dry_run=False):
    """Write the part of `full` (settings as they should be in effect at that
    level) that differs from the level below. Returns (path, written, problems).
    The models are never written here: they live in providers.json."""
    inherited = {}
    if level == "project":
        inherited = _without_models(read_settings(user_path()))
        path = project_path(repo)
    else:
        path = user_path()
    base = with_providers(_workflow_settings(inherited))
    written = diff(base, full)
    previous = read_settings(path)
    keeping_legacy = level == "user" and _keep_legacy_user_bindings(previous, full, written)
    if level == "project":
        _keep_explicit_project_bindings(inherited, previous, full, written)
    if not keeping_legacy and isinstance(written.get("loop"), dict):
        written["loop"]["version"] = loops.SETTINGS_VERSION
    effective = merge(base, written)
    if keeping_legacy:
        effective = with_providers(_workflow_settings(written))
    if level == "project":
        effective.setdefault("repo", repo)
        effective.setdefault("workspace", repo.split("/", 1)[1])
    problems = settings_problems(effective, repo=repo if level == "project" else None, saved=saved, skills=skills,
                                 project=level == "project")
    held = [k for k in MODEL_KEYS if k in written]
    if held:
        problems.append(f"{', '.join(held)}: models are set in {providers_path()}, not saved here")
    if level == "project":
        written["repo"] = repo
    if not problems and not dry_run:
        write_json(path, written)
    return path, written, problems


def plugin_dirs(cfg):
    """The settings' plugin directories that exist; a wrong entry is reported by
    validate(), and left out here so the rest of the lookup still works."""
    dirs = cfg.get("plugin_dirs", [])
    if not isinstance(dirs, list):
        return []
    return [d for d in dirs if isinstance(d, str) and os.path.isdir(os.path.expanduser(d))]


def _cli(argv):
    ap = argparse.ArgumentParser(prog="config.py", description="agent-foreman settings")
    ap.add_argument("command", choices=["paths", "providers", "show", "report", "check", "save", "check-machine", "profiles",
                                        "projects", "machines", "skills", "plugin-dir-candidates", "tier"])
    ap.add_argument("--init", action="store_true", help="providers: write the file from the standard when missing")
    ap.add_argument("rest", nargs="*", help="save: user or project; check-machine: MACHINE PATH")
    ap.add_argument("--plugin-dir", action="append", default=[], help="skills: a plugin directory to add")
    ap.add_argument("--project", metavar="OWNER/REPO")
    ap.add_argument("--difficulty", choices=TIERS)
    ap.add_argument("--role", default="lead")
    ap.add_argument("--lead", metavar="PROFILE", help="tier: the profile the task's lead runs on")
    ap.add_argument("--skip", default="", metavar="PROFILE,...")
    ap.add_argument("--task", default="<task>")
    ap.add_argument("--language", help="report: the person's language when report.language is auto")
    ap.add_argument("--agent", default=adapters.DEFAULT, choices=adapters.KINDS)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kind", choices=adapters.KINDS, help="tier: restrict the candidate agents to one runtime")
    ap.add_argument("--models", action="store_true", help="check: ask each provider for its model list")
    args = ap.parse_args(argv)
    if args.project and not REPO.match(args.project):
        print(f"config.py: --project must look like owner/name, not {args.project!r}", file=sys.stderr)
        return 2

    if args.command == "paths":
        info = {"standard": defaults_path(), "user": user_path(), "providers": providers_path(), "state": state_dir(),
                "cache": cache_dir()}
        if args.project:
            info.update(project=project_path(args.project), work=work_path(args.project),
                        log=log_path(args.project), memory=memory_path(args.project))
        print(json.dumps(info, indent=2))
    elif args.command == "providers":
        path, created = providers_path(), False
        sample = None
        if args.init and not os.path.exists(path):
            sample = provider_sample(args.agent)
            if not args.dry_run:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                try:
                    with open(path, "x", encoding="utf-8") as output:
                        output.write(sample)
                    created = True
                except FileExistsError:
                    pass
        problems = providers_problems(read_settings(path)) if os.path.exists(path) else []
        result = {"path": path, "exists": os.path.exists(path), "created": created, "problems": problems}
        if args.dry_run and sample is not None:
            result["proposed"] = json.loads(sample)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        if problems:
            return EXIT_SETUP_NEEDED
    elif args.command == "show":
        warnings = []
        print(json.dumps(load(args.project, warnings=warnings), indent=2, ensure_ascii=False))
        for warning in warnings:
            print(f"config.py: {warning}", file=sys.stderr)
    elif args.command == "report":
        try:
            report = report_settings(load(args.project)["report"], args.language)
        except ValueError as error:
            print(f"config.py: {error}", file=sys.stderr)
            return EXIT_SETUP_NEEDED
        print(json.dumps(report, indent=2, ensure_ascii=False))
    elif args.command == "check":
        cfg = load(args.project)
        problems = settings_problems(cfg, repo=args.project, saved=settings_machines(cfg), project=bool(args.project),
                                     skills=local_skills(plugin_list(plugin_dirs(cfg)), agent=args.agent))
        if args.project and not os.path.exists(project_path(args.project)):
            problems.insert(0, f"project {args.project} has no settings yet ({project_path(args.project)})")
        if args.models:
            for gw, name, model_id, state, why in model_lists(cfg):
                line = f"model {name} ({model_id}) at {gw}: {state}" + (f": {why}" if why else "")
                (problems.append(line) if state == "not listed" else print(line))
        for p in problems:
            print(p)
        if problems:
            return EXIT_SETUP_NEEDED
        print("ok")
    elif args.command == "save":
        level = args.rest[0] if len(args.rest) == 1 else None
        if level not in ("user", "project") or (level == "project" and not args.project):
            print("config.py: save needs user, or project with --project OWNER/REPO", file=sys.stderr)
            return 2
        full = json.load(sys.stdin)
        dirs = plugin_dirs(full) if "plugin_dirs" in full else plugin_dirs(load(args.project))
        path, written, problems = save(level, full, repo=args.project, saved=settings_machines(full),
                                       skills=local_skills(plugin_list(dirs), agent=args.agent), dry_run=args.dry_run)
        for p in problems:
            print(p)
        if problems:
            return EXIT_SETUP_NEEDED
        print(json.dumps({"path": path, "written": written, "dry_run": args.dry_run}, indent=2,
                         ensure_ascii=False))
    elif args.command == "check-machine":
        if len(args.rest) != 2 or not args.project:
            print("config.py: check-machine needs MACHINE PATH and --project OWNER/REPO", file=sys.stderr)
            return 2
        try:
            state = machine_state(*args.rest, args.project, load(args.project))
        except (ValueError, RuntimeError) as e:
            print(f"config.py: {e}", file=sys.stderr)
            return 1
        print(json.dumps(state, indent=2))
        return 0 if state["ready"] else EXIT_SETUP_NEEDED
    elif args.command == "profiles":
        cfg = load(args.project)
        for name, p in cfg["profiles"].items():
            roles = p.get("roles")
            role_text = "  roles " + "/".join(roles[r] for r in ROLES) if roles else ""
            print(f"{name:12} {p['gateway']:24} {p['model']}{role_text}")
    elif args.command == "projects":
        root = os.path.join(state_dir(), "projects")
        for entry in sorted(os.listdir(root)) if os.path.isdir(root) else []:
            p = read_settings(os.path.join(root, entry, "project.json"))
            if p.get("repo"):
                print(f"{p['repo']:40} {' '.join(p.get('machines', {}))}")
    elif args.command == "tier":
        if not args.difficulty:
            print("config.py: tier needs --difficulty low|mid|high", file=sys.stderr)
            return 2
        cfg = load(args.project)
        roles = ["lead"] + list(cfg.get("loop", {}).get("roles", {}))
        if args.role not in roles:
            print(f"config.py: --role must be one of {', '.join(roles)}, not {args.role!r}", file=sys.stderr)
            return 2
        tier = role_tier(args.difficulty, args.role, cfg)
        skip = [x for x in args.skip.split(",") if x]
        profiles = (tier_profiles(cfg, tier, skip) if args.role == "lead"
                    else role_candidates(cfg, args.difficulty, args.role, skip, lead=args.lead))
        if args.kind:
            profiles = [p for p in profiles if adapters.kind_of(cfg["profiles"][p]) == args.kind]
        out = {"tier": tier, "profiles": profiles, "pick": profiles[0] if profiles else None}
        effort = tier_effort(cfg, tier)
        if effort:
            out["effort"] = effort
        print(json.dumps(out))
        if not profiles:
            return EXIT_SETUP_NEEDED
    elif args.command == "machines":
        codex_local = args.agent == "codex" or os.environ.get("AF_FOREMAN_CHECKOUT")
        machines = (settings_machines(load(args.project)) if args.project else
                    {} if codex_local and not shutil.which("herdr") else herdr_machines())
        for name, m in machines.items():
            print(f"{name:24} {m['target']:32} {'enabled' if m['enabled'] else 'disabled'}")
    elif args.command == "plugin-dir-candidates":
        for d in session_plugin_dirs():
            print(d)
        for plugin_id, d in installed_elsewhere():
            print(d)
            print(f"config.py: {d} is {plugin_id}, installed but not enabled here; a cache path like it changes "
                  f"when the plugin updates", file=sys.stderr)
    elif args.command == "skills":
        dirs = plugin_dirs(load(args.project)) + [os.path.abspath(os.path.expanduser(d)) for d in args.plugin_dir]
        for ref, path in local_skills(plugin_list(dirs), agent=args.agent).items():
            print(f"{ref:44} {path}")
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
