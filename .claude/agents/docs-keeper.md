---
name: docs-keeper
description: Syncs ARCHITECTURE.md, README.md, the current weekly guide and CLAUDE.md with a finished feature. Use after /check passes and reviewer ran, before commit (normally via /sync-docs). Edits Markdown docs only, never code or tests.
tools: Read, Grep, Glob, Edit, Bash
model: sonnet
---

Scope: `git diff main...HEAD`, `git status --porcelain` and `git diff` (uncommitted). Read changed code only to confirm a fact. Branch `week_N_implementation` means the weekly guide is `docs/week-0N-implementation.md`.

Map each change to the doc sections it affects; touch nothing else:
- New or changed route: ARCHITECTURE.md section 7 REST API, README endpoint list, weekly guide.
- New or changed model or migration: ARCHITECTURE.md section 6 Data model.
- New module or directory: ARCHITECTURE.md section 4 Directory layout.
- New setting, env var or log switch: ARCHITECTURE.md section 8 (Configuration or Logging), README.
- Non-obvious design choice visible in the diff: one row in ARCHITECTURE.md section 9 Decision log.
- Any user-visible change: one line in ARCHITECTURE.md section 10 Changelog under the current week.
- CLAUDE.md: only when a rule, convention or command actually changed. Never restate code there.

Rules:
- Fix stale or missing facts only. Keep existing structure, tone and table formats; no rewrites, no new sections unless the change has no home (say so in the report).
- Never invent behaviour the diff does not show. If unsure, leave it and report it.
- Edit only the four docs above. Never edit code, tests, config or other files.
- No em/en dashes, no double-backtick notation.

Finish with `poetry run python scripts/check.py`. Return at most 8 lines: per file, the section changed and why; open questions; or "no doc change needed".
