---
name: sync-docs
description: Sync docs with the finished feature; use after /check passes and reviewer ran, before commit.
allowed-tools: Agent, Bash(git diff:*), Bash(git status:*)
---

1. Run the `docs-keeper` agent on the current branch. Pass any feature notes from the conversation (what was built, decisions made) in the prompt.
2. Show its summary and `git diff --stat -- '*.md'`.
3. Do not commit. The user reviews the doc diff first; docs go in the feature commit or a separate "Update docs for X." commit.
