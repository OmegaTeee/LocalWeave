# Project admin: "what happened?"

**Status:** paused draft. No approach has been approved and nothing is built.
**Blocked by:** settling where client API keys live (see [Before resuming](#before-resuming)).

## The problem

You reopen a project and find uncommitted changes. You can't tell what an earlier session did, whether it finished, or what comes next. After a merge, it's easy to forget to deploy or refresh Serena and RAG, and it isn't obvious how to use those tools well.

## Goals

- **Where am I:** show what changed, and whether it is uncommitted, committed, pushed or merged.
- **What's next:** list unfinished work, gaps and follow-ups.
- **Upkeep:** after a merge, say which steps are due (deploy, Serena, tokensave, RAG) and link to a short guide for each.
- **Learning:** explain in plain English, for someone still learning git and these tools.
- **Privacy:** keep names, emails, home paths, project lists and keys out of the repo and out of agent context.

## Not goals

- Replacing or forking Cherry Studio. It can connect to LocalWeave through its settings.
- Adding NVIDIA auto-ontology. It models SQL databases, not code or notes.
- Moving the dotfiles repo into LocalWeave. That is a separate decision for later.
- Committing, pushing, merging or re-indexing on its own. The admin reports and suggests.

## Decided

- **Two places:** a short terminal summary when a project opens, linking to a fuller Obsidian note for that project.

Terminal sketch:

```text
my-project · fix/router-url · 3 uncommitted, 1 old stash
Last: pointed the router URL at LocalWeave (not committed)
Next: commit and open a PR
Upkeep: tokensave index is behind main
Full status → Obsidian: LocalWeave/Projects/my-project
```

## Proposed, not yet confirmed

- Work out what happened from git, the worktree and merged PRs, not from session logs. This works for any agent, and after a crashed session.
- Give each note one section the admin rewrites and one for your own notes that it never touches.
- Keep the project list and vault path in `~/.config/localweave/`, outside every repo.
- Collect facts with a script. The local model only explains them, so a summary still appears when it is off.

## Approaches

| | Approach | For | Against |
| --- | --- | --- | --- |
| 1 | New package, `packages/project-admin` (**recommended**) | Small and reliable; works without the model | One more package to maintain |
| 2 | Extend `ornith-harness` | Already talks to memory, RAG and Serena | One 1,164-line file; ties a git summary to a larger tool |
| 3 | Agent skill that writes the note | Quickest to make; richest explanations | Only works when someone remembers to run it |

## What exists today

- `ornith-harness status` and `ornith-harness serena` report on the backends and Serena. They are read-only.
- `packages/rag` provides `ragctl sync` and `ragctl status`, and keeps a SQLite manifest of indexed files.
- `scripts/deploy.zsh` appends `<time> <old> <new> <status>` to `~/.local/state/localweave/deploy-history.log`, which shows whether the deploy is behind `main`.
- Serena keeps its cache in `.serena/cache` and its notes in `.serena/memories`.

## Open questions

1. Which approach: 1, 2 or 3?
2. What counts as "opening a project": a new terminal in the folder, `cd` into it, or an agent session starting?
3. When does the Obsidian note refresh: on demand, when a project opens, or on a schedule?
4. How do we tell that Serena, tokensave or RAG is out of date? Check what each one records before promising a reminder.
5. Which projects are tracked, and are archived ones skipped?
6. Should a menu bar app reuse the shell of `packages/selection-assistant` for admin tasks such as client API keys? The text-selection feature itself is unused.

## Before resuming

- [ ] Settle client API keys: remove extra copies, replace guessable tokens, and choose where the keys live.
- [ ] Pick an approach.
- [ ] Answer the open questions.
- [ ] Write the design in `docs/superpowers/specs/` and approve it.
- [ ] Replace this draft with a step-by-step implementation plan.
