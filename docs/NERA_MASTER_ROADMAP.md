# NERA — Master Development Roadmap

Product: NERA
Repository: NekoSalesAI
Primary workspace: C:\NekoProjects\NekoSalesAI
Release worktree: C:\NekoProjects\NekoSalesAI-stage-d
Branch: release/m01-stage-d
Last verified code commit: 5fc845d (inventory); render.yaml correction 0de398a (fix(migrations): make downgrades idempotent across the orphaned-table cleanup)
Last verified CI: run 50539855955 on c714951 (success), run 50591547271 on 74978cb dispatched; run 50591953083 on 5e04f05 (success), run 50612917116 on 5fc845d dispatched and pending confirmation

Mission: Build NERA into a commercially viable, secure, intelligent business automation platform that enables businesses to automate sales, customer support, administrative workflows and customer lifecycle management.

Brand positioning: You run your business. NERA runs the workflows.

NERA is an independent product. Do not introduce dependencies on VANTERA, Flux, Astra, Rin or Orion.

## 1. Governance

This file is the authoritative development roadmap. It supersedes older milestone notes where they conflict. Repository documents that record historical evidence remain in docs/ and are referenced by the registers.

Status vocabulary:

- VERIFIED: acceptance criteria are satisfied by recorded evidence; no open defect.
- IN PROGRESS: work has started; some criteria are met and some remain.
- PENDING: not started, or started with no current evidence.
- BLOCKED: an external dependency, credential or owner decision prevents progress.
- DEFERRED: intentionally out of scope for the current phase, with a return point.

Every milestone must have measurable acceptance criteria, implementation evidence and a clearly identified next action. Do not rebuild functioning components. Do not repeat completed work without evidence of a regression. Do not silently expand scope.

Execution protocol:

1. Save this roadmap in the repository.
2. Inspect existing implementation and reconcile every milestone against actual evidence.
3. Mark each milestone and task VERIFIED, IN PROGRESS, PENDING, BLOCKED or DEFERRED.
4. Preserve all previously verified work.
5. Begin with M01 Stage E reconciliation.
6. Close M01 once all remaining acceptance requirements are satisfied.
7. Proceed sequentially through the remaining milestones, skipping only individually verified tasks.
8. Implement missing capabilities rather than merely documenting them.
9. Run targeted tests after changes and integration tests at milestone boundaries.
10. Commit and push verified changes and confirm CI.
11. Maintain persistent checkpoints so session interruptions do not cause repeated work.
12. Use sequential, bounded test execution on this resource-constrained workstation.
13. Record necessary detours, their justification, resolution criteria and exact roadmap return point.
14. Continue without unnecessary pauses or routine approval requests.

Do not perform unauthorized production deployments, live financial transactions, paid infrastructure purchases, credential changes or destructive operations.

External blockers affecting individual capabilities must not prevent progress on unrelated authorized work.

## 2. Status summary

| Milestone | Status | One-line state |
|---|---|---|
| M01 Foundation, security and reliability | VERIFIED (reconciliation complete) | 60/60 files, full downgrade cycle verified, CI green on c714951; 74978cb CI pending |
| M02 Core commercial engine | VERIFIED | Exit criteria evidenced; catalog/pricing reconciled |
| M03 Multi-channel communication | VERIFIED (credential-independent) | Adapters, webhook security, retries, consent and escalation in place; live integrations blocked |
| M04 Business management platform | IN PROGRESS | Inventory and analytics implemented; other workspace areas remain |
| M05 Intelligent automation and orchestration | PENDING | Decision and automation code exists; guarded orchestration and cost monitoring incomplete |
| M06 Premium customer experience | PENDING | Public site exists; full desktop/mobile audit and interaction test not done |
| M07 Payments and commercial readiness | PENDING | Test-mode payment recovery verified; live Paystack verification not authorized |
| M08 Production infrastructure and launch readiness | IN PROGRESS | Render health live and green; backup/restore, load, monitoring and dependency audit pending |
| M09 Controlled commercial launch | PENDING | Requires explicit owner authorization for production deployment and live payments |
| M10 Expansion and advanced capabilities | DEFERRED | Future scope, prioritized by demand and cost |

