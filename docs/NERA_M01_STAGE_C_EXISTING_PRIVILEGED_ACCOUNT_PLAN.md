# M0.1 Stage C — Existing Privileged Account Remediation and Session Invalidation Plan

Status: **prepared for owner approval. No live account demotion, credential rotation, token invalidation, database mutation or production deployment has been performed.**

Scope: accounts that were privileged before the B.2/B.4 registration and provisioning fixes. The accepted release `ac78c87cba42e71572fbd2fbe0a2da00edcd6a76` prevents new rows from becoming `is_admin=True` and restores secure buyer activation, but it does not retroactively demote existing rows. Existing `is_admin=True` accounts therefore remain privileged until this separate remediation is authorized and executed.

## 1. Why this is separate

- `get_current_user` loads the user from the database on every request, so `is_admin` and `organization_id` are database-backed. Demotion takes effect on the next request even if an old token is presented.
- JWTs contain only `sub` and `exp`; there is no `jti`, token version, issuer/audience or revocation list. Tokens last 60 minutes.
- Password change/reset does not invalidate an existing JWT. A demoted or compromised account's old token remains valid until expiry unless the account is invalidated at the token/session layer.
- Global `SECRET_KEY` rotation invalidates every user and is reserved for a justified emergency compromise of the signing key, not routine account cleanup.

## 2. Read-only inventory (no execution in this plan)

The inventory must be read-only and must not print credentials, password hashes, tokens or full email lists in shared logs. Recommended classifications:

1. **Platform administrators** — legitimate staff/owner accounts with a documented platform role. Preserve, but review last login, active sessions and whether MFA/forced re-authentication is appropriate.
2. **Tenant administrators** — `is_admin=True` users who are admins of a customer organization. Classify by whether the account was created through the secured registration/provisioning path, whether email is verified, whether the password is temporary, and whether the account is active.
3. **Provisioning-created buyer administrators** — any pre-fix buyer user created with `is_admin=True` by the old provisioning path. These are the highest-priority demotion candidates unless a verified business need for admin rights exists.
4. **Unverified, inactive or temporary-password accounts** — treat as unprivileged for classification; do not grant admin authority.
5. **Unknown/ambiguous** — quarantine for manual review; do not infer ownership or privilege from ambiguous data.

A safe inventory query should return counts and non-identifying classification buckets first, then a limited per-account review only for accounts the owner approves. Preserve an audit trail of the inventory output and the approval.

## 3. Remediation options

Preferred: per-account token invalidation/version bump.

- Add a `token_version` (or equivalent session-generation) column to the user record.
- Include the version in the access token and compare it in `get_current_user`.
- On demotion or credential compromise, increment that account's version; all previously issued tokens for that account fail with 401/403 and the user must re-authenticate.
- Keep the database demotion so admin authority is removed immediately even before tokens expire.

Fallback if a schema/token change is not authorized in the same window: demote in the database and rely on the next request for authority removal; accept that existing tokens remain valid up to 60 minutes. Document that residual window and do not describe the account as fully signed-out.

Emergency only: global `SECRET_KEY` rotation, which signs out every user. Use only if the signing key itself is suspect or the owner explicitly accepts a global logout. Rotate any Render/GitHub privileged tokens under separate authorization.

Credential reset: force a password reset/verification when credential compromise is suspected or the account is unverified. A reset alone is not session revocation; pair it with the token invalidation above.

## 4. Execution sequence (only after owner approval)

1. Confirm scope, preserve legitimate platform administrators, and freeze the account list with an owner sign-off.
2. Take a database backup/point-in-time recovery check and a maintenance window if any table lock or write is involved.
3. Apply a reviewed migration/script in a dedicated branch, with the token-version mechanism if used.
4. Run CI on the branch, including the B.4 security selection and a new regression test that an old token is rejected after invalidation.
5. Execute per-account batches, starting with the highest-risk unverified/provisioning-created buyer admins.
6. After each batch, capture a pre-existing token for one account and verify it is rejected after demotion/invalidation; verify the account cannot perform admin actions.
7. Record counts, approvals, timestamps, verification results and any rollbacks.
8. Monitor authentication failures, support tickets and admin actions; complete the rollout and close with an evidence record.

Rollback: restore the pre-change user rows from the verified backup and re-issue credentials/sessions as needed. Do not restore `is_admin=True` without a separate approval and justification.

## 5. Explicitly not performed

No live inventory query result, demotion, token invalidation, password reset, secret rotation or production deployment has been executed under this plan. Existing-account remediation remains separately gated. The B.4 security tests and all 48 release security tests must remain passing; do not weaken or skip a security test to obtain green.

## 6. Authorization

This plan requires explicit owner authorization for: live read-only inventory if desired, schema/token changes, database writes, credential resets, and any production deployment. Stage C implementation and CI on the dedicated branch do not include these actions.
