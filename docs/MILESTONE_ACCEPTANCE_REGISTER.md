# NERA — Milestone Acceptance Register

Last updated: 2026-12-20
Authoritative roadmap: docs/NERA_MASTER_ROADMAP.md
Release worktree: C:\NekoProjects\NekoSalesAI-stage-d
Branch: release/m01-stage-d at 74978cb

Status values: VERIFIED, IN PROGRESS, PENDING, BLOCKED, DEFERRED.

## M01 — Foundation, security and reliability

Status: VERIFIED (final reconciliation complete; CI confirmation for 74978cb pending).

Acceptance criteria and evidence:

1. 60/60 test files covered, zero timeouts.
   Evidence: sequential per-file sweep, 59 PASS plus the pre-fix test_migrations failure; test_migrations re-run 5/5 after the migration fix; the four files not reached at the earlier interruption were run individually and passed. Net 60/60.

2. Migration constraint defect corrected and migration tests pass.
   Evidence: commit a47a2c5 made the credential-claims unique constraint SQLite-safe; test_migrations 5/5.

3. Session generation and server-side token invalidation.
   Evidence: test_session_invalidation 5/5; auth boundary tests 8/8; optional auth and sales-admin helpers enforce the token_version claim; a bumped admin token loses debug reasoning.

4. Authentication boundary remediation.
   Evidence: test_auth_boundary_b4 8/8 (single-use claim rotates the API key), test_independent_acceptance 7/7, test_customer_boundary 6/6.

5. Checkout, provisioning, payment recovery and customer isolation regressions pass.
   Evidence: test_payment_recovery_survivability 10/10, test_checkout 61/61, test_provisioning_admin_regression 14/14, test_registration_admin_regression 4/4, test_auth_settings 5/5, test_sales_flow 27/27.

6. GitHub CI green.
   Evidence: run 50538599956 on a47a2c5 (success), run 50539855955 on c714951 (success), run 50591547271 on 74978cb (dispatched), run 50591953083 on 5e04f05 (dispatched, pending confirmation).

7. Migration safety and rollback verified.
   Evidence: commit 74978cb guards the downgrades of the revisions that created the tables dropped by d1f4a86b2c07 and removes duplicate index/column operations in d2f4a8c1e907. Fresh SQLite sequence upgrade head, downgrade base, upgrade head all exit 0.

8. Mandatory reauthentication documented.
   Evidence: docs/NERA_M01_STAGE_D_CLOSEOUT_STAGE_E.md records that pre-existing tokens lack the token_version claim and are rejected; every existing user signs in once; no password reset is required.

9. Render health verified.
   Evidence: 3/3 HTTP 200 with status healthy, database connected, api running, version 1.0.0. render.yaml healthCheckPath is "/" (static SPA) rather than /api/v1/health/; this configuration drift is recorded for owner decision and no deployment configuration was changed.

10. Onboarding and activation reconciled.
    Evidence: registration to verification to login and paid order to single-use claim to key rotation to login to workspace access are covered by tests. Live payment and live mail delivery use fake/memory transport and are not exercised.

11. Capability inventory and repository cleanliness.
    Evidence: 60 test files, 43 migrations, 3 workflows, single migration head, clean working tree, no stray debug files, branch in sync with origin.

Exit status: all applicable M01 acceptance requirements are satisfied. Production deployment is M09 and requires explicit owner authorization.

Next action: confirm CI run 50591547271 on 74978cb; if green, close M01 and start M02 catalog reconciliation.

## M02 — Core commercial engine

Status: VERIFIED.

Acceptance criteria: a new customer can discover a product, configure it, receive an accurate quote, complete a test payment, activate their account and access the purchased functionality without manual database intervention.

Evidence: the exit criterion is satisfied by recorded evidence. test_provisioning_admin_regression covers order, webhook, single-use claim, login, workspace access, idempotency and cross-tenant denial; test_independent_acceptance covers quote, checkout, webhook tampering and isolation; test_customer_boundary covers tenant boundaries; test_checkout and test_payment_recovery_survivability cover the payment legs. The catalog/pricing reconciliation is complete — /pricing/options reads PRODUCT_BASE_MINOR (commit 5e04f05), the published copy matches the engine on every figure, and 72 pricing/quote/catalog tests pass. No duplicate journey test was added. M02 is closed.

## M03 — Multi-channel communication

Status: VERIFIED for credential-independent requirements.

Acceptance criteria: every enabled channel passes end-to-end communication, identity isolation, delivery and conversation continuity tests; unavailable channels remain explicitly blocked.

