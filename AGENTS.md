# Authoring Skills

## Korean-First Source (`user/` and `skills/`)

- Author and update files under `user/` and `skills/` in Korean first, then sync the English file from the Korean source.
- Name the Korean source `<NAME>.kr.md`:
  - `user/AGENTS.kr.md` -> `user/AGENTS.md`
  - `skills/<skill>/SKILL.kr.md` -> `skills/<skill>/SKILL.md`

## Writing Skills

- Start every `skills/<name>/SKILL.md` with YAML frontmatter: `name` matching the folder (lowercase, hyphenated) and a `description` stating what the skill does and when to activate it.
- Keep `SKILL.md` concise and under 24 KB (Antigravity's per-skill limit). Put bulky references or helpers in `references/` or `scripts/` and link them with relative paths.
- Keep `skills/` self-contained with one clear job—do not repeat global rules from `user/AGENTS.md`, and place workflows that need hooks, agents, or launchers under `plugins/`.

## Writing READMEs

- Write for someone who knows the tools and is new to the project, opening with what they can do with it and how it fits their workflow.
- Give the overview first and keep one purpose per section, adding copyable examples where they clarify an instruction.
- Keep first use easy to follow and link to reference docs for details.

## Verification

- Run tests with `unittest` (not `pytest`): `python3 -m unittest discover -s tests` (or `-p 'test_user_install.py'` for a single file).
- Check every Korean/English pair (`*.kr.md` and `*.md`) for matching `^#` heading counts, `^- ` bullet counts, and sentence-level parity.
- Verify skill size and registration with `wc -c skills/<name>/SKILL.md` (under 24 KB) and `npx -y skills add . --list` (lists skills without installing).
- Keep each rule defined in one place, and keep the coding index in `user/AGENTS*.md` aligned with the item names in `skills/principle-code/SKILL*.md`.
