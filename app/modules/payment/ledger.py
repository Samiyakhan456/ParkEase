"""Ledger entries for each money event (spec 8.12), as pure functions.

Accounts: `HOST_PENDING:<host>` (earned, not yet releasable), `HOST_AVAILABLE:<host>`
(releasable, paid out by payouts), `HOST_PAID:<host>`, `PLATFORM_COMMISSION`,
`PLATFORM_PENALTY`. Amounts are integer paise.

Rounding (DECISIONS D52): the platform's share is always rounded down and the host gets the
remainder, so every event's entries add up exactly to the money that moved. Refund shares are
taken from the cumulative refunded amount (the platform's share of everything refunded so far,
minus what earlier refunds already took), so a booking refunded in several parts gives back
exactly its commission and exactly the host's share, never a paisa more.

Each event's entries sum to: capture +A, refund -R, penalty +P, release 0, payout 0. So the
sum of the whole ledger is always captured - refunded + penalties collected.
"""

import uuid
from dataclasses import dataclass

PLATFORM_COMMISSION = "PLATFORM_COMMISSION"
PLATFORM_PENALTY = "PLATFORM_PENALTY"
BPS = 10_000


def host_pending(host_id: uuid.UUID) -> str:
    return f"HOST_PENDING:{host_id}"


def host_available(host_id: uuid.UUID) -> str:
    return f"HOST_AVAILABLE:{host_id}"


def host_paid(host_id: uuid.UUID) -> str:
    return f"HOST_PAID:{host_id}"


@dataclass(frozen=True)
class Entry:
    account: str
    entry_type: str
    amount_paise: int


def _entries(*entries: Entry) -> list[Entry]:
    return [entry for entry in entries if entry.amount_paise != 0]  # the table refuses zeros


def commission(amount_paise: int, commission_bps: int) -> int:
    return amount_paise * commission_bps // BPS


def capture(amount_paise: int, commission_bps: int, host_id: uuid.UUID) -> list[Entry]:
    """A booking payment of A captured: the host's A - c waits in HOST_PENDING."""
    fee = commission(amount_paise, commission_bps)
    return _entries(
        Entry(host_pending(host_id), "CAPTURE", amount_paise - fee),
        Entry(PLATFORM_COMMISSION, "COMMISSION", fee),
    )


def release(pending_paise: int, host_id: uuid.UUID) -> list[Entry]:
    """The booking completed with no open dispute: what is still pending becomes available."""
    return _entries(
        Entry(host_pending(host_id), "RELEASE", -pending_paise),
        Entry(host_available(host_id), "RELEASE", pending_paise),
    )


def refund(
    *,
    amount_paise: int,
    commission_bps: int,
    refunded_before_paise: int,
    refund_paise: int,
    host_id: uuid.UUID,
    completed: bool,
) -> list[Entry]:
    """A refund of R on a payment of A after `refunded_before_paise` was already refunded:
    taken from the host (HOST_PENDING before completion, HOST_AVAILABLE after, which may go
    negative and is netted from the next payout) and from the commission, in proportion."""
    if refund_paise <= 0 or refunded_before_paise + refund_paise > amount_paise:
        raise ValueError("a refund must be positive and stay within the captured amount")
    fee = commission(amount_paise, commission_bps)
    platform_before = fee * refunded_before_paise // amount_paise
    platform_after = fee * (refunded_before_paise + refund_paise) // amount_paise
    platform_share = platform_after - platform_before
    host_account = host_available(host_id) if completed else host_pending(host_id)
    return _entries(
        Entry(host_account, "REFUND", -(refund_paise - platform_share)),
        Entry(PLATFORM_COMMISSION, "REFUND", -platform_share),
    )


def penalty(amount_paise: int, host_share_bps: int, host_id: uuid.UUID) -> list[Entry]:
    """An overstay penalty P collected: the host's share is available at once."""
    platform_share = amount_paise * (BPS - host_share_bps) // BPS
    return _entries(
        Entry(host_available(host_id), "PENALTY", amount_paise - platform_share),
        Entry(PLATFORM_PENALTY, "PENALTY", platform_share),
    )


def payout(amount_paise: int, host_id: uuid.UUID) -> list[Entry]:
    """N paid out to the host."""
    return _entries(
        Entry(host_available(host_id), "PAYOUT", -amount_paise),
        Entry(host_paid(host_id), "PAYOUT", amount_paise),
    )
