# OdoSense

Fleet mileage intelligence for cab owners: odometer against GPS trips and energy use (petrol, diesel, CNG, EV), with flags and plain-language explanations. Backend in backend/ (FastAPI, SQLAlchemy, SQLite, pytest). Frontend in frontend/ (React, TypeScript, Vite).

## Rules

- No Claude attribution anywhere: no Claude in commit messages, trailers or author names. Commit as the repo's configured user.
- No comments and no log or print statements in final code.
- Minimal, focused changes. Replace a whole file only when the change is extensive.
- Every table carries owner_id. Energy is stored with an explicit unit (litre, kg, kWh). Every reading can carry a source and a device id.
- Run `python -m pytest` in backend/ and `npm run build` in frontend/ before every commit.
- Never create, read or commit .env files, keys, tokens or passwords.
- Report results as they are. If a detector or model does not beat the simple baseline, say so in docs/results.md.

## Agents

Three agents in .claude/agents/ work as a pipeline, each owning its own files:

1. product-manager: docs/product/. Enhances the PRD and finds edge cases every day.
2. architect: docs/architecture/. Reviews the ask, raises concerns when it cannot design well, otherwise designs and writes HANDOFF.md.
3. fde: application code, tests and docs/PROGRESS.md. Builds only what a ready HANDOFF.md describes.

## Daily run

The orchestrator passes today's date to every agent and runs them in this order:

1. product-manager.
2. architect. If HANDOFF.md says blocked, send the open concerns back to product-manager, then run architect again. Repeat at most twice. If still blocked, stop and report the open concerns to the owner; do not run the fde.
3. fde, only when HANDOFF.md says ready.
4. Summarise for the owner: what the PM added, what the architect decided or pushed back on, what the FDE built, and the test result.

## Where things are

- docs/PLAN.md: the owner's starting roadmap, an input to the product manager.
- docs/product/PRD.md, edge-cases.md, daily/: product requirements, edge case backlog, daily notes.
- docs/architecture/ARCHITECTURE.md, decisions/, concerns.md, HANDOFF.md: design, decisions, pushbacks, the handoff to the FDE.
- docs/PROGRESS.md: what is built, slice by slice.
