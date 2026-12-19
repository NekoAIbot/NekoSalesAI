# NERA — M0.1 Stage D Closeout and Stage E Start

Status: Stage D implementation and local verification complete on
`release/m01-stage-d` at `a47a2c5`. CI run `50538599956` is dispatched for that
commit. **Not deployed.** Stage E has started; deployment remains gated on owner
authorization.

---

## 1. What Stage D changed

- `users.token_version` (migration `7a1f2c3d4e5b`, additive, `server_default 0`)
  is embedded as the `tv` claim in every access token.
- Password reset and forced temporary-password issuance bump the generation,
  rejecting every previously issued token for that user while leaving other
  accounts untouched.
- The sales admin helper (`sales.py::_is_authorized_admin`) and the optional
  checkout identity (`get_current_user_optional`) now use the same session
  generation check instead of ad-hoc JWT decoding.
- `test_session_invalidation.py` (5 tests) covers old-token rejection, tokens
  without a generation, reset invalidation, per-user isolation, and the
  optional checkout identity.
- Provisioning regression coverage was moved to the single-use setup claim
  flow, which rotates the workspace API key on redemption. Hand-minted test
  tokens now carry the generation the shared dependency requires.
- `c3e7f1a8b9d2` now uses the SQLite batch path for the credential-claims
  unique constraint and the direct constraint on PostgreSQL. This was a
  pre-existing failure in `test_migrations`, independent of the token work.

---

## 2. Verification evidence

### Local (project venv, Python 3.14.7, sequential, bounded per file)

- Per-file sweep: **60/60 test files pass**. The first sweep covered 55 files;
  `test_migrations` failed there on the SQLite constraint defect, fixed and
  re-run green (5/5). The four files not yet reached at interruption then
  passed: `test_support_facts` 18, `test_two_agent_workspace` 16,
  `test_widget` 17, `test_zuri_and_naming` 4.
- Targeted runs after the fixes:
  - `test_session_invalidation` 5/5
  - `test_auth_boundary_b4` 8/8
  - `test_independent_acceptance` 7/7
  - `test_customer_boundary` 6/6
  - `test_sales_flow` 27/27 (including the new stale-admin reasoning test)
  - `test_payment_recovery_survivability` 10/10
  - `test_provisioning_admin_regression` 14/14
  - `test_checkout` 61/61
  - `test_registration_admin_regression` 4/4
  - `test_auth_settings` 5/5
  - `test_email_verification` green
  - `test_migrations` 5/5
- Migration head: single head `7a1f2c3d4e5b`; no branch heads.
- `alembic upgrade head` from an empty SQLite database succeeds and matches the
  models (asserted by `test_migrations`).

### CI

- Dispatched run **50538599956** for commit `a47a2c573268171e4d641e8871625ce509e415e6`,
  workflow `M0.1 Stage C Full Suite`, Python 3.11.11, SQLite in-memory, 30-minute
  job timeout. Result recorded in section 3.

### Deployment / production

- Render public health on the live release (`ac78c87`, unchanged): 3/3 HTTP 200
  with `{"status":"healthy","database":"connected","api":"running","version":"1.0.0"}`.
- Stage D has **not** been deployed. No live database mutation, credential
  rotation, payment, or external-account action was performed.

---

## 3. CI result

- Run **50538599956**, commit `a47a2c573268171e4d641e8871625ce509e415e6`,
  workflow `M0.1 Stage C Full Suite`, Python 3.11.11, Ubuntu 22.04,
  SQLite in-memory, job timeout 30 minutes.
- Job `Full Test Suite (Python 3.11.11)`: **success**, 20:55:16Z → 21:01:46Z
  (about 6.5 minutes).
- The full suite reached 100% with no failures and no errors; two opt-in live
  Paystack probes were skipped, consistent with the documented skip policy.
  This is the combined run that would expose cross-file contamination; none
  was observed.
- The documentation commit that follows is docs-only and does not change test
  or application scope; the green run above covers the code at `a47a2c5`.

---

## 4. Migration safety and deployment sequencing

- Additive, non-destructive column with a server default; existing rows receive
  `0` without a data backfill step.
- Single head; the revision chain is linear (`d4f8e2a1b9c3 -> 7a1f2c3d4e5b`).
- Render start command runs `alembic upgrade head && uvicorn ...`, so the
  migration completes before the app accepts traffic. A failed migration stops
  the deploy rather than starting a mismatched app.
- Rollback requires reverting the application and the migration together; the
  column downgrade drops `token_version`, and the pre-migration code does not
  read it.
- **Mandatory reauthentication after deploy:** tokens issued before this change
  carry no `tv` claim and are rejected by design. Every existing user must sign
  in once after deployment. No password reset or forced change is required; the
  next login mints a token with the current generation. This should be
  communicated in the release note.

---

## 5. Acceptance criteria — Stage D

| Criterion | Evidence | Status |
|---|---|---|
| Old token rejected after generation bump | `test_session_invalidation` 2/2 | verified locally |
| Token without generation rejected | `test_session_invalidation` 1/1 | verified locally |
| Reset/temp issuance invalidates only that user | `test_session_invalidation` 2/2 | verified locally |
| Optional checkout identity rejects stale token | `test_session_invalidation` 1/1 (new) | verified locally |
| Privileged sales response requires current admin token | `test_sales_flow` new test + 26/26 file | verified locally |
| Stale test tokens no longer cause false 401s | 5 test files updated; files green | verified locally |
| Claim flow coverage incl. key rotation | `test_auth_boundary_b4` 8/8 | verified locally |
| Migration applies on SQLite and matches models | `test_migrations` 5/5 | verified locally |
| Full suite in CI | run 50538599956 | pending/in progress |
| Production deploy | not performed | gated |

---

## 6. Stage E — scope, inventory, requirements

### Inventory (as of `a47a2c5`)

- Test files: 60 (`backend/tests/test_*.py`).
- Migrations: 43 revision files; single head `7a1f2c3d4e5b`.
- CI workflows: 3 (`m01-security-patch-ci.yml`,
  `m01-stage-c-full-suite.yml`, `crm-security-verify.yml`).
- Branch: `release/m01-stage-d` at `a47a2c5` (plus the documentation commit).
- Working tree: clean apart from the documentation commit.

### Stage E work items

1. **Render health checks** — completed against the live release (3/3 HTTP 200,
   database connected). Re-check after any deployment.
2. **Onboarding reconciliation** — verify both paths end to end:
   - registration → email verification → login;
   - paid order → single-use setup claim → key rotation → login → workspace access.
   Covered by `test_email_verification`, `test_provisioning_admin_regression`,
   `test_auth_boundary_b4`, `test_payment_recovery_survivability`, and
   `test_independent_acceptance`. Any live check must use test-mode keys and a
   synthetic buyer.
3. **Inventory** — recorded above; re-run after each commit and keep the
   migration head and workflow list current.
4. **Documentation** — this document, plus the release note that mandatory
   reauthentication follows deployment.

### Implementation requirements / remaining gates

- Owner authorization is required before deploying Stage D to Render or running
  any live migration. No deployment has been performed.
- `render.yaml`/live-environment drift (`production` + SQLite in the blueprint
  vs `staging` + external Supabase live) remains an owner decision; a blueprint
  sync would overwrite the live database URL and is not applied.
- Existing `is_admin=True` accounts remain privileged pending the separate
  Stage C plan and its own authorization.
- Live Paystack delivery is not exercised by the suite (memory/fake transport);
  live verification remains a separate, authorized check.
- Post-deploy: confirm health, confirm the migration head, and confirm users can
  sign in once with a freshly minted token.