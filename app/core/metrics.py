"""Prometheus metrics (spec section 16.4). The API serves them at /metrics; the worker,
which increments the job, outbox, payout, notification and risk metrics, serves its own on
`WORKER_METRICS_PORT`."""

from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUEST_DURATION = Histogram(
    "parkease_http_request_duration_seconds",
    "API latency by method, route template and status (error rates come from the status label).",
    ["method", "route", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.5, 5.0),
)

CACHE_LOOKUPS = Counter(
    "parkease_cache_lookups_total",
    "Cache lookups by cache and result: hit, miss, bypass (Redis off or failing), "
    "skipped (not worth caching).",
    ["cache", "result"],
)

PAYMENT_WEBHOOKS = Counter(
    "parkease_payment_webhooks_total",
    "Payment webhooks by provider and outcome: applied, duplicate, anomaly, rejected (bad "
    "signature or body), unknown (no such transaction).",
    ["provider", "outcome"],
)

PAYMENTS_SETTLED = Counter(
    "parkease_payments_settled_total",
    "Payments reaching a final provider status, by type and status (payment success rate).",
    ["payment_type", "status"],
)

ACCESS_SCANS = Counter(
    "parkease_access_scans_total",
    "Scans and manual overrides by action and result: granted, duplicate, or the failure "
    "reason (successful QR scans and failed access attempts, spec 20.3).",
    ["action", "result"],
)

NOTIFICATIONS_SENT = Counter(
    "parkease_notifications_total",
    "Email, SMS and push notifications by channel and outcome: sent, retry, failed.",
    ["channel", "outcome"],
)

RISK_FLAGS = Counter(
    "parkease_risk_flags_total",
    "Risk rule matches by rule code (a new flag or a hit on an open one, spec 8.14).",
    ["rule"],
)

PAYOUTS = Counter(
    "parkease_payouts_total",
    "Host payouts finished, by status: COMPLETED or FAILED (spec 8.12).",
    ["status"],
)

REDIS_COMMANDS = Histogram(
    "parkease_redis_command_duration_seconds",
    "Redis latency by command (PIPELINE for a pipeline), failures included.",
    ["command"],
    buckets=(0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0),
)

REDIS_ERRORS = Counter(
    "parkease_redis_errors_total",
    "Redis commands that failed, by command.",
    ["command"],
)

REDIS_UP = Gauge(
    "parkease_redis_up",
    "1 while the last Redis command worked, 0 after a connection failure (availability).",
)

LOCKS = Counter(
    "parkease_locks_total",
    "Best-effort Redis locks by name and result: acquired, busy (went ahead without it after "
    "waiting), bypass (Redis off or failing).",
    ["lock", "result"],
)

BOOKINGS = Counter(
    "parkease_bookings_total",
    "Bookings created, status changes (confirmed, failed, expired, cancelled, checked_in, "
    "completed) and no-shows, counted once committed.",
    ["event"],
)

OVERSTAYS = Counter(
    "parkease_overstays_total",
    "Exits after the booking's end plus its grace period (a late fee was charged or waived).",
)

DB_QUERIES = Histogram(
    "parkease_db_query_duration_seconds",
    "Database statement time by kind (SELECT, INSERT, UPDATE, DELETE, OTHER), failures included.",
    ["kind"],
    buckets=(0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5),
)

OUTBOX_LAG = Gauge(
    "parkease_outbox_lag_seconds",
    "How long the oldest due outbox event has waited (0 when none is due). Worker only.",
)

OUTBOX_DUE = Gauge(
    "parkease_outbox_due_events",
    "Outbox events due and not yet processed. Worker only.",
)

OUTBOX_EVENTS = Histogram(
    "parkease_outbox_event_duration_seconds",
    "Time to run an outbox event's handlers, by topic and result (done, retry, failed).",
    ["topic", "result"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

JOB_DURATION = Histogram(
    "parkease_job_duration_seconds",
    "Periodic worker job runs by job and result (ok, failed; skipped runs are not timed).",
    ["job", "result"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0),
)