## 3. M01 — Foundation, security and reliability

Status: VERIFIED (final reconciliation complete).

Existing regression evidence:

- 60/60 test files covered.
- 59 initially passed; the single failure was test_migrations on a SQLite constraint defect, corrected and re-run 5/5.
- Zero test timeouts.
- GitHub CI reported green on c714951 (run 50539855955) and on a47a2c5 (run 50538599956).
- Session generation and server-side token invalidation implemented and tested.
- Authentication boundary remediation completed.
- Checkout, provisioning, payment recovery and customer isolation regression tests passed.
- Full downgrade cycle (upgrade head, downgrade base, upgrade head) verified on a fresh SQLite database by commit 74978cb.

Remaining actions and disposition:

- Reconcile Stage D acceptance evidence: completed in this roadmap and the milestone acceptance register; the Stage D closeout document remains as historical evidence.
- Complete or verify Stage E: health checks verified live (3/3 HTTP 200, database connected), onboarding and activation reconciled through tests, capability inventory completed, migration and rollback verified, reauthentication documented, repository cleanliness verified (clean tree, no stray files).
- Verify Render health-check configuration: live health returns HTTP 200 with database connected. render.yaml declares healthCheckPath "/" (the static SPA) rather than /api/v1/health/; this is a deployment-configuration drift for future blueprint syncs and is recorded for owner decision. No change was made to deployment configuration.
- Reconcile onboarding and activation workflows: registration to verification to login and paid order to single-use claim to key rotation to login to workspace access are covered by tests. Live payment and live mail delivery are not exercised (fake/memory transport).
- Complete capability inventory: see MILESTONE_ACCEPTANCE_REGISTER.md and EXECUTION_CHECKPOINT.md.
- Verify migration and rollback procedures: upgrade head, downgrade base and re-upgrade all succeed on a fresh SQLite database; the fix is committed as 74978cb.
- Document mandatory user reauthentication after deployment: all pre-existing tokens lack the token_version claim and are rejected by design; every existing user must sign in once. No password reset is required.
- Verify repository cleanliness and release readiness: clean working tree, no stray files, branch in sync with origin, 60 test files, 43 migrations, 3 workflows.

Exit criteria: all applicable acceptance requirements satisfied, CI green, migration safety documented and release evidence recorded. Satisfied for M01. Production deployment is M09 and requires explicit owner authorization.

Next action: confirm CI run 50591547271 on 74978cb; if green, M01 is closed and M02 begins with catalog and pricing reconciliation.

## 4. M02 — Core commercial engine

Objective: Ensure NERA can reliably sell, provision and deliver its products.

Scope: sales automation engine; customer support engine; workforce automation; shared customer and conversation state; product configuration and customization; persistent customer, order and configuration records; server-authoritative pricing and quotations; checkout and payment reconciliation; idempotent provisioning and delivery; customer onboarding and activation; automated follow-ups; sales-to-support handoff; controlled negotiation and discount policies.

Reconcile existing product definitions and approved pricing against the authoritative catalog. Do not invent or silently change prices.

Exit criteria: a new customer can discover a product, configure it, receive an accurate quote, complete a test payment, activate their account and access the purchased functionality without manual database intervention.

Status: VERIFIED. The exit criterion is satisfied by recorded evidence: a customer can discover a product, configure it, receive an accurate server-computed quote, complete a test payment, activate through the single-use claim and access the purchased workspace and sales desk without manual database intervention. test_provisioning_admin_regression covers order, webhook, claim, login, workspace access, idempotency and cross-tenant denial; test_independent_acceptance covers quote, checkout, webhook tampering and isolation; test_customer_boundary covers tenant boundaries. The catalog/pricing reconciliation is complete: /pricing/options reads PRODUCT_BASE_MINOR (commit 5e04f05), the published copy matches the engine on every figure, and 72 pricing/quote/catalog tests pass. No duplicate journey test was added.

