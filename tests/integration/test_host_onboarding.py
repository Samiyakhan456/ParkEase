"""Host onboarding and verification (spec 8.2), through the API against real PostgreSQL."""

import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxEvent
from app.modules.host.models import Host, HostDocument
from tests.factories import (
    VERIFICATION_DETAILS,
    bearer,
    create_user,
    image_bytes,
    pdf_bytes,
    review,
    submitted_host,
    upload_document,
    verified_host,
)

API = "/api/v1"


@pytest.fixture
def admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


def _new_host(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    *,
    phone_verified: bool = True,
) -> tuple[uuid.UUID, dict[str, str], str]:
    user_id = create_user(session_factory, phone_verified=phone_verified)
    headers = bearer(settings, user_id)
    response = client.post(f"{API}/hosts", headers=headers)
    assert response.status_code == 201
    return user_id, headers, str(response.json()["id"])


def _host_row(session_factory: sessionmaker[Session], host_id: str) -> Host:
    with session_factory() as session:
        host = session.get(Host, uuid.UUID(host_id))
        assert host is not None
        return host


def _audit_actions(session_factory: sessionmaker[Session], entity_id: str) -> list[str]:
    with session_factory() as session:
        return list(
            session.execute(
                select(AuditLog.action).where(AuditLog.entity_id == entity_id).order_by(AuditLog.id)
            ).scalars()
        )


def _topics(session_factory: sessionmaker[Session]) -> list[str]:
    with session_factory() as session:
        return list(session.execute(select(OutboxEvent.topic).order_by(OutboxEvent.id)).scalars())


# ---------- HOST-F1 ----------


