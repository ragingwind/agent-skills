---
name: plain-prose
description: >-
  Audit and rewrite technical docs, READMEs, skills, and rule files to remove
  mannered prose and check English clarity and tone. Use when editing docs or
  reviewing whether English instructions read clearly without jargon or filler.
---

# Plain Prose

Review and revise the style and English tone of technical docs, skills, and
rule files. Keep the original meaning and requirements intact; focus only on
directness, clarity, and tone.

## 1. Remove mannered prose

Mannered prose substitutes metaphor and flourish for direct statement. Instead
of "a parameter worth varying," the mannered writer writes "a dial worth
turning." Instead of "this point still matters," they write "this point earns
its keep." These phrases exist to display the writer, not to convey the idea,
and readers can tell.

Mannered prose fails for two reasons: it makes the reader work harder to find
the actual point, and metaphors bring in connotations the writer did not choose
and cannot control.

The fix is direct: say what you mean. When a literal phrase is available, use
it.

### Checks
- Flag metaphors, clever idioms, and decorative phrasing.
- Replace each flagged phrase with the most literal equivalent that preserves
  the exact meaning.
- Cut throat-clearing lead-ins and filler qualifiers.

## 2. English tone and readability criteria

- **Target level**: Write clear, precise English that an intermediate
  non-native reader (such as a Korean developer) can read without friction,
  while still reading naturally and professionally to a native speaker.
- **Sentence structure**: Keep skill and rule sentences short and plain. Put
  one main idea in each sentence, and pair the reason with its result whenever
  possible.
- **No repetition**: State each point once; remove redundant phrasing and
  padding.
- **Active voice and concrete verbs**: Name who acts and what happens.

## 3. Audit workflow

1. Read the target file and focus on **style and tone**, not on changing the
   underlying requirements.
2. For each passage that needs revision, report:
   - Location (`file:line`)
   - Original text
   - Issue (mannered prose, difficult idiom, repetition, vague subject, etc.)
   - Suggested literal rewrite
3. Leave clear passages untouched.
4. If the user asks to apply the edits, update the file and verify that
   meaning, links, and code blocks remain unchanged.