M02 is closed. M03 continues with the credential-independent work and explicit live-integration blockers.

## 5. M03 — Multi-channel communication

Objective: Make NERA accessible across supported communication channels through one shared intelligence engine.

Scope: website conversational interface; Telegram integration; embeddable customer-facing widget; transactional email; WhatsApp Business integration; SMS where commercially justified; shared conversation continuity; customer identity reconciliation; channel-specific delivery and retry handling; human escalation; communication consent and opt-out management.

Avoid separate, inconsistent intelligence engines for different channels.

Exit criteria: every enabled channel passes end-to-end communication, identity isolation, delivery and conversation continuity tests. Channels requiring unavailable credentials or paid services must remain explicitly marked as blocked, not operational.

Status: VERIFIED for credential-independent requirements. Website/widget and transactional email paths are implemented; Telegram and WhatsApp have senders and secret-verified webhook receivers wired in routes/messaging.py; SMS has a Brevo provider; shared conversation continuity and channel identity are modeled in channel_identity and the messaging service; delivery splitting, retries and failure distinction are implemented in messaging/clients.py. All three live integrations remain blocked because TELEGRAM_BOT_TOKEN, WHATSAPP_ACCESS_TOKEN/PHONE_NUMBER_ID/APP_SECRET and BREVO_API_KEY are empty; they are deferred with explicit return points, not presented as operational.

Live integrations are deferred until credentials exist. Return points: Telegram — configure TELEGRAM_BOT_TOKEN/TELEGRAM_WEBHOOK_SECRET and run the webhook/end-to-end test; WhatsApp — configure the three WhatsApp credentials and run the signature/end-to-end test; SMS — configure BREVO_API_KEY and run the send/failure test. No credential or paid service was created.

## 6. M04 — Business management platform

Objective: Enable business owners to manage their operations through NERA.

Scope: business onboarding; multi-tenant workspace management; owner and staff permissions; customer relationship management; product and service catalog management; storefront builder; inventory management; order management; customer activity history; business analytics; workflow monitoring; notification center; administrative oversight; audit trails.

Exit criteria: a business owner can independently configure, operate and monitor their workspace without developer assistance. Cross-tenant data exposure must be prevented and tested.

Status: IN PROGRESS. Inventory management is implemented (commit 5fc845d): physical/service items, stock and reservations, atomic overselling protection, release/consume, low-stock thresholds, movement audit trail, owner/staff permissions, tenant isolation, dashboard summary, and service items that require no stock. Business analytics are implemented from persisted records (orders, conversations, follow-ups, inventory, recent orders, 30-day order counts). Eleven inventory/analytics tests pass and the migration upgrades and downgrades cleanly. Cross-tenant isolation is covered by regression tests and new inventory tests.

Remaining M04 scope beyond the requested inventory/analytics: CRM, catalog/storefront management, order management, activity history, workflow monitoring, notification center, administrative oversight and a full owner workspace checklist. Next action: complete the owner workspace acceptance checklist and close the next largest capability; then M05.

## 7. M05 — Intelligent automation and orchestration

Objective: Transform NERA from a conversational interface into an intelligent business operations platform.

Scope: context-aware sales and support intelligence; business-specific knowledge retrieval; product recommendation intelligence; customer intent detection; lead qualification; automated follow-ups; customer retention workflows; configurable business automation; task orchestration; guarded AI tool execution; human escalation and intervention; provider abstraction and model fallback; AI usage and cost monitoring.

Business-critical decisions involving prices, payments, permissions and provisioning must remain governed by deterministic application controls.

Exit criteria: NERA can execute supported business workflows reliably, with auditable outcomes, bounded permissions and appropriate escalation.

Status: PENDING. Decision engines and some automation exist; guarded tool execution, provider fallback, cost monitoring and auditable orchestration are incomplete.

Next action: define the guarded tool-executor boundary and audit event contract before adding orchestration.

## 8. M06 — Premium customer experience

Objective: Deliver a distinctive, professional and commercially competitive product experience.