def test_host_f1_driver_becomes_host_once(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    user_id = create_user(session_factory)
    headers = bearer(settings, user_id)

    created = client.post(f"{API}/hosts", headers=headers)
    again = client.post(f"{API}/hosts", headers=headers)

    assert created.status_code == 201
    assert again.status_code == 200
    assert again.json()["id"] == created.json()["id"]
    body = created.json()
    assert body["verification_status"] == "NOT_SUBMITTED"
    assert body["can_publish_listings"] is False
    assert body["missing_for_submission"] == [
        "contact_verification",
        "identity_document",
        "identity_number",
        "bank_account",
        "ownership_declaration",
    ]
    assert client.get(f"{API}/users/me", headers=headers).json()["roles"] == ["DRIVER", "HOST"]
    assert client.get(f"{API}/hosts/me", headers=headers).json()["id"] == body["id"]
    assert _audit_actions(session_factory, body["id"]) == ["host.created"]
    assert _topics(session_factory) == ["host.created"]


def test_host_f1_parallel_requests_create_one_profile(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    headers = bearer(settings, create_user(session_factory))
    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = list(pool.map(lambda _: client.post(f"{API}/hosts", headers=headers), range(6)))
    assert sorted(response.status_code for response in responses) == [200] * 5 + [201]
    assert len({response.json()["id"] for response in responses}) == 1
    with session_factory() as session:
        assert len(session.execute(select(Host)).scalars().all()) == 1


def test_host_f1_user_already_holding_host_role_gets_a_profile(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    headers = bearer(settings, create_user(session_factory, roles=("DRIVER", "HOST")))
    assert client.post(f"{API}/hosts", headers=headers).status_code == 201
    assert client.get(f"{API}/users/me", headers=headers).json()["roles"] == ["DRIVER", "HOST"]


def test_host_f1_needs_an_account(client: TestClient) -> None:
    assert client.post(f"{API}/hosts").status_code == 401


def test_host_profile_of_a_non_host_is_not_found(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    headers = bearer(settings, create_user(session_factory))
    response = client.get(f"{API}/hosts/me", headers=headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


# ---------- HOST-F2..F5 submission ----------


def test_host_f3_submission_requires_verified_contact_and_identity_document(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    _, headers, host_id = _new_host(client, settings, session_factory, phone_verified=False)

    response = client.put(
        f"{API}/hosts/me/verification",
        headers=headers,
        json={**VERIFICATION_DETAILS, "ownership_declaration": False},
    )

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "VERIFICATION_INCOMPLETE"
    assert error["details"]["missing"] == [
        "contact_verification",
        "identity_document",
        "ownership_declaration",
    ]
    host = _host_row(session_factory, host_id)
    assert host.verification_status == "NOT_SUBMITTED"
    assert host.identity_number_enc is None  # nothing stored from a refused submission


def test_host_f2_f4_f5_submission_stores_encrypted_values_and_returns_masks(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    _, headers, host_id = _new_host(client, settings, session_factory)
    upload_document(client, headers, "IDENTITY")

    response = client.put(
        f"{API}/hosts/me/verification",
        headers=headers,
        json={**VERIFICATION_DETAILS, "identity_number": "abcde 1234-f"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["verification_status"] == "PENDING"
    assert body["missing_for_submission"] == []
    assert body["identity_number_masked"] == "XXXX234F"
    assert body["bank_account"] == {
        "account_holder_name": "Asha Rao",
        "account_number_masked": "XXXX5678",
        "ifsc": "HDFC0001234",
    }
    assert body["ownership_declaration"] is True

    host = _host_row(session_factory, host_id)
    assert host.identity_number_enc is not None and host.bank_account_reference_enc is not None
    for secret in ("ABCDE1234F", "50100012345678"):
        assert secret.encode() not in host.identity_number_enc
        assert secret.encode() not in host.bank_account_reference_enc
        assert secret not in response.text
        assert secret not in caplog.text
    with session_factory() as session:
        audit_rows = session.execute(select(AuditLog.after)).scalars().all()
    assert "50100012345678" not in str(audit_rows) and "ABCDE1234F" not in str(audit_rows)
    assert _audit_actions(session_factory, host_id)[-1] == "host.verification_submitted"
    assert _topics(session_factory)[-1] == "host.verification_submitted"


@pytest.mark.parametrize(
    "change",
    [
        {"identity_number": "12"},
        {"bank_account": {**VERIFICATION_DETAILS["bank_account"], "ifsc": "HDFC1234"}},
        {"bank_account": {**VERIFICATION_DETAILS["bank_account"], "account_number": "12ab"}},
        {"ownership_declaration_text": "short"},
        {"unexpected": True},
    ],
)
def test_submission_validates_fields(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    change: dict[str, Any],
) -> None:
    _, headers, _ = _new_host(client, settings, session_factory)
    response = client.put(
        f"{API}/hosts/me/verification", headers=headers, json={**VERIFICATION_DETAILS, **change}
    )
    assert response.status_code == 422
    # Submitted values are never echoed back.
    assert "50100012345678" not in response.text and "ABCDE1234F" not in response.text


def test_unchanged_resubmission_while_pending_is_a_no_op(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    _, headers, host_id = submitted_host(client, settings, session_factory)
    before = _audit_actions(session_factory, host_id)
    again = client.put(f"{API}/hosts/me/verification", headers=headers, json=VERIFICATION_DETAILS)
    assert again.status_code == 200
    assert again.json()["verification_status"] == "PENDING"
    assert _audit_actions(session_factory, host_id) == before


# ---------- HOST-F6 states ----------


def test_host_f6_full_lifecycle_with_rejection_and_resubmission(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
    frozen_clock: Any,
) -> None:
    _, headers, host_id = submitted_host(client, settings, session_factory)

    assert review(client, admin, host_id, "start_review")["verification_status"] == "UNDER_REVIEW"
    rejected = review(client, admin, host_id, "reject", reason="The ID photo is blurred.")
    assert rejected["verification_status"] == "REJECTED"
    me = client.get(f"{API}/hosts/me", headers=headers).json()
    assert me["rejection_reason"] == "The ID photo is blurred."

    upload_document(client, headers, "IDENTITY")
    resubmitted = client.put(
        f"{API}/hosts/me/verification", headers=headers, json=VERIFICATION_DETAILS
    )
    assert resubmitted.json()["verification_status"] == "PENDING"
    assert resubmitted.json()["rejection_reason"] is None

    review(client, admin, host_id, "start_review")
    verified = review(client, admin, host_id, "verify")
    assert verified["verification_status"] == "VERIFIED"
    assert verified["verified_at"] == "2026-12-10T12:00:00Z"
    assert verified["contact"]["phone_verified_at"] is not None
    assert _audit_actions(session_factory, host_id) == [
        "host.created",
        "host.document_uploaded",
        "host.verification_submitted",
        "host.review_started",
        "host.rejected",
        "host.document_uploaded",
        "host.verification_submitted",
        "host.review_started",
        "host.verified",
    ]
    with session_factory() as session:
        verified_row = session.execute(
            select(AuditLog).where(AuditLog.action == "host.verified")
        ).scalar_one()
    assert verified_row.before == {"verification_status": "UNDER_REVIEW", "rejection_reason": None}
    assert verified_row.actor_role == "ADMIN"


# (status reached by the setup, action, allowed?)
TRANSITIONS = [
    ("NOT_SUBMITTED", "start_review", False),
    ("NOT_SUBMITTED", "verify", False),
    ("NOT_SUBMITTED", "reject", False),
    ("PENDING", "start_review", True),
    ("PENDING", "verify", False),
    ("PENDING", "reject", False),
    ("UNDER_REVIEW", "start_review", False),
    ("UNDER_REVIEW", "verify", True),
    ("UNDER_REVIEW", "reject", True),
    ("VERIFIED", "start_review", False),
    ("VERIFIED", "verify", False),
    ("VERIFIED", "reject", False),
    ("REJECTED", "start_review", False),
    ("REJECTED", "verify", False),
    ("REJECTED", "reject", False),
    ("SUSPENDED", "start_review", True),
    ("SUSPENDED", "verify", False),
    ("SUSPENDED", "reject", False),
]


def _host_in(
    status: str,
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> str:
    if status == "NOT_SUBMITTED":
        return _new_host(client, settings, session_factory)[2]
    _, _, host_id = submitted_host(client, settings, session_factory)
    if status in {"UNDER_REVIEW", "VERIFIED", "REJECTED"}:
        review(client, admin, host_id, "start_review")
    if status == "VERIFIED":
        review(client, admin, host_id, "verify")
    if status == "REJECTED":
        review(client, admin, host_id, "reject", reason="Not acceptable.")
    if status == "SUSPENDED":
        client.post(
            f"{API}/admin/hosts/{host_id}/suspend", headers=admin, json={"reason": "Fraud."}
        )
    return host_id


@pytest.mark.parametrize(("status", "action", "allowed"), TRANSITIONS)
def test_host_f6_every_admin_transition(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
    status: str,
    action: str,
    allowed: bool,
) -> None:
    host_id = _host_in(status, client, settings, session_factory, admin)
    assert _host_row(session_factory, host_id).verification_status == status

    response = client.post(
        f"{API}/admin/hosts/{host_id}/verification",
        headers=admin,
        json={"action": action, "reason": "Checked by the operations team."},
    )

    if allowed:
        assert response.status_code == 200, response.text
    else:
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "INVALID_TRANSITION"
        assert _host_row(session_factory, host_id).verification_status == status


def test_suspension_from_every_status_and_not_twice(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    for status in ("NOT_SUBMITTED", "PENDING", "UNDER_REVIEW", "VERIFIED", "REJECTED"):
        host_id = _host_in(status, client, settings, session_factory, admin)
        response = client.post(
            f"{API}/admin/hosts/{host_id}/suspend", headers=admin, json={"reason": "Fraud."}
        )
        assert response.status_code == 200, status
        assert response.json()["verification_status"] == "SUSPENDED"
        assert response.json()["rejection_reason"] == "Fraud."
        assert response.json()["verified_at"] is None
    again = client.post(
        f"{API}/admin/hosts/{host_id}/suspend", headers=admin, json={"reason": "Again."}
    )
    assert again.status_code == 409


def test_suspended_host_cannot_change_details_or_upload(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    _, headers, host_id = verified_host(client, settings, session_factory, admin)
    client.post(f"{API}/admin/hosts/{host_id}/suspend", headers=admin, json={"reason": "Fraud."})

    details = client.put(f"{API}/hosts/me/verification", headers=headers, json=VERIFICATION_DETAILS)
    upload = client.post(
        f"{API}/hosts/me/documents",
        headers=headers,
        data={"doc_type": "OTHER"},
        files={"file": ("x.pdf", pdf_bytes(), "application/pdf")},
    )
    assert details.status_code == upload.status_code == 409


def test_reject_needs_a_reason_and_verify_needs_complete_details(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    host_id = _host_in("SUSPENDED", client, settings, session_factory, admin)
    no_reason = client.post(
        f"{API}/admin/hosts/{host_id}/verification", headers=admin, json={"action": "reject"}
    )
    assert no_reason.status_code == 422

    # A host suspended before submitting anything can be reviewed but not verified.
    bare = _host_in("NOT_SUBMITTED", client, settings, session_factory, admin)
    client.post(f"{API}/admin/hosts/{bare}/suspend", headers=admin, json={"reason": "Check."})
    review(client, admin, bare, "start_review")
    incomplete = client.post(
        f"{API}/admin/hosts/{bare}/verification", headers=admin, json={"action": "verify"}
    )
    assert incomplete.status_code == 409
    assert incomplete.json()["error"]["code"] == "VERIFICATION_INCOMPLETE"


def test_admin_cannot_review_their_own_host_profile(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    admin_id = create_user(session_factory, roles=("ADMIN",), phone_verified=True)
    headers = bearer(settings, admin_id)
    host_id = client.post(f"{API}/hosts", headers=headers).json()["id"]
    for path, body in (
        ("verification", {"action": "start_review"}),
        ("suspend", {"reason": "Testing."}),
    ):
        response = client.post(f"{API}/admin/hosts/{host_id}/{path}", headers=headers, json=body)
        assert response.status_code == 403


# ---------- HOST-R3 re-verification ----------


def test_host_r3_sensitive_change_sends_verified_host_back_to_pending(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    _, headers, _ = verified_host(client, settings, session_factory, admin)

    unchanged = client.put(
        f"{API}/hosts/me/verification", headers=headers, json=VERIFICATION_DETAILS
    )
    assert unchanged.json()["verification_status"] == "VERIFIED"

    changed = client.put(
        f"{API}/hosts/me/verification",
        headers=headers,
        json={
            **VERIFICATION_DETAILS,
            "bank_account": {
                **VERIFICATION_DETAILS["bank_account"],
                "account_number": "99887766554",
            },
        },
    )

    assert changed.json()["verification_status"] == "PENDING"
    assert changed.json()["bank_account"]["account_number_masked"] == "XXXX6554"
    assert changed.json()["can_publish_listings"] is False
    with session_factory() as session:
        row = session.execute(
            select(AuditLog).where(AuditLog.action == "host.reverification_requested")
        ).scalar_one()
    assert row.after == {
        "verification_status": "PENDING",
        "rejection_reason": None,
        "changed": ["bank_account"],
    }
    assert _topics(session_factory)[-1] == "host.reverification_requested"


# ---------- HOST-R2 documents ----------


def test_host_r2_documents_are_private_random_named_and_owner_or_admin_only(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    _, headers, host_id = _new_host(client, settings, session_factory)
    content = pdf_bytes()
    uploaded = client.post(
        f"{API}/hosts/me/documents",
        headers=headers,
        data={"doc_type": "OWNERSHIP"},
        files={"file": ("../../my deed.pdf", content, "text/plain")},
    )
    assert uploaded.status_code == 201
    document = uploaded.json()
    assert document["content_type"] == "application/pdf"  # from the bytes, not the client
    assert document["size_bytes"] == len(content)

    with session_factory() as session:
        row = session.get(HostDocument, uuid.UUID(document["id"]))
        assert row is not None
        key = row.storage_path
    assert key.startswith("host-documents/") and "deed" not in key
    stored = Path(settings.private_storage_dir) / key
    assert stored.read_bytes() == content
    assert not (Path(settings.storage_dir) / key).exists()

    # Never served statically.
    assert client.get(f"/media/{key}").status_code == 404
    assert client.get(f"/{key}").status_code == 404

    own = client.get(f"{API}/hosts/me/documents/{document['id']}", headers=headers)
    assert own.status_code == 200
    assert own.content == content
    assert own.headers["content-type"] == "application/pdf"
    assert own.headers["cache-control"] == "private, no-store"
    assert own.headers["content-disposition"].startswith("attachment;")

    by_admin = client.get(f"{API}/admin/hosts/{host_id}/documents/{document['id']}", headers=admin)
    assert by_admin.status_code == 200 and by_admin.content == content
    assert "host.document_viewed" in _audit_actions(session_factory, host_id)

    _, other_headers, other_host = _new_host(client, settings, session_factory)
    assert (
        client.get(f"{API}/hosts/me/documents/{document['id']}", headers=other_headers).status_code
        == 404
    )
    assert (
        client.get(
            f"{API}/admin/hosts/{host_id}/documents/{document['id']}", headers=other_headers
        ).status_code
        == 403
    )
    assert client.get(f"{API}/hosts/me/documents/{document['id']}").status_code == 401
    # The right document id under another host is not found.
    assert (
        client.get(
            f"{API}/admin/hosts/{other_host}/documents/{document['id']}", headers=admin
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    ("name", "content", "status", "code"),
    [
        ("note.txt", b"just text", 415, "UNSUPPORTED_FILE_TYPE"),
        ("photo.jpg", b"<html><script>alert(1)</script></html>", 415, "UNSUPPORTED_FILE_TYPE"),
        ("photo.webp", image_bytes("WEBP"), 415, "UNSUPPORTED_FILE_TYPE"),
        ("big.pdf", b"%PDF-1.4" + b"0" * (8 * 1024 * 1024) + b"%%EOF", 413, "PAYLOAD_TOO_LARGE"),
        ("empty.pdf", b"", 422, "VALIDATION_ERROR"),
    ],
)
def test_host_r2_document_type_and_size_are_validated(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    name: str,
    content: bytes,
    status: int,
    code: str,
) -> None:
    _, headers, _ = _new_host(client, settings, session_factory)
    response = client.post(
        f"{API}/hosts/me/documents",
        headers=headers,
        data={"doc_type": "IDENTITY"},
        files={"file": (name, content, "image/jpeg")},
    )
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert not Path(settings.private_storage_dir).exists() or not any(
        Path(settings.private_storage_dir).rglob("*.*")
    )


def test_request_body_far_over_the_upload_limit_is_cut_off(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    _, headers, _ = _new_host(client, settings, session_factory)
    response = client.post(
        f"{API}/hosts/me/documents",
        headers=headers,
        data={"doc_type": "IDENTITY"},
        files={"file": ("big.pdf", b"%PDF-" + b"0" * (9 * 1024 * 1024), "application/pdf")},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_document_type_must_be_known_and_count_is_capped(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, headers, _ = _new_host(client, settings, session_factory)
    unknown = client.post(
        f"{API}/hosts/me/documents",
        headers=headers,
        data={"doc_type": "PASSPORT"},
        files={"file": ("x.pdf", pdf_bytes(), "application/pdf")},
    )
    assert unknown.status_code == 422

    monkeypatch.setattr("app.modules.host.service.MAX_DOCUMENTS", 2)
    upload_document(client, headers)
    upload_document(client, headers)
    third = client.post(
        f"{API}/hosts/me/documents",
        headers=headers,
        data={"doc_type": "OTHER"},
        files={"file": ("x.pdf", pdf_bytes(), "application/pdf")},
    )
    assert third.status_code == 409
    assert third.json()["error"]["code"] == "DOCUMENT_LIMIT_REACHED"
    assert len(list(Path(settings.private_storage_dir).rglob("*.*"))) == 2


def test_failed_commit_removes_the_stored_document(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, headers, _ = _new_host(client, settings, session_factory)

    def broken_record(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("database went away")

    monkeypatch.setattr("app.modules.host.service.audit.record", broken_record)
    with TestClient(client.app, raise_server_exceptions=False) as quiet:
        response = quiet.post(
            f"{API}/hosts/me/documents",
            headers=headers,
            data={"doc_type": "IDENTITY"},
            files={"file": ("x.pdf", pdf_bytes(), "application/pdf")},
        )
    assert response.status_code == 500
    assert not any(Path(settings.private_storage_dir).rglob("*.*"))


def test_missing_file_on_disk_answers_not_found(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    _, headers, _ = _new_host(client, settings, session_factory)
    document = upload_document(client, headers)
    for path in Path(settings.private_storage_dir).rglob("*.*"):
        path.unlink()
    response = client.get(f"{API}/hosts/me/documents/{document['id']}", headers=headers)
    assert response.status_code == 404


# ---------- admin queue ----------


def test_admin_queue_filters_by_status_pages_and_shows_contact(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    pending = [submitted_host(client, settings, session_factory)[2] for _ in range(3)]
    _new_host(client, settings, session_factory)

    everything = client.get(f"{API}/admin/hosts", headers=admin).json()
    assert len(everything["items"]) == 4
    first_page = client.get(f"{API}/admin/hosts?status=PENDING&limit=2", headers=admin).json()
    second_page = client.get(
        f"{API}/admin/hosts?status=PENDING&limit=2&offset=2", headers=admin
    ).json()
    assert [item["id"] for item in first_page["items"] + second_page["items"]] == pending
    assert (first_page["limit"], first_page["offset"]) == (2, 0)
    item = first_page["items"][0]
    assert item["contact"]["phone"].startswith("+9198")
    assert item["bank_account"]["account_number_masked"] == "XXXX5678"
    assert len(item["documents"]) == 1

    one = client.get(f"{API}/admin/hosts/{pending[0]}", headers=admin)
    assert one.json()["id"] == pending[0]
    assert client.get(f"{API}/admin/hosts/{uuid.uuid4()}", headers=admin).status_code == 404
    assert client.get(f"{API}/admin/hosts?status=BOGUS", headers=admin).status_code == 422


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/admin/hosts"),
        ("GET", f"/admin/hosts/{uuid.uuid4()}"),
        ("POST", f"/admin/hosts/{uuid.uuid4()}/verification"),
        ("POST", f"/admin/hosts/{uuid.uuid4()}/suspend"),
    ],
)
def test_admin_host_endpoints_are_admin_only(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    method: str,
    path: str,
) -> None:
    host = bearer(settings, create_user(session_factory, roles=("DRIVER", "HOST")))
    assert client.request(method, f"{API}{path}", headers=host, json={}).status_code == 403
    assert client.request(method, f"{API}{path}", json={}).status_code == 401
