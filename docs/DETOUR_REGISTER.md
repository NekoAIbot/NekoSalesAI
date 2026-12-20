# NERA — Detour Register

Last updated: 2026-12-20

A detour is work taken outside the immediate task to establish a root cause or verify a safety property. Each entry records justification, resolution and the exact roadmap return point. No detour changes acceptance criteria or weakens security.

| ID | Detour | Justification | Resolution | Return point |
|---|---|---|---|---|
| D1 | SQLite-safe unique constraint in c3e7f1a8b9d2 | test_migrations failed on SQLite because ADD CONSTRAINT is not supported; production may use PostgreSQL | Commit a47a2c5 uses batch alter on SQLite and a direct constraint on PostgreSQL; test_migrations 5/5 | M02 catalog reconciliation |
| D2 | Downgrade idempotency across the orphaned-table cleanup | `downgrade base` failed after d1f4a86b2c07 dropped tables with an intentionally empty downgrade; older revisions tried to drop missing indexes/tables | Commit 74978cb adds table-existence guards to 10 revisions and removes duplicate index/column operations in d2f4a8c1e907. Verified: upgrade head, downgrade base, upgrade head all exit 0 on fresh SQLite | M02 catalog reconciliation |
| D3 | Test token and claim-flow corrections | Tests minted JWTs without the new token_version claim or used a pre-rotation API key, producing false failures | Tests now carry the claim and exercise the single-use claim flow; server validation was not loosened | M02 catalog reconciliation |
| D4 | Render health retry after an initial timeout | A single failed health probe is not evidence of an outage | 3/3 HTTP 200 with database connected; no code change | M08 health-check decision |

Return-point rule: after the resolution in the right-hand column, resume the roadmap at the named milestone or task. Do not reopen closed work without a regression signal.
