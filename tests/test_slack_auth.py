"""Unit and Integration Tests for Slack OAuth Authentication and Profile Linking."""

from __future__ import annotations

import datetime
import json
import re
import urllib.error
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.workout import AO, Member, MemberAlias, MemberRole, MemberSlack, SlackLoginCode
from src.utils.security import create_access_token, decode_access_token


def test_get_all_aos_endpoint(client: TestClient, db_session: Session) -> None:
    """Verify GET /v2/workouts/aos returns list of all registered AOs."""
    db_session.add(AO(description="First Watch", slug="first-watch"))
    db_session.add(AO(description="Gridiron", slug="gridiron"))
    db_session.commit()

    res = client.get("/v2/workouts/aos")
    assert res.status_code == 200
    data = res.json()
    assert len(data) == 2
    assert data[0]["description"] == "First Watch"
    assert data[1]["description"] == "Gridiron"


def test_slack_exchange_missing_credentials_500(client: TestClient) -> None:
    """Verify POST /v2/auth/slack returns 500 if Slack credentials are not configured."""
    with patch("src.services.slack_auth_service.get_settings") as mock_settings:
        mock_settings.return_value.slack_client_id = None
        mock_settings.return_value.slack_client_secret = None
        res = client.post("/v2/auth/slack", json={"code": "123", "redirectUri": "http://localhost/callback"})
        assert res.status_code == 500
        assert res.json()["errorCode"] == 5001


def test_slack_exchange_network_error_502(client: TestClient) -> None:
    """Verify POST /v2/auth/slack returns 502 when Slack OAuth server is unreachable."""
    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", side_effect=urllib.error.URLError("Connection refused")):
        mock_settings.return_value.slack_client_id = "test_client_id"
        mock_settings.return_value.slack_client_secret = "test_client_secret"
        res = client.post("/v2/auth/slack", json={"code": "123", "redirectUri": "http://localhost/callback"})
        assert res.status_code == 502
        assert res.json()["errorCode"] == 5002


def test_slack_exchange_slack_error_400(client: TestClient) -> None:
    """Verify POST /v2/auth/slack returns 400 when Slack returns an OAuth error."""
    mock_resp = MagicMock()
    mock_resp.read.return_value = b'{"ok": false, "error": "invalid_code"}'
    mock_resp.__enter__.return_value = mock_resp

    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", return_value=mock_resp):
        mock_settings.return_value.slack_client_id = "test_client_id"
        mock_settings.return_value.slack_client_secret = "test_client_secret"
        res = client.post("/v2/auth/slack", json={"code": "bad_code", "redirectUri": "http://localhost/callback"})
        assert res.status_code == 400
        assert res.json()["errorCode"] == 5003


def test_slack_exchange_unauthorized_workspace_403(client: TestClient) -> None:
    """Verify POST /v2/auth/slack returns 403 when user belongs to unauthorized workspace."""
    token_resp = MagicMock()
    token_resp.read.return_value = b'{"ok": true, "access_token": "xoxp-123", "id_token": "a.eyJzdWIiOiAiVTEyMyIsICJodHRwczovL3NsYWNrLmNvbS90ZWFtX2lkIjogIlRfV1JPTkciLCAiaHR0cHM6Ly9zbGFjay5jb20vdXNlcl9pZCI6ICJVMTIzIiwgIm5hbWUiOiAiQXR0aWxhIn0=.c"}'
    token_resp.__enter__.return_value = token_resp

    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", return_value=token_resp):
        mock_settings.return_value.slack_client_id = "test_client_id"
        mock_settings.return_value.slack_client_secret = "test_client_secret"
        mock_settings.return_value.slack_allowed_team_id = "T_ALLOWED_123"

        res = client.post("/v2/auth/slack", json={"code": "valid_code", "redirectUri": "http://localhost/callback"})
        assert res.status_code == 403
        assert res.json()["errorCode"] == 4003


