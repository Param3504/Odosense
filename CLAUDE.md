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

## Where things are

- docs/PLAN.md: the 10-day plan, the source of truth for what to build.
- docs/PROGRESS.md: what is done, day by day.
- docs/reviews/: the reviewer's findings per day.
