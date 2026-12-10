# Traceability

Every requirement ID in the specification maps to the code that implements it and the test
that proves it (spec section 0, item 1), or to "not implemented" with a reason. Test files are
under `tests/`; `::name` is a test function.

## Requirements

| ID | Requirement | Code | Tests |
|---|---|---|---|
| AUTH-F1 | Registration with email or phone | `app/modules/identity/service.py` `register`, `router.py` `POST /auth/register` | `integration/test_identity_auth.py` (registration section), `test_identity_edge_cases.py::test_racing_registration_with_the_same_email_is_a_conflict_not_a_crash` |
| AUTH-F2 | OTP phone verification | `service.py` `request_phone_otp`, `verify_phone_otp` | `integration/test_identity_otp_and_reset.py` (AUTH-F2 section) |
| AUTH-F3 | Login and logout (logout revokes the refresh token) | `service.py` `login`, `logout` | `test_identity_auth.py` (login and logout sections) |
| AUTH-F4 | JWT access + rotating refresh token, reuse detection | `app/core/auth.py`, `service.py` `refresh`, `_revoke_token_family` | `test_identity_auth.py` (access tokens, refresh sections), `unit/test_auth_and_clock.py` |
| AUTH-F5 | Password reset, single-use and expiring | `service.py` `request_password_reset`, `reset_password` | `test_identity_otp_and_reset.py` (AUTH-F5 section) |
| AUTH-F6 | Profile management; contact change re-triggers verification | `service.py` `get_user`, `update_me` | `integration/test_identity_profile_and_admin.py` (AUTH-F6 section) |
| AUTH-F7 | Role-based permissions in one dependency layer (matrix 3.2) | `app/core/auth.py` `ROLE_CAPABILITIES`, `app/core/deps.py` `require` | `integration/test_rbac_matrix.py::test_permission_matrix_cell_AUTH_F7` (all 32 cells) |
| AUTH-F8 | Suspension by admin, self-deactivation | `service.py` `suspend_user`, `reactivate_user`, `deactivate_me` | `test_identity_profile_and_admin.py` (AUTH-F8 sections) |
| AUTH-R1 | A user can be both Driver and Host | `app/core/auth.py` `Principal.can` (union of roles) | `test_rbac_matrix.py::test_several_roles_grant_the_union_AUTH_R1`, `test_identity_auth.py::test_a_user_can_be_both_driver_and_host_AUTH_R1` |
| AUTH-R2 | Suspended user is blocked: no login, no refresh, existing tokens rejected | `service.py` `load_principal`, `login`, `refresh` | `test_identity_auth.py::test_suspended_user_cannot_log_in_AUTH_R2`, `::test_existing_access_token_stops_working_once_the_user_is_suspended_AUTH_R2`, `::test_suspended_user_cannot_refresh_AUTH_R2`, `test_rbac_matrix.py::test_suspended_user_is_blocked_whatever_their_roles_AUTH_R2` |
| AUTH-R3 | Sensitive changes need a session and the current password | `service.py` `_check_current_password` | `test_identity_profile_and_admin.py::test_sensitive_changes_need_the_current_password_AUTH_R3`, `::test_user_can_deactivate_their_own_account_with_their_password` |
| AUTH-R4 | Administrative actions are audited | `service.py` `suspend_user`, `reactivate_user` via `app/core/audit.py` | `test_identity_profile_and_admin.py::test_admin_suspension_is_audited_with_before_and_after_AUTH_R4`, `::test_admin_reactivation_is_audited_AUTH_R4` |
| ADMIN-R1 | Audit log with before/after (infrastructure; the admin endpoints come in later gates) | `app/core/audit.py`, migration `0002` trigger | `integration/test_audit_log.py::test_audit_logs_are_append_only_ADMIN_R1` |

Not implemented in Gate 1, by design: the risk flag raised on refresh-token reuse (the event is
published; the Risk module consumes it in Gate 8), email verification (no endpoint in the
spec), and `platform_config` (later gate). Module requirements `HOST-*` onward start in Gate 2.

## Cross-cutting items

| Spec item | Code | Tests |
|---|---|---|
| 6.2 Module boundary rules 1-2 | `pyproject.toml` `[tool.importlinter]`, `tests/architecture/contracts.py` | `architecture/test_boundaries.py` |
| 6.2 rule 3: services contain no HTTP concepts | `pyproject.toml` (forbidden contract) | `architecture/test_boundaries.py::test_no_http_contract_catches_a_service_importing_fastapi` |
| 6.2 rule 4: providers behind interfaces | `app/core/messaging.py` | `integration/test_messaging.py` |
| 6.4 Outbox, worker with SKIP LOCKED, retries | `app/core/outbox.py`, `app/worker.py` | `integration/test_outbox.py`, `integration/test_worker.py` |
| 6.4 Audit rows with actor, before/after, request id, IP | `app/core/audit.py` | `integration/test_audit_log.py` |
| 6.4 One clock for tests to freeze | `app/core/clock.py` | `unit/test_auth_and_clock.py` |
| 6.4 Request IDs | `app/core/request_context.py` | `integration/test_request_context.py` |
| 6.4 / 14.2 Error envelope | `app/core/errors.py`, `app/core/request_context.py` | `integration/test_errors.py` |
| 7.2 Append-only tables (`forbid_mutation`) | `alembic/versions/0002_identity_audit_outbox.py` | `integration/test_audit_log.py::test_audit_logs_are_append_only_ADMIN_R1` |
| 13 / 16.3 Rate limiting, Redis fallback | `app/core/rate_limit.py`, limits in `identity/router.py` | `integration/test_rate_limit.py`, `test_identity_otp_and_reset.py::test_otp_requests_are_rate_limited` |
| 14.3 `/healthz`, `/readyz`, `/metrics` | `app/core/health.py`, `app/core/metrics.py` | `integration/test_health.py` |
| 13 `/readyz` reports Redis as degraded, not down | `app/core/health.py`, `app/core/redis.py` | `test_health.py::test_readyz_reports_redis_degraded_not_down_when_unreachable` |
| 15.1 Static frontend at `/`, CSP | `app/main.py`, `app/core/security_headers.py` | `integration/test_frontend_and_headers.py` |
| 16.3 Secure headers | `app/core/security_headers.py` | `integration/test_frontend_and_headers.py` |
| 16.3 Unknown fields rejected on write models | `app/modules/identity/schemas.py` | `test_identity_auth.py::test_register_rejects_invalid_input[unknown-field]`, `test_identity_profile_and_admin.py::test_profile_updates_reject_unknown_fields` |
| 16.4 Structured logs with `request_id`, latency histogram | `app/core/logging.py`, `app/core/metrics.py` | `test_request_context.py`, `test_health.py::test_metrics_record_latency_by_route_template` |
| 0 item 6 / 18 item 12: no secrets in logs | services and messenger log ids and purposes only | `integration/test_identity_cli_and_logs.py::test_no_password_token_or_code_is_ever_logged`, `test_messaging.py::test_unreachable_smtp_is_provider_unavailable_and_logs_no_content` |
| 18 item 12: OTP expiry/attempts, refresh-token reuse | identity service | `test_identity_otp_and_reset.py`, `test_identity_auth.py::test_reusing_a_rotated_refresh_token_revokes_the_whole_family` |
| Appendix B: PostGIS + btree_gist enabled by the first migration | `alembic/versions/0001_baseline.py` | `integration/test_migrations.py` |
