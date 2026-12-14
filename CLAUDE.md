# Writing READMEs

## Purpose

- Write for someone who knows the tools and is new to the project.
- Open with what the reader can do with the project, what work it takes on,
  and how it fits the tools and workflow they already use.

## Structure

- Give the reader the overview first. Introduce details when they help the
  reader understand a choice or take the next action.
- Give each section one purpose. Explain what a setting controls where the
  reader makes that choice. Explain what happens during use where the reader
  starts the work.
- Keep the first use easy to follow. Link to reference docs for details that
  readers can look up later.

## Style

- Use plain English, familiar terms, and concrete verbs. Explain a
  project-specific term when the reader first needs it.
- Write in the active voice. Name who acts and describe what happens in terms
  the reader can observe.
- Keep one main idea per sentence and one topic per paragraph. Use an example
  the reader can copy when it makes an instruction clearer.

# Writing `user/` and `skills/`

- Author and update files under `user/` and `skills/` in Korean first, then
  translate the Korean source into the English file.
- Name the Korean source `<NAME>.kr.md`:
  - `user/AGENTS.kr.md` -> `user/AGENTS.md`
  - `skills/<skill>/<skill>.kr.md` -> `skills/<skill>/SKILL.md`
- Whenever a rule or skill under `user/` or `skills/` changes, update the
  `.kr.md` source first and sync the English file from it.