def test_slack_login_already_linked_direct_jwt(client: TestClient, db_session: Session) -> None:
    """Verify linked Slack user receives direct JWT session without confirmation prompt."""
    member = Member(f3_name="Attila")
    db_session.add(member)
    db_session.flush()

    db_session.add(
        MemberSlack(
            member_id=member.member_id,
            slack_team_id="T_PROD",
            slack_user_id="U_ATTILA",
            slack_display_name="Attila",
        )
    )
    db_session.commit()

    token_resp = MagicMock()
    token_resp.read.return_value = b'{"ok": true, "access_token": "xoxp-123", "id_token": "a.eyJzdWIiOiAiVV9BVFRJTEEiLCAiaHR0cHM6Ly9zbGFjay5jb20vdGVhbV9pZCI6ICJUX1BST0QiLCAiaHR0cHM6Ly9zbGFjay5jb20vdXNlcl9pZCI6ICJVX0FUVElMQSIsICJuYW1lIjogIkF0dGlsYSJ9.c"}'
    token_resp.__enter__.return_value = token_resp

    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", return_value=token_resp):
        mock_settings.return_value.slack_client_id = "client_id"
        mock_settings.return_value.slack_client_secret = "client_secret"
        mock_settings.return_value.slack_allowed_team_id = "T_PROD"

        res = client.post("/v2/auth/slack", json={"code": "valid_code", "redirectUri": "http://localhost/callback"})
        assert res.status_code == 200
        data = res.json()
        assert data["isLinked"] is True
        assert data["accessToken"] is not None
        assert data["expiresIn"] == 5184000
        assert data["user"]["f3Name"] == "Attila"
        assert data["user"]["memberId"] == member.member_id


def test_slack_login_unlinked_with_suggested_member(client: TestClient, db_session: Session) -> None:
    """Verify unlinked Slack user receives suggestion and temporary link token."""
    member = Member(f3_name="Dingo")
    db_session.add(member)
    db_session.commit()

    token_resp = MagicMock()
    token_resp.read.return_value = b'{"ok": true, "access_token": "xoxp-123", "id_token": "a.eyJzdWIiOiAiVV9ESU5HTyIsICJodHRwczovL3NsYWNrLmNvbS90ZWFtX2lkIjogIlRfUFJPRCIsICJodHRwczovL3NsYWNrLmNvbS91c2VyX2lkIjogIlVfRElOR08iLCAibmFtZSI6ICJEaW5nbyJ9.c"}'
    token_resp.__enter__.return_value = token_resp

    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", return_value=token_resp):
        mock_settings.return_value.slack_client_id = "client_id"
        mock_settings.return_value.slack_client_secret = "client_secret"
        mock_settings.return_value.slack_allowed_team_id = "T_PROD"

        res = client.post("/v2/auth/slack", json={"code": "valid_code", "redirectUri": "http://localhost/callback"})
        assert res.status_code == 200
        data = res.json()
        assert data["isLinked"] is False
        assert data["suggestedMember"]["f3Name"] == "Dingo"
        assert data["suggestedMember"]["memberId"] == member.member_id
        assert data["tempToken"] is not None


def test_slack_login_unlinked_alias_suggestion(client: TestClient, db_session: Session) -> None:
    """Verify unlinked Slack user matching an alias receives primary member suggestion."""
    primary = Member(f3_name="Robert")
    db_session.add(primary)
    db_session.flush()
    db_session.add(MemberAlias(member_id=primary.member_id, f3_alias="Bob"))
    db_session.commit()

    token_resp = MagicMock()
    token_resp.read.return_value = b'{"ok": true, "access_token": "xoxp-123", "id_token": "a.eyJzdWIiOiAiVV9CT0IiLCAiaHR0cHM6Ly9zbGFjay5jb20vdGVhbV9pZCI6ICJUX1BST0QiLCAiaHR0cHM6Ly9zbGFjay5jb20vdXNlcl9pZCI6ICJVX0JPQiIsICJuYW1lIjogIkJvYiJ9.c"}'
    token_resp.__enter__.return_value = token_resp

    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", return_value=token_resp):
        mock_settings.return_value.slack_client_id = "client_id"
        mock_settings.return_value.slack_client_secret = "client_secret"
        mock_settings.return_value.slack_allowed_team_id = "T_PROD"

        res = client.post("/v2/auth/slack", json={"code": "valid_code", "redirectUri": "http://localhost/callback"})
        assert res.status_code == 200
        data = res.json()
        assert data["isLinked"] is False
        assert data["suggestedMember"]["f3Name"] == "Robert"
        assert data["suggestedMember"]["memberId"] == primary.member_id


