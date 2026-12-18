# M0.1 Stage C — Recovery and Continuous Execution Evidence

Status: **implementation green on `stage-c/seller-ownership`; not merged, not deployed, and not M0.1 acceptance.**

This record reconciles the unexpected PC restart and the unfinished Stage C
checkpoint. It distinguishes verified local results, remote CI results, and
items that remain gated.

## 1. Recoverable state

- Production release: `ac78c87cba42e71572fbd2fbe0a2da00edcd6a76` on `main`
  and `release/m01-b4-security`, deployed and verified before the restart.
- Stage C branch: `stage-c/seller-ownership`.
- Interrupted work found at resume:
  - an uncommitted `backend/app/payments/provisioning.py` edit that rejected
    missing/unreadable quotes but still fell back for catalog plans;
  - a zero-byte stale `.git/index.lock` in the isolated worktree.
- Recovery actions:
  - archived the interrupted provisioning file and the stale lock under
    `nera-c-recovery-20261218/` (outside the repository);
  - confirmed the branch was at `ee35ae2` and that `ac78c87` was an ancestor;
  - no branch reset, no worktree deletion, no protected-file overwrite.

## 2. Seller/buyer ownership

The prior commit `1d36793` established explicit seller/buyer ownership in
checkout, Telegram linking, entitlements and provisioning. The recovery
commit `cffb484` closes the remaining provisioning gaps:

- a catalog plan is resolved from its published figure without a quote;
- a plan that is neither a quote nor a catalog plan raises instead of guessing;
- an unreadable or unbuildable quote raises instead of falling back to the
  catalog role;
- a renewal is keyed to the buyer's existing profile, so a repeat payer cannot
  retarget the calendar filed under the first order.

Regression coverage: `backend/tests/test_provisioning_admin_regression.py`
and `backend/tests/test_support_agent.py`, including the unknown-plan refusal
and the renewal-retargeting case.

## 3. Seven sales/follow-up regressions

The seven failures from the interrupted checkpoint were:

1. `test_fresh_customer_signup_to_dashboard_and_isolation`
2. `test_visitor_to_delivered_lifecycle_web`
3. `test_throttling_prevents_repeated_runner_invocations`
4. `test_what_is_stored_is_what_the_buyer_read`
5. `test_a_valid_key_resolves_its_workspace`
6. `test_a_catalog_plan_provisions_the_sales_agent`
7. `test_verify_email_spa_route_serves_app_shell`

Corrections were fixture/route corrections against the intended security
behavior, not test weakening:

- fresh signup now verifies the sent code before login, matching the B.4
  activation gate;
- the lifecycle test injects its deterministic Paystack transport instead of
  reaching the live gateway;
- the rephrasing test uses a composed reply, not the canonical greeting;
- the widget fixture builds a paid order and active, verified buyer, which is
  the documented API-key anchor;
- the catalog test uses a real quote and adds an unknown-plan refusal;
- the SPA `/verify-email` route now serves the SPA shell instead of the legacy
  template.

The follow-up throttling test passes with the poller's monotonic throttle;
the sales/follow-up suite runs 70 passed together.

## 4. Baseline and pinned CI

- Local Stage C suite: the 13-file targeted set passes (2 skips for the
  opt-in live Paystack probes), including the seven, sales/follow-ups,
  provisioning, widget, rephrase, SPA and recovery tests.
- Pinned workflow: `.github/workflows/m01-stage-c-full-suite.yml`,
  Python 3.11.11, Ubuntu 22.04, pinned action SHAs.
- Remote CI run `50248441593` for commit `82b85c45f76971a36b2ed7f46ca1e19b83dfb96a`:
  **success**, job `Full Test Suite (Python 3.11.11)`, 2026-12-18T07:28:56Z.
- Run `50246048770` for `4dfe426c50ee611faabe3d0b3a02659fe6415d22` was also
  **success** before the follow-up clock fix.