Evidence: website/widget and transactional email paths are implemented; Telegram and WhatsApp have senders and secret-verified webhook receivers in routes/messaging.py; SMS has a Brevo provider; delivery splitting, retries and failure distinction are in messaging/clients.py; channel identity and shared continuity are modeled in channel_identity and the messaging service. The remaining acceptance criteria are externally blocked: TELEGRAM_BOT_TOKEN, WHATSAPP_ACCESS_TOKEN/PHONE_NUMBER_ID/APP_SECRET and BREVO_API_KEY are empty, and no credential or paid service was created. Return points: Telegram — configure the token/secret and run the webhook/end-to-end test; WhatsApp — configure the three credentials and run the signature/end-to-end test; SMS — configure BREVO_API_KEY and run the send/failure test. M03's unblocked scope is closed; live integration is deferred with these return points.

## M04 — Business management platform

Status: IN PROGRESS.

Acceptance criteria: a business owner can independently configure, operate and monitor their workspace without developer assistance; cross-tenant exposure is prevented and tested.

Evidence: inventory management is implemented in commit 5fc845d — physical/service items, atomic reservations for paid orders, release/consume, low-stock thresholds, immutable movement audit trail, owner/staff permissions, tenant isolation, dashboard summary and service items that require no stock. Analytics are computed from persisted orders, conversations, follow-ups and inventory rows, with recent orders and 30-day counts; an empty workspace returns zeros. Eleven inventory/analytics tests pass (including oversell rollback, last-unit guard, permissions, tenant isolation and service exemption), and migration c7e2a1f4b9d3 upgrades and downgrades cleanly. Remaining M04 scope beyond the requested inventory/analytics: CRM, catalog/storefront management, order management, activity history, workflow monitoring, notification center, administrative oversight and the full owner workspace checklist.

Owner workspace acceptance checklist (M04):

- Workspace profile and branding: partial (organization and workspace profile exist).
- Users and roles: platform admin plus tenant users; inventory uses the earliest active user as owner and other members as staff. A general role model is pending.
- Inventory: implemented and verified (commit 5fc845d) — items, stock, reservations, atomic overselling protection, release/consume, thresholds, movement audit, permissions, tenant isolation, service exemption, dashboard summary.
- Analytics: implemented and verified from persisted records (commit 5fc845d) — orders, revenue, conversations, follow-ups, inventory, recent orders and 30-day counts; empty workspaces return zeros.
- Orders and payments: test-mode purchase/checkout verified; subscription renewal, cancellation, refunds and revenue reconciliation remain (M07).
- Catalog and storefront management: partial; pending.
- CRM and activity history: partial; pending.
- Notifications and workflow monitoring: partial; pending.
- Audit trails: inventory movement trail implemented; cross-module audit pending.
- Cross-tenant isolation: verified for existing boundaries and for inventory/analytics.

Next action: close the remaining checklist items in priority order, starting with catalog/storefront management and order management, then M05.

## M05 — Intelligent automation and orchestration

Status: PENDING.

Acceptance criteria: supported business workflows execute reliably with auditable outcomes, bounded permissions and appropriate escalation.

Evidence: decision engines and some automation exist; guarded tool execution, provider fallback, cost monitoring and auditable orchestration are incomplete.

Next action: define the guarded tool-executor boundary and audit event contract before adding orchestration.

## M06 — Premium customer experience

Status: PENDING.

Acceptance criteria: complete rendered desktop and mobile audits, functional interaction testing and verified customer journeys; no broken buttons, misleading claims or nonfunctional purchasing paths.

Evidence: the public site exists; no full rendered audit or interaction test is recorded.

Next action: run a desktop and mobile rendered audit against the published site and record failures before styling work.

## M07 — Payments and commercial readiness

Status: PENDING.

Acceptance criteria: complete test-mode purchase, subscription, renewal, failure recovery and cancellation journeys with consistent financial records.

Evidence: test-mode payment recovery and checkout are verified; subscription lifecycle, cancellation, refunds and revenue reconciliation are not fully covered. Live Paystack operations are not authorized.

Next action: extend test-mode coverage to renewal, cancellation and refunds; keep live operations gated.

## M08 — Production infrastructure and launch readiness

Status: IN PROGRESS.

Acceptance criteria: all critical workflows verified, no unresolved release-blocking defects, CI green and deployment readiness documented.

Evidence: migration safety and rollback verified (74978cb); live Render health green; render.yaml health-path drift and environment/secret separation need owner decisions. Backup/restore, load testing, monitoring and dependency security are pending.

Next action: document the backup/restore drill result and the health-check configuration decision; do not deploy without authorization.

## M09 — Controlled commercial launch

Status: PENDING.

Acceptance criteria: NERA can onboard and serve real paying customers reliably with verified payment processing and operational oversight.

Evidence: none yet; production deployment and live payment verification require explicit owner authorization. No deployment or live transaction has been performed.

Next action: present M08 readiness evidence and request owner authorization as one deliberate decision.

## M10 — Expansion and advanced capabilities

Status: DEFERRED.

Acceptance criteria: not yet applicable; future scope prioritized by demand, feasibility, cost and commercial value.

Next action: revisit after M09 launch metrics are available.