def test_confirm_slack_link_success(client: TestClient, db_session: Session) -> None:
    """Verify POST /v2/auth/slack/confirm-link links user in MEMBER_SLACK and issues session JWT."""
    member = Member(f3_name="Swag")
    db_session.add(member)
    db_session.commit()

    temp_token = create_access_token(
        data={
            "sub": "U_SWAG_123",
            "team_id": "T_PROD",
            "display_name": "Swag",
            "real_name": "Dave",
            "email": "swag@example.com",
            "type": "slack_temp_link",
        }
    )

    res = client.post(
        "/v2/auth/slack/confirm-link",
        json={"tempToken": temp_token, "memberId": member.member_id},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["isLinked"] is True
    assert data["accessToken"] is not None
    assert data["expiresIn"] == 5184000
    assert data["user"]["f3Name"] == "Swag"
    assert data["user"]["memberId"] == member.member_id

    # Verify DB record
    record = db_session.query(MemberSlack).filter_by(slack_team_id="T_PROD", slack_user_id="U_SWAG_123").first()
    assert record is not None
    assert record.member_id == member.member_id
    assert record.slack_display_name == "Swag"


def test_confirm_slack_link_invalid_token(client: TestClient) -> None:
    """Verify POST /v2/auth/slack/confirm-link rejects non-temp tokens with 400."""
    wrong_token = create_access_token(data={"sub": "U123", "role": "member"})
    res = client.post(
        "/v2/auth/slack/confirm-link",
        json={"tempToken": wrong_token, "memberId": 1},
    )
    assert res.status_code == 400
    assert res.json()["errorCode"] == 4010


def test_confirm_slack_link_member_not_found(client: TestClient) -> None:
    """Verify POST /v2/auth/slack/confirm-link returns 404 when member ID does not exist."""
    temp_token = create_access_token(
        data={
            "sub": "U_999",
            "team_id": "T_PROD",
            "type": "slack_temp_link",
        }
    )
    res = client.post(
        "/v2/auth/slack/confirm-link",
        json={"tempToken": temp_token, "memberId": 99999},
    )
    assert res.status_code == 404
    assert res.json()["errorCode"] == 2001


def test_confirm_slack_link_already_claimed_by_another_user_409(client: TestClient, db_session: Session) -> None:
    """Verify POST /v2/auth/slack/confirm-link returns 409 when target member is already linked to another Slack user."""
    member = Member(f3_name="ExistingLinkedMember")
    db_session.add(member)
    db_session.flush()

    # User A is already linked to this member
    db_session.add(
        MemberSlack(
            member_id=member.member_id,
            slack_team_id="T_PROD",
            slack_user_id="U_USER_A",
            slack_display_name="UserA",
        )
    )
    db_session.commit()

    # User B tries to link to the same member
    temp_token_b = create_access_token(
        data={
            "sub": "U_USER_B",
            "team_id": "T_PROD",
            "type": "slack_temp_link",
        }
    )
    res = client.post(
        "/v2/auth/slack/confirm-link",
        json={"tempToken": temp_token_b, "memberId": member.member_id},
    )
    assert res.status_code == 409
    assert res.json()["errorCode"] == 2004
    assert "already linked to another Slack account" in res.json()["errorMessage"]


def test_confirm_slack_link_user_already_linked_different_member_409(client: TestClient, db_session: Session) -> None:
    """Verify POST /v2/auth/slack/confirm-link returns 409 when the Slack user is already linked to a different member."""
    m1 = Member(f3_name="FirstMember")
    m2 = Member(f3_name="SecondMember")
    db_session.add_all([m1, m2])
    db_session.flush()

    # User is already linked to m1
    db_session.add(
        MemberSlack(
            member_id=m1.member_id,
            slack_team_id="T_PROD",
            slack_user_id="U_SWITCH_ATTEMPT",
            slack_display_name="User",
        )
    )
    db_session.commit()

    # User tries to link to m2
    temp_token = create_access_token(
        data={
            "sub": "U_SWITCH_ATTEMPT",
            "team_id": "T_PROD",
            "type": "slack_temp_link",
        }
    )
    res = client.post(
        "/v2/auth/slack/confirm-link",
        json={"tempToken": temp_token, "memberId": m2.member_id},
    )
    assert res.status_code == 409
    assert res.json()["errorCode"] == 2004
    assert "already linked to a different member profile" in res.json()["errorMessage"]


def test_get_current_user_profile_member_success(client: TestClient, db_session: Session) -> None:
    """Verify GET /v2/auth/me returns active member profile."""
    member = Member(f3_name="Splinter")
    db_session.add(member)
    db_session.commit()

    token = create_access_token(
        data={"sub": "U_SPLINTER", "member_id": member.member_id, "f3_name": "Splinter", "role": "member"}
    )
    res = client.get("/v2/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    data = res.json()
    assert data["memberId"] == member.member_id
    assert data["f3Name"] == "Splinter"
    assert data["role"] == "member"


def test_get_current_user_profile_admin_success(client: TestClient, db_session: Session) -> None:
    """Verify GET /v2/auth/me returns admin profile when user has admin role in token."""
    member = Member(member_id=1, f3_name="Splinter")
    db_session.add(member)
    db_session.commit()

    token = create_access_token(
        data={
            "sub": "U_SPLINTER",
            "member_id": 1,
            "f3_name": "Splinter",
            "role": "admin",
            "roles": ["admin", "member"],
        }
    )
    res = client.get("/v2/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    data = res.json()
    assert data["memberId"] == 1
    assert data["f3Name"] == "Splinter"
    assert data["role"] == "admin"
    assert data["roles"] == ["admin", "member"]


def test_slack_login_with_member_role_admin_grants_admin_jwt(client: TestClient, db_session: Session) -> None:
    """Verify Slack user whose member has 'admin' in MEMBER_ROLE receives admin role in JWT and profile."""
    member = Member(member_id=1, f3_name="Splinter")
    db_session.add(member)
    db_session.flush()

    db_session.add(
        MemberSlack(
            member_id=member.member_id,
            slack_team_id="T_PROD",
            slack_user_id="U_ADMIN_1",
            slack_display_name="Splinter",
        )
    )
    db_session.add(MemberRole(member_id=member.member_id, role="admin", granted_by=member.member_id))
    db_session.commit()

    token_resp = MagicMock()
    token_resp.read.return_value = b'{"ok": true, "access_token": "xoxp-123", "id_token": "a.eyJzdWIiOiAiVV9BRE1JTl8xIiwgImh0dHBzOi8vc2xhY2suY29tL3RlYW1faWQiOiAiVF9QUk9EIiwgImh0dHBzOi8vc2xhY2suY29tL3VzZXJfaWQiOiAiVV9BRE1JTl8xIiwgIm5hbWUiOiAiU3BsaW50ZXIifQ==.c"}'
    token_resp.__enter__.return_value = token_resp

    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", return_value=token_resp):
        mock_settings.return_value.slack_client_id = "client_id"
        mock_settings.return_value.slack_client_secret = "client_secret"
        mock_settings.return_value.slack_allowed_team_id = "T_PROD"

        res = client.post("/v2/auth/slack", json={"code": "valid_code", "redirectUri": "http://localhost/callback"})
        assert res.status_code == 200
        data = res.json()
        assert data["isLinked"] is True
        assert data["user"]["role"] == "admin"
        assert "admin" in data["user"]["roles"]
        assert "member" in data["user"]["roles"]
        assert decode_access_token(data["accessToken"])["type"] == "access"


def test_get_current_user_profile_missing_token_401(client: TestClient) -> None:
    """Verify GET /v2/auth/me returns 401 without Bearer token."""
    res = client.get("/v2/auth/me")
    assert res.status_code == 401
    assert res.json()["errorCode"] == 4010


def _make_urlopen_mock(payload: dict[str, object]) -> MagicMock:
    """Create a context-manager MagicMock simulating urllib.request.urlopen JSON response."""
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


def test_deprecated_oauth_endpoint_sets_deprecation_header_and_openapi_flag(
    client: TestClient,
) -> None:
    """Verify legacy POST /v2/auth/slack is marked deprecated in OpenAPI and sets Deprecation header."""
    openapi = client.get("/openapi.json").json()
    assert openapi["paths"]["/v2/auth/slack"]["post"]["deprecated"] is True

    token_resp = _make_urlopen_mock(
        {
            "ok": True,
            "access_token": "xoxp-123",
            "id_token": "a.eyJzdWIiOiAiVV9URVNUIiwgImh0dHBzOi8vc2xhY2suY29tL3RlYW1faWQiOiAiVF9QUk9EIiwgImh0dHBzOi8vc2xhY2suY29tL3VzZXJfaWQiOiAiVV9URVNUIiwgIm5hbWUiOiAiRGluZ28ifQ==.c",
        }
    )
    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", return_value=token_resp):
        mock_settings.return_value.slack_client_id = "cid"
        mock_settings.return_value.slack_client_secret = "csecret"
        mock_settings.return_value.slack_allowed_team_id = "T_PROD"
        mock_settings.return_value.slack_bot_token = None

        res = client.post(
            "/v2/auth/slack",
            json={"code": "legacy_code", "redirectUri": "https://f3rva.org/auth/slack/callback"},
        )
        assert res.status_code == 200
        assert res.headers.get("Deprecation") == "true"


def test_request_and_verify_code_linked_member_full_flow(
    client: TestClient, db_session: Session
) -> None:
    """Verify end-to-end Slack DM 6-digit code login for an already-linked admin member."""
    member = Member(member_id=10, f3_name="Splinter")
    db_session.add(member)
    db_session.flush()
    db_session.add(
        MemberSlack(
            member_id=member.member_id,
            slack_team_id="T_RVA",
            slack_user_id="U_SPLINTER",
            slack_display_name="OldName",
        )
    )
    db_session.add(MemberRole(member_id=member.member_id, role="admin", granted_by=member.member_id))
    # Add stale expired code row for another user to verify opportunistic cleanup
    stale_time = datetime.datetime.now(datetime.UTC).replace(tzinfo=None) - datetime.timedelta(hours=3)
    db_session.add(
        SlackLoginCode(
            email_normalized="stale@example.com",
            code_hash="deadbeef",
            created_at=stale_time,
            expires_at=stale_time,
        )
    )
    db_session.commit()

    lookup_resp = _make_urlopen_mock(
        {
            "ok": True,
            "user": {
                "id": "U_SPLINTER",
                "team_id": "T_RVA",
                "deleted": False,
                "is_bot": False,
                "profile": {
                    "display_name": "Splinter",
                    "real_name": "Master Splinter",
                    "email": "splinter@f3rva.org",
                },
            },
        }
    )
    dm_resp = _make_urlopen_mock({"ok": True, "ts": "1234.5678"})

    sent_dm_payloads: list[dict[str, str]] = []

    def fake_urlopen(req: object, timeout: int = 10) -> MagicMock:
        url = getattr(req, "full_url", "")
        if "users.lookupByEmail" in url:
            return lookup_resp
        raw_data = getattr(req, "data", b"{}")
        sent_dm_payloads.append(json.loads(raw_data.decode("utf-8")))
        return dm_resp

    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", side_effect=fake_urlopen):
        mock_settings.return_value.slack_bot_token = "xoxb-test-token"
        mock_settings.return_value.slack_allowed_team_id = "T_RVA"
        mock_settings.return_value.jwt_secret_key = "test-jwt-secret-key-for-unit-testing-32-chars-long"
        mock_settings.return_value.backblast_url_prefix = "https://dev.f3rva.org"

        req_res = client.post(
            "/v2/auth/slack/request-code",
            json={"email": "  Splinter@F3RVA.org  "},
        )
        assert req_res.status_code == 200
        req_body = req_res.json()
        assert req_body["expiresIn"] == 600
        assert req_body["resendCooldownSeconds"] == 60

        # Stale row should have been cleaned up
        stale_row = db_session.execute(
            select(SlackLoginCode).where(SlackLoginCode.email_normalized == "stale@example.com")
        ).scalar_one_or_none()
        assert stale_row is None

        # Extract 6-digit code from mocked Slack DM payload and ensure DB stores HMAC, not raw code
        assert len(sent_dm_payloads) == 1
        assert sent_dm_payloads[0]["channel"] == "U_SPLINTER"
        assert "<https://dev.f3rva.org|dev.f3rva.org>" in sent_dm_payloads[0]["text"]
        match = re.search(r"```\n(\d{6})\n```", sent_dm_payloads[0]["text"])
        assert match is not None
        code = match.group(1)

        stored_row = db_session.execute(
            select(SlackLoginCode).where(SlackLoginCode.email_normalized == "splinter@f3rva.org")
        ).scalar_one_or_none()
        assert stored_row is not None
        assert stored_row.code_hash != code
        assert len(stored_row.code_hash) == 64

        # Verify code succeeds and returns 60-day admin JWT
        verify_res = client.post(
            "/v2/auth/slack/verify-code",
            json={"email": "SPLINTER@f3rva.org", "code": code},
        )
        assert verify_res.status_code == 200
        verify_data = verify_res.json()
        assert verify_data["isLinked"] is True
        assert verify_data["accessToken"] is not None
        assert verify_data["expiresIn"] == 5184000
        assert verify_data["user"]["f3Name"] == "Splinter"
        assert verify_data["user"]["role"] == "admin"
        assert "admin" in verify_data["user"]["roles"]

        # Single-use enforcement: replaying the same code fails with 400
        replay_res = client.post(
            "/v2/auth/slack/verify-code",
            json={"email": "splinter@f3rva.org", "code": code},
        )
        assert replay_res.status_code == 400
        assert replay_res.json()["errorCode"] == 4011


def test_request_and_verify_code_unlinked_member_then_confirm_link(
    client: TestClient, db_session: Session
) -> None:
    """Verify unlinked Slack user verifies DM code, gets suggested F3 member, and confirms link."""
    member = Member(member_id=25, f3_name="Dingo")
    db_session.add(member)
    db_session.commit()

    lookup_resp = _make_urlopen_mock(
        {
            "ok": True,
            "user": {
                "id": "U_DINGO",
                "team_id": "T_RVA",
                "deleted": False,
                "is_bot": False,
                "profile": {
                    "display_name": "Dingo",
                    "real_name": "John Doe",
                },
            },
        }
    )
    dm_resp = _make_urlopen_mock({"ok": True, "ts": "999.111"})
    captured_codes: list[str] = []

    def fake_urlopen(req: object, timeout: int = 10) -> MagicMock:
        url = getattr(req, "full_url", "")
        if "users.lookupByEmail" in url:
            return lookup_resp
        body = json.loads(getattr(req, "data", b"{}").decode("utf-8"))
        m = re.search(r"```\n(\d{6})\n```", body["text"])
        if m:
            captured_codes.append(m.group(1))
        return dm_resp

    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", side_effect=fake_urlopen):
        mock_settings.return_value.slack_bot_token = "xoxb-test-token"
        mock_settings.return_value.slack_allowed_team_id = "T_RVA"
        mock_settings.return_value.jwt_secret_key = "test-jwt-secret-key-for-unit-testing-32-chars-long"
        mock_settings.return_value.backblast_url_prefix = "https://dev.f3rva.org"

        res1 = client.post("/v2/auth/slack/request-code", json={"email": "dingo@f3rva.org"})
        assert res1.status_code == 200
        assert len(captured_codes) == 1

        res2 = client.post(
            "/v2/auth/slack/verify-code",
            json={"email": "dingo@f3rva.org", "code": captured_codes[0]},
        )
        assert res2.status_code == 200
        data2 = res2.json()
        assert data2["isLinked"] is False
        assert data2["suggestedMember"]["memberId"] == 25
        assert data2["suggestedMember"]["f3Name"] == "Dingo"
        assert data2["tempToken"] is not None

        res3 = client.post(
            "/v2/auth/slack/confirm-link",
            json={"tempToken": data2["tempToken"], "memberId": 25},
        )
        assert res3.status_code == 200
        data3 = res3.json()
        assert data3["isLinked"] is True
        assert data3["user"]["memberId"] == 25
        assert data3["accessToken"] is not None


def test_request_code_anti_enumeration_and_cooldown_parity(
    client: TestClient, db_session: Session
) -> None:
    """Verify unknown emails return generic 200 without DM and enforce the same 60s 429 cooldown."""
    not_found_resp = _make_urlopen_mock({"ok": False, "error": "users_not_found"})

    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", return_value=not_found_resp) as mock_urlopen:
        mock_settings.return_value.slack_bot_token = "xoxb-test-token"
        mock_settings.return_value.slack_allowed_team_id = "T_RVA"
        mock_settings.return_value.jwt_secret_key = "test-jwt-secret-key-for-unit-testing-32-chars-long"
        mock_settings.return_value.backblast_url_prefix = "https://dev.f3rva.org"

        res = client.post("/v2/auth/slack/request-code", json={"email": "stranger@example.com"})
        assert res.status_code == 200
        # Only lookupByEmail was called, never chat.postMessage
        assert mock_urlopen.call_count == 1

        # Immediate second request hits 429 cooldown without calling Slack again
        res_cooldown = client.post("/v2/auth/slack/request-code", json={"email": "stranger@example.com"})
        assert res_cooldown.status_code == 429
        assert res_cooldown.json()["errorCode"] == 4029
        assert mock_urlopen.call_count == 1

        # Verify endpoint rejects sentinel row cleanly
        verify_res = client.post(
            "/v2/auth/slack/verify-code",
            json={"email": "stranger@example.com", "code": "000000"},
        )
        assert verify_res.status_code == 400
        assert verify_res.json()["errorCode"] == 4011


def test_request_code_overwrites_after_cooldown_and_rejects_wrong_team_or_deleted(
    client: TestClient, db_session: Session
) -> None:
    """Verify deleted/wrong-team Slack accounts do not receive DMs and expired cooldown allows resend."""
    past = datetime.datetime.now(datetime.UTC).replace(tzinfo=None) - datetime.timedelta(seconds=90)
    db_session.add(
        SlackLoginCode(
            email_normalized="wrongteam@example.com",
            code_hash="oldhash",
            slack_user_id="U_OLD",
            slack_team_id="T_RVA",
            attempts=2,
            created_at=past,
            expires_at=past + datetime.timedelta(minutes=10),
        )
    )
    db_session.commit()

    wrong_team_resp = _make_urlopen_mock(
        {
            "ok": True,
            "user": {
                "id": "U_OTHER",
                "team_id": "T_OTHER_WORKSPACE",
                "deleted": False,
                "is_bot": False,
                "profile": {"display_name": "Visitor"},
            },
        }
    )

    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", return_value=wrong_team_resp) as mock_urlopen:
        mock_settings.return_value.slack_bot_token = "xoxb-test-token"
        mock_settings.return_value.slack_allowed_team_id = "T_RVA"
        mock_settings.return_value.jwt_secret_key = "test-jwt-secret-key-for-unit-testing-32-chars-long"
        mock_settings.return_value.backblast_url_prefix = "https://dev.f3rva.org"

        res = client.post("/v2/auth/slack/request-code", json={"email": "wrongteam@example.com"})
        assert res.status_code == 200
        assert mock_urlopen.call_count == 1

        row = db_session.execute(
            select(SlackLoginCode).where(SlackLoginCode.email_normalized == "wrongteam@example.com")
        ).scalar_one()
        assert row.slack_user_id is None
        assert row.code_hash == ""


def test_verify_code_brute_force_lockout_and_expiration(
    client: TestClient, db_session: Session
) -> None:
    """Verify 5 wrong attempts invalidate a valid code and expired codes are rejected."""
    from src.services.slack_auth_service import SlackAuthService

    secret = "test-jwt-secret-key-for-unit-testing-32-chars-long"
    now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)

    db_session.add(
        SlackLoginCode(
            email_normalized="pax@f3rva.org",
            code_hash=SlackAuthService._hash_login_code(secret, "pax@f3rva.org", "654321"),
            slack_user_id="U_PAX",
            slack_team_id="T_RVA",
            slack_display_name="Pax",
            attempts=0,
            created_at=now,
            expires_at=now + datetime.timedelta(minutes=10),
        )
    )
    db_session.add(
        SlackLoginCode(
            email_normalized="expired@f3rva.org",
            code_hash=SlackAuthService._hash_login_code(secret, "expired@f3rva.org", "111222"),
            slack_user_id="U_EXP",
            slack_team_id="T_RVA",
            slack_display_name="Exp",
            attempts=0,
            created_at=now - datetime.timedelta(minutes=15),
            expires_at=now - datetime.timedelta(minutes=5),
        )
    )
    db_session.commit()

    with patch("src.services.slack_auth_service.get_settings") as mock_settings:
        mock_settings.return_value.jwt_secret_key = secret

        # Expired code rejected even when digits match
        exp_res = client.post(
            "/v2/auth/slack/verify-code",
            json={"email": "expired@f3rva.org", "code": "111222"},
        )
        assert exp_res.status_code == 400
        assert exp_res.json()["errorCode"] == 4011

        # 5 wrong attempts exhaust the challenge
        for _ in range(5):
            bad_res = client.post(
                "/v2/auth/slack/verify-code",
                json={"email": "pax@f3rva.org", "code": "000000"},
            )
            assert bad_res.status_code == 400

        # 6th attempt with the ACTUAL valid code must now fail because the challenge was wiped
        locked_res = client.post(
            "/v2/auth/slack/verify-code",
            json={"email": "pax@f3rva.org", "code": "654321"},
        )
        assert locked_res.status_code == 400
        assert locked_res.json()["errorCode"] == 4011


def test_request_code_error_handling_missing_token_missing_scope_and_dm_failure(
    client: TestClient, db_session: Session
) -> None:
    """Verify 500 on missing bot token/scope and 502 on DM failure without persisting cooldown."""
    with patch("src.services.slack_auth_service.get_settings") as mock_settings:
        mock_settings.return_value.slack_bot_token = None
        mock_settings.return_value.jwt_secret_key = "secret"
        res_no_token = client.post("/v2/auth/slack/request-code", json={"email": "a@b.com"})
        assert res_no_token.status_code == 500
        assert res_no_token.json()["errorCode"] == 5001

    missing_scope_resp = _make_urlopen_mock({"ok": False, "error": "missing_scope"})
    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", return_value=missing_scope_resp):
        mock_settings.return_value.slack_bot_token = "xoxb-test"
        mock_settings.return_value.jwt_secret_key = "secret"
        res_scope = client.post("/v2/auth/slack/request-code", json={"email": "a@b.com"})
        assert res_scope.status_code == 500
        assert res_scope.json()["errorCode"] == 5001

    lookup_ok = _make_urlopen_mock(
        {
            "ok": True,
            "user": {"id": "U_1", "team_id": "T_1", "deleted": False, "is_bot": False},
        }
    )
    dm_fail = _make_urlopen_mock({"ok": False, "error": "channel_not_found"})

    def fail_on_dm(req: object, timeout: int = 10) -> MagicMock:
        if "users.lookupByEmail" in getattr(req, "full_url", ""):
            return lookup_ok
        return dm_fail

    with patch("src.services.slack_auth_service.get_settings") as mock_settings, \
         patch("urllib.request.urlopen", side_effect=fail_on_dm):
        mock_settings.return_value.slack_bot_token = "xoxb-test"
        mock_settings.return_value.slack_allowed_team_id = "T_1"
        mock_settings.return_value.jwt_secret_key = "secret"

        res_dm_fail = client.post("/v2/auth/slack/request-code", json={"email": "a@b.com"})
        assert res_dm_fail.status_code == 502
        assert res_dm_fail.json()["errorCode"] == 5002

        # Ensure failed DM did not lock user into a cooldown row
        row = db_session.execute(
            select(SlackLoginCode).where(SlackLoginCode.email_normalized == "a@b.com")
        ).scalar_one_or_none()
        assert row is None


def test_temp_link_token_rejected_on_protected_endpoints_but_accepted_for_confirm_link(
    client: TestClient, db_session: Session
) -> None:
    """Verify slack_temp_link tokens are rejected with 401 on normal API endpoints."""
    member = Member(f3_name="Swag")
    ao = AO(description="Dogpile", slug="dogpile")
    db_session.add_all([member, ao])
    db_session.commit()

    temp_token = create_access_token(
        data={
            "sub": "U_SWAG_TEMP",
            "team_id": "T_PROD",
            "display_name": "Swag",
            "real_name": "Dave",
            "email": "swag@example.com",
            "type": "slack_temp_link",
        }
    )
    headers = {"Authorization": f"Bearer {temp_token}"}

    workout_res = client.post(
        "/v2/workouts",
        json={
            "title": "Test Backblast",
            "workoutDate": "2026-12-01",
            "ao": {"aoId": ao.ao_id},
            "qs": ["Swag"],
            "pax": ["Swag"],
            "body": "<p>Solid beatdown</p>",
        },
        headers=headers,
    )
    assert workout_res.status_code == 401
    assert workout_res.json()["errorCode"] == 4010

    me_res = client.get("/v2/auth/me", headers=headers)
    assert me_res.status_code == 401
    assert me_res.json()["errorCode"] == 4010

    admin_res = client.get("/v2/admin/aliases/requests", headers=headers)
    assert admin_res.status_code == 401
    assert admin_res.json()["errorCode"] == 4010

    # Confirm the exact same temp_token still works for its intended confirm-link flow
    confirm_res = client.post(
        "/v2/auth/slack/confirm-link",
        json={"tempToken": temp_token, "memberId": member.member_id},
    )
    assert confirm_res.status_code == 200
    session_token = confirm_res.json()["accessToken"]
    assert decode_access_token(session_token)["type"] == "access"