- Run `50247120979` for the docs commit `c23380c` failed on
  `test_throttling_prevents_repeated_runner_invocations` (`0 == 1`). The cause
  was a `0.0` sentinel in `poller.py` that made the first run depend on
  `time.monotonic()` exceeding the interval; fixed in `82b85c4` by using
  `None` for "never checked". The full suite is green on that fix.
- Earlier runs `50224859043` and `50227406212` failed on the stale live-key
  tests and the three pre-fix cases; they were superseded by `4dfe426`.

## 5. Explicit exclusions and remaining gates

- No production deployment, live database mutation, credential rotation,
  account demotion or secret rotation was performed.
- Existing `is_admin=True` accounts remain privileged pending the separate
  `docs/NERA_M01_STAGE_C_EXISTING_PRIVILEGED_ACCOUNT_PLAN.md` approval and
  execution. The plan is prepared, not run.
- Live Paystack test-mode probes are skipped unless `PAYSTACK_LIVE_TEST_KEY`
  is set; they are not part of the pinned CI result.
- `main` remains at `ac78c87`. Stage C is not merged, so M1 remains blocked
  until M0.1 acceptance by the owner.

## 6. Stage C completion record — 2026-12-18

Evidence gathered after the resumed session. Unless stated otherwise, commands
ran in the `stage-c/seller-ownership` worktree at `395b5c5`.

- Targeted set (15 files: the seven regressions, sales/follow-ups, provisioning
  regression, support agent, widget, rephrase, SPA/email verification, both
  frontend baseline files, both offline payment audits, recovery):
  **273 collected, 271 passed, 2 skipped** (opt-in live Paystack probes),
  0 failed, roughly 7 minutes.
- The seven named regressions pass individually: 7/7.
- Seller/buyer ownership is covered by `test_provisioning_admin_regression.py`
  and `test_support_agent.py`, including the unknown-plan refusal and the
  renewal-retargeting case; both pass.
- Credential activation: `test_email_verification.py` and
  `test_auth_settings.py` pass (15 tests). Code review confirms a 15-minute code
  expiry, an atomic attempt claim and a single-use consume, and a login gate
  that rejects `EMAIL_UNVERIFIED`; TOTP has a separate path. Live mail delivery
  is not exercised (tests use the memory transport).
- Pinned CI: run `50248441593` for `82b85c4` (full suite, Python 3.11.11)
  **success**; run `50249267239` for `395b5c5` (docs-only) **success**.
  Run `50247120979` for `c23380c` failed on the clock-sentinel assertion
  (`0 == 1`); the cause was the `0.0` sentinel in `poller.py`, fixed in
  `82b85c4` by using `None` for "never checked".
- `render.yaml`/live drift is confirmed and documented, not changed: the live
  service is `ENVIRONMENT=staging` with external Supabase PostgreSQL, while
  `render.yaml` declares `ENVIRONMENT=production` and
  `DATABASE_URL=sqlite:///./nekosales.db`, and `healthCheckPath: /` serves the
  static SPA without a database check. A blueprint sync would overwrite the
  live Supabase URL with ephemeral SQLite, so it is left for an owner decision.
- Primary-branch divergence, preserved and not merged:
  `feat/organic-onboarding-email-verification` at `debaac4` is not a descendant
  of `ac78c87`, `fd3c942` or `b948a11`, and `280123f` is not on `main`. Its
  working tree has 9 modified files and 5 untracked reports; its frontend node
  suite passes 6/6, but 6 backend frontend-baseline assertions fail there
  because `/` and `/v2/...` return the SPA shell instead of the expected pages,
  while the same assertions pass on stage-c. That WIP is therefore not
  mergeable as-is: the route divergence and the missing security backports must
  be resolved by an explicit owner decision.
- No `token_version`/session-generation mechanism exists in the tree. The
  existing-privileged-account remediation remains plan-only
  (`ee35ae2`); no demotion, credential reset, token invalidation or deployment
  was performed.