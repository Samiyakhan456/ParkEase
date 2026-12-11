"""Risk review endpoints (spec 8.14, RISK-F3, F4). HTTP only; every rule lives in service.py."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Query

from app.core.deps import AdminDep, FieldCipherDep, MetaDep, SessionDep
from app.modules.risk import rules, service
from app.modules.risk.schemas import FlagStatus, ReviewRequest, RiskFlagPage, RiskFlagResponse

router = APIRouter()

Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]
RuleCode = Literal[rules.RULE_CODES]  # type: ignore[valid-type]


@router.get(
    "/admin/risk/flags",
    response_model=RiskFlagPage,
    summary="Risk flags, highest score first (status=OPEN by default; ALL for every one)",
)
def list_flags(
    _: AdminDep,
    session: SessionDep,
    state: Annotated[FlagStatus | Literal["ALL"], Query(alias="status")] = "OPEN",
    rule: RuleCode | None = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> RiskFlagPage:
    return service.list_flags(session, None if state == "ALL" else state, rule, limit, offset)


@router.post(
    "/admin/risk/flags/{flag_id}/review",
    response_model=RiskFlagResponse,
    summary="Review a flag: dismiss, confirm, or suspend the account behind it (audited)",
    responses={409: {"description": "Already reviewed, or a subject that is not an account"}},
)
def review_flag(
    flag_id: uuid.UUID,
    data: ReviewRequest,
    principal: AdminDep,
    session: SessionDep,
    cipher: FieldCipherDep,
    meta: MetaDep,
) -> RiskFlagResponse:
    return service.review(session, principal, flag_id, data, cipher, meta)
