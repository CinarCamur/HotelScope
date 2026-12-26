# Working on HotelScope

These instructions apply throughout the repository. Both developers work across the stack. Each session should work from the checked-out files without relying on private chat history.

## Before editing

1. Read [PROJECT.md](PROJECT.md) for user goals and [ARCHITECTURE.md](ARCHITECTURE.md) for design decisions and open questions.
2. Check the current branch and working tree with `git status -sb`. Read relevant code, tests and any more specific instructions. Preserve other contributors' changes.
3. Identify the requested outcome. Keep changes focused. If a material decision is unresolved or the task conflicts with a documented decision, explain the impact and ask one focused question before changing the affected design. Continue independent work.

## Implementation autonomy and approval

Within the requested task, proceed without a mandatory upfront plan or separate approval for routine work. You may create and edit files, refactor, debug, write and run tests, and try alternative implementations. You may add small, task-specific dependencies that fit the agreed stack. Explain any added dependency in the handoff.

Get explicit approval from the developer before you:

- Replace a core technology or change the AI architecture, including the two-layer routing policy.
- Make a major database schema change, such as restructuring core relationships or dropping stored data.
- Push to a remote branch or merge changes. Approval to push does not authorize a merge.

If the developer already authorized a specific action, proceed within that scope without asking again.

## Shared conventions

- Work on a task branch. Keep `main` for reviewed changes. Avoid force pushes, destructive resets and unrelated refactors.
- Keep the root `index.html` intact unless the task specifically concerns the project website.
- Use English for shared documentation, code identifiers and comments. Reply in the developer's language. Keep explanations short and discuss one decision at a time.
- Run application services through Docker Compose. Support Windows and macOS. Avoid requiring host Python or Node for normal development.
- Keep secrets out of Git, logs and frontend code. Use local environment variables and placeholders in `.env.example`. Exclude IDE settings, local dependencies and real guest data from commits.
- Keep AI routing in the backend. Follow the [analysis policy](ARCHITECTURE.md#analysis-policy). Use synthetic fixtures and mocked responses for routine tests.
- When changing a shared API or data schema, update its consumers, tests and applicable migrations together. Coordinate incompatible changes with the other developer.

## Before handing off

- Review the diff and run `git diff --check`. Check untracked files too. For documentation changes, verify links and consistency across the three root documents.
- Once Compose exists, validate changes with `docker compose config --quiet`. Run relevant tests in the affected containers. For routing changes cover clear, mixed, uncertain and failed responses. Report what actually ran and any gaps.
- Update PROJECT.md when scope changes and ARCHITECTURE.md when the team agrees on a design change. Keep workflow rules here. Link to the owning document instead of duplicating settings.
- Summarize changed behavior, verification and anything the other developer must do after pulling. Do not claim that a proposed feature is already implemented.