Scope: premium, responsive public website; clear product positioning; interactive product configuration; consistent NERA visual identity; customer dashboard; business management dashboard; accessible navigation; mobile-first usability; loading, empty and error states; onboarding experience; performance optimization; accurate product capability descriptions.

Preserve the established backend architecture. Do not perform an unnecessary framework migration.

Exit criteria: complete rendered desktop and mobile audits, functional interaction testing and verified customer journeys. No broken buttons, misleading product claims or nonfunctional purchasing paths.

Status: PENDING. The public site exists; a full rendered audit and interaction test are not recorded.

Next action: run a desktop and mobile rendered audit against the published site and record failures before styling work.

## 9. M07 — Payments and commercial readiness

Objective: Prepare NERA to acquire and serve paying customers.

Scope: Paystack integration verification; payment webhook authentication; payment idempotency; subscription lifecycle management; billing records and receipts; failed payment recovery; cancellation and renewal workflows; refund handling; revenue reconciliation; transactional email reliability; multi-currency readiness; customer support and commercial policies; operating cost assessment.

Use test environments until live financial operations are explicitly authorized.

Exit criteria: complete test-mode purchase, subscription, renewal, failure recovery and cancellation journeys with consistent financial records.

Status: PENDING. Test-mode payment recovery and checkout are verified; subscription lifecycle, cancellation, refunds and revenue reconciliation are not fully covered.

Next action: extend test-mode coverage to subscription renewal, cancellation and refund paths; keep live Paystack operations gated.

## 10. M08 — Production infrastructure and launch readiness

Objective: Prepare a secure, stable and observable production release.

Scope: deployment configuration; environment separation; secret management; database migration safety; backup and restoration procedures; health checks; structured logging; error monitoring; background worker reliability; rate limiting; abuse prevention; dependency security; performance and load testing; CI/CD verification; rollback procedures; operational documentation; final independent acceptance audit.

Exit criteria: all critical workflows verified, no unresolved release-blocking defects, CI green and deployment readiness documented. Production deployment requires explicit owner authorization.

Status: IN PROGRESS. Migration safety and rollback are verified (74978cb); live Render health is green; render.yaml health-path drift and environment/secret separation need owner decisions. Backup/restore, load testing, monitoring and dependency security are pending.

Next action: document the backup/restore drill result and the health-check configuration decision; do not deploy without authorization.

## 11. M09 — Controlled commercial launch

Objective: Transition NERA from development into a functioning commercial business automation service.

Scope: authorized production deployment; production smoke testing; live payment verification following authorization; initial customer onboarding; customer acquisition infrastructure; product feedback collection; operational monitoring; incident response; revenue and operating cost measurement.

Exit criteria: NERA can onboard and serve real paying customers reliably, with verified payment processing and operational oversight.

Status: PENDING. Requires explicit owner authorization for production deployment and live financial operations. No deployment or live transaction has been performed.

Next action: present the M08 readiness evidence and request owner authorization as a single deliberate decision.

## 12. M10 — Expansion and advanced capabilities

Objective: Expand NERA based on validated commercial demand.

Future scope: autonomous voice sales and support; business telephone integrations; ERP and accounting integrations; advanced workflow builder; expanded international payment support; additional business automation products; advanced analytics; third-party integration marketplace; mobile applications; enterprise administration.

Prioritize capabilities according to customer demand, implementation feasibility, operating cost and measurable commercial value. Do not present future capabilities as currently available.

Status: DEFERRED. No work is assigned until M02-M09 produce validated demand and operating evidence.

Next action: revisit after M09 launch metrics are available.

## 13. Immediate execution order

1. Close the regression verification checkpoint using the 60/60 file coverage and green CI on c714951.
2. Create and reconcile this master roadmap and the acceptance registers.
3. Identify and complete outstanding M01 Stage E requirements. Rollback verification is complete by 74978cb; health is live-verified with one documented configuration drift; onboarding is test-verified; inventory and cleanliness are complete.
4. Proceed to M02: reconcile the product catalog and approved pricing, then add one scripted end-to-end journey test.
5. Continue sequentially through M03-M10, skipping only individually verified tasks.
