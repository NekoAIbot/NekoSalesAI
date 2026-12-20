# NERA — Future Work Register

Last updated: 2026-12-20

This register records work that is not currently assigned or is intentionally deferred. Each item states its rationale, priority and the exact roadmap return point. Nothing here may be presented as currently available.

| ID | Item | Rationale | Priority | Return point |
|---|---|---|---|---|
| F01 | Authoritative product catalog and approved pricing reconciliation | M02 requires accurate quotes without invented or changed prices | High | M02 first task |
| F02 | Scripted end-to-end customer journey test (discover, configure, quote, test payment, activate, access) | Proves the M02 exit criterion in one run | High | M02 after F01 |
| F03 | Subscription renewal, cancellation and refund test-mode coverage | M07 requires complete commercial lifecycle coverage | Medium | M07 |
| F04 | Inventory management and business analytics | M04 owner independence requires them | Medium | M04 |
| F05 | Guarded AI tool executor and audit event contract | M05 requires bounded permissions and auditable outcomes | High | M05 |
| F06 | Provider abstraction, model fallback and AI cost monitoring | M05 reliability and cost control | Medium | M05 |
| F07 | Desktop/mobile rendered audit and interaction test | M06 acceptance evidence | Medium | M06 |
| F08 | Backup and restoration drill | M08 operational readiness | High | M08 |
| F09 | Performance/load testing and dependency security audit | M08 readiness | Medium | M08 |
| F10 | Structured logging, error monitoring and worker reliability | M08 observability | Medium | M08 |
| F11 | render.yaml healthCheckPath correction (/api/v1/health/ instead of "/") | Current blueprint checks the SPA instead of the API health endpoint; deployment config change requiring owner approval | Low | M08, with owner decision |
| F12 | Production deployment and live payment verification | M09 requires explicit owner authorization | Critical, gated | M09 |
| F13 | Telegram, WhatsApp and SMS live integration | M03 channels requiring credentials or paid services; adapters and webhook security already exist | Deferred until credentials/commercial decision; return points: Telegram token+secret and webhook/end-to-end test; WhatsApp three credentials and signature/end-to-end test; SMS BREVO_API_KEY and send/failure test | M03 live integration |
| F14 | ERP/accounting integrations, voice, mobile app, enterprise administration | M10 future scope | Deferred | M10 |

Rules:

- Do not implement a deferred item merely because it is listed.
- A blocked channel must remain marked blocked with its reason until credentials or a paid-service decision exist.
- Live financial operations require explicit owner authorization and must not be performed as part of routine development.
