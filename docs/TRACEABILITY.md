# Traceability

Every requirement ID in the specification maps to the code that implements it and the test
that proves it (spec section 0, item 1), or to "not implemented" with a reason.

Gate 0 builds infrastructure only; the module requirements (`AUTH-*`, `HOST-*`, `BOOK-*`, ...)
start in Gate 1. Cross-cutting items covered so far:

| Spec item | Code | Tests |
|---|---|---|
| 6.2 Module boundary rules | `pyproject.toml` `[tool.importlinter]`, `tests/architecture/contracts.py` | `tests/architecture/test_boundaries.py` |
| 6.4 Request IDs | `app/core/request_context.py` | `tests/integration/test_request_context.py` |
| 6.4 / 14.2 Error envelope | `app/core/errors.py`, `app/core/request_context.py` | `tests/integration/test_errors.py` |
| 14.3 `/healthz`, `/readyz`, `/metrics` | `app/core/health.py`, `app/core/metrics.py` | `tests/integration/test_health.py` |
| 13 `/readyz` reports Redis as degraded, not down | `app/core/health.py`, `app/core/redis.py` | `test_readyz_reports_redis_degraded_not_down_when_unreachable` |
| 15.1 Static frontend at `/`, CSP | `app/main.py`, `app/core/security_headers.py` | `tests/integration/test_frontend_and_headers.py` |
| 16.3 Secure headers | `app/core/security_headers.py` | `tests/integration/test_frontend_and_headers.py` |
| 16.4 Structured logs with `request_id`, latency histogram | `app/core/logging.py`, `app/core/metrics.py` | `test_each_request_is_logged_as_json_with_its_request_id`, `test_metrics_record_latency_by_route_template` |
| Appendix B: PostGIS + btree_gist enabled by the first migration | `alembic/versions/0001_baseline.py` | `tests/integration/test_migrations.py` |

| Requirement ID | Code | Test |
|---|---|---|
| (from Gate 1) | | |
