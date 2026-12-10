"""Every cell of the spec 3.2 permission matrix, through the single dependency layer
(AUTH-F7, spec 18 item 8).

The expected table below is copied from the spec by hand, not derived from the code, so the
test fails if the code's matrix drifts from the spec. Each capability gets a probe route guarded
exactly as real routes are; later gates add tests for the real endpoints of each row.
"""

import uuid
from typing import Annotated

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import ANONYMOUS_CAPABILITIES, Capability, Principal
from app.core.config import Settings
from app.core.deps import optional_principal, require
from tests.factories import bearer, create_user

Y, N = True, False
# Spec 3.2:                                  Anonymous DRIVER HOST ADMIN
SPEC_MATRIX: dict[Capability, tuple[bool, bool, bool, bool]] = {
    Capability.SEARCH_LISTINGS: (Y, Y, Y, Y),
    Capability.REGISTER_AND_LOG_IN: (Y, Y, Y, Y),
    Capability.BOOK_AND_PAY: (N, Y, Y, Y),
    Capability.MANAGE_OWN_HOST_PROFILE: (N, Y, Y, Y),
    Capability.MANAGE_OWN_LISTINGS: (N, N, Y, Y),
    Capability.VIEW_OWN_LISTING_BUSINESS: (N, N, Y, Y),
    Capability.OVERRIDE_OWN_GATES: (N, N, Y, Y),
    Capability.ADMINISTER: (N, N, N, Y),
}
COLUMNS = ("ANONYMOUS", "DRIVER", "HOST", "ADMIN")
CELLS = [
    (capability, column, allowed)
    for capability, row in SPEC_MATRIX.items()
    for column, allowed in zip(COLUMNS, row, strict=True)
]


def _add_probe_routes(app: FastAPI) -> None:
    probes = APIRouter()
    for capability in Capability:
        if capability in ANONYMOUS_CAPABILITIES:

            def open_probe(
                principal: Annotated[Principal | None, Depends(optional_principal)],
            ) -> dict[str, str | None]:
                return {"user": str(principal.user_id) if principal else None}

            probes.add_api_route(f"/probe/{capability.value}", open_probe)
        else:

            def guarded_probe(
                principal: Annotated[Principal, Depends(require(capability))],
            ) -> dict[str, str | None]:
                return {"user": str(principal.user_id)}

            probes.add_api_route(f"/probe/{capability.value}", guarded_probe)
    for route in reversed(probes.routes):  # ahead of the static-site mount
        app.router.routes.insert(0, route)


@pytest.fixture
def probe_client(app: FastAPI, client: TestClient) -> TestClient:
    _add_probe_routes(app)
    return client


@pytest.fixture
def role_headers(
    session_factory: sessionmaker[Session], settings: Settings
) -> dict[str, dict[str, str]]:
    return {
        "ANONYMOUS": {},
        "DRIVER": bearer(settings, create_user(session_factory, roles=("DRIVER",))),
        "HOST": bearer(settings, create_user(session_factory, roles=("HOST",))),
        "ADMIN": bearer(settings, create_user(session_factory, roles=("ADMIN",))),
    }


def test_the_spec_matrix_covers_every_capability() -> None:
    assert set(SPEC_MATRIX) == set(Capability)


@pytest.mark.parametrize(
    ("capability", "column", "allowed"),
    CELLS,
    ids=[f"{cap.value}-{col}" for cap, col, _ in CELLS],
)
def test_permission_matrix_cell_AUTH_F7(
    probe_client: TestClient,
    role_headers: dict[str, dict[str, str]],
    capability: Capability,
    column: str,
    allowed: bool,
) -> None:
    response = probe_client.get(f"/probe/{capability.value}", headers=role_headers[column])
    if allowed:
        assert response.status_code == 200, response.text
    elif column == "ANONYMOUS":
        assert (response.status_code, response.json()["error"]["code"]) == (401, "UNAUTHENTICATED")
    else:
        assert (response.status_code, response.json()["error"]["code"]) == (403, "FORBIDDEN")


def test_several_roles_grant_the_union_AUTH_R1(
    probe_client: TestClient, session_factory: sessionmaker[Session], settings: Settings
) -> None:
    both = bearer(settings, create_user(session_factory, roles=("DRIVER", "HOST")))
    for capability, row in SPEC_MATRIX.items():
        expected = 200 if (row[1] or row[2]) else 403
        assert probe_client.get(f"/probe/{capability.value}", headers=both).status_code == expected


@pytest.mark.parametrize("capability", list(Capability))
def test_suspended_user_is_blocked_whatever_their_roles_AUTH_R2(
    probe_client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    capability: Capability,
) -> None:
    suspended = bearer(
        settings,
        create_user(session_factory, roles=("DRIVER", "HOST", "ADMIN"), status="SUSPENDED"),
    )
    response = probe_client.get(f"/probe/{capability.value}", headers=suspended)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "ACCOUNT_SUSPENDED")


def test_open_routes_still_identify_a_signed_in_caller(
    probe_client: TestClient, session_factory: sessionmaker[Session], settings: Settings
) -> None:
    user_id = create_user(session_factory)
    response = probe_client.get("/probe/search_listings", headers=bearer(settings, user_id))
    assert response.json() == {"user": str(user_id)}
    assert probe_client.get("/probe/search_listings").json() == {"user": None}


def test_principal_names_the_strongest_role_for_audit() -> None:
    principal = Principal(uuid.uuid4(), frozenset({"DRIVER", "HOST", "ADMIN"}))  # type: ignore[arg-type]
    assert principal.role_for(Capability.BOOK_AND_PAY) == "ADMIN"
    host = Principal(uuid.uuid4(), frozenset({"DRIVER", "HOST"}))  # type: ignore[arg-type]
    assert host.role_for(Capability.MANAGE_OWN_LISTINGS) == "HOST"
    assert host.role_for(Capability.ADMINISTER) is None
