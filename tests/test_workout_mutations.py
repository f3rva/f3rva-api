"""Unit and Integration Tests for Structured Workout Additions and Protected Deletions."""

from __future__ import annotations

import datetime
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from src.models.workout import AO, Member, Workout, WorkoutAO, WorkoutDetails, WorkoutPax, WorkoutQ
from src.utils.security import create_access_token


@pytest.fixture
def auth_headers() -> dict[str, str]:
    """Generate default test bearer auth headers for Dingo."""
    token = create_access_token(data={"sub": "U12345", "member_id": 1, "f3_name": "Dingo", "role": "member"})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin_headers() -> dict[str, str]:
    """Generate admin test bearer auth headers."""
    token = create_access_token(data={"sub": "admin", "member_id": 1, "role": "admin"})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def mock_slack_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure no live Slack notifications are ever dispatched during workout mutation tests."""
    monkeypatch.setattr(
        "src.services.workout_mutation_service.SlackNotificationService.post_backblast_summary",
        lambda *args, **kwargs: "1729946793.000200",
    )
    monkeypatch.setattr(
        "src.services.workout_mutation_service.SlackNotificationService.update_backblast_summary",
        lambda *args, **kwargs: True,
    )


def test_add_workout_with_aos_objects(client: TestClient, db_session: Session, auth_headers: dict[str, str]) -> None:
    """Verify POST /v2/workouts creates workout with structured AO objects (name and slug)."""
    payload = {
        "title": "Beatdown at First Watch",
        "workoutDate": "2026-08-07",
        "qic": "Dingo, Lab Rat",
        "pax": "Dingo, Lab Rat, Splinter, Swag",
        "aos": [
            {"name": "First Watch", "slug": "first-watch"},
            {"name": "Spider Run", "slug": "spider-run"},
        ],
        "body": "<p>100 burpees and 5 miles.</p>",
        "url": "https://f3rva.org/2026/08/07/beatdown-at-first-watch",
        "author": "Dingo",
        "slug": "beatdown-at-first-watch",
    }
    response = client.post("/v2/workouts", json=payload, headers=auth_headers)
    assert response.status_code == 201
    data = response.json()
    assert "id" in data
    workout_id = data["id"]

    # Verify persisted records in DB
    w = db_session.query(Workout).filter(Workout.workout_id == workout_id).first()
    assert w is not None
    assert w.title == "Beatdown at First Watch"
    assert w.workout_date == datetime.date(2026, 8, 7)

    # Details
    det = db_session.query(WorkoutDetails).filter(WorkoutDetails.workout_id == workout_id).first()
    assert det is not None
    assert det.html_content == "<p>100 burpees and 5 miles.</p>"

    # Qs (2)
    qs = db_session.query(WorkoutQ).filter(WorkoutQ.workout_id == workout_id).all()
    assert len(qs) == 2

    # PAX (4)
    pax = db_session.query(WorkoutPax).filter(WorkoutPax.workout_id == workout_id).all()
    assert len(pax) == 4

    # AOs (2) and verify slug was persisted
    aos = db_session.query(WorkoutAO).filter(WorkoutAO.workout_id == workout_id).all()
    assert len(aos) == 2

    first_watch = db_session.query(AO).filter(AO.description == "First Watch").first()
    assert first_watch is not None
    assert first_watch.slug == "first-watch"


def test_add_workout_with_list_inputs(client: TestClient, db_session: Session, auth_headers: dict[str, str]) -> None:
    """Verify POST /v2/workouts creates workout when Qs, PAX are lists and AO has auto-derived slug."""
    payload = {
        "title": "Dogpile Ruck",
        "workoutDate": "20260805",
        "qic": ["Splinter"],
        "pax": ["Splinter", "Lab Rat"],
        "aos": [{"name": "Dogpile"}],
    }
    response = client.post("/v2/workouts", json=payload, headers=auth_headers)
    assert response.status_code == 201
    data = response.json()
    workout_id = data["id"]

    w = db_session.query(Workout).filter(Workout.workout_id == workout_id).first()
    assert w is not None
    assert w.workout_date == datetime.date(2026, 8, 5)

    aos = db_session.query(WorkoutAO).filter(WorkoutAO.workout_id == workout_id).all()
    assert len(aos) == 1

    dogpile = db_session.query(AO).filter(AO.description == "Dogpile").first()
    assert dogpile is not None
    assert dogpile.slug == "dogpile"


def test_add_workout_date_formats(client: TestClient, db_session: Session, auth_headers: dict[str, str]) -> None:
    """Verify POST /v2/workouts accepts varied valid date strings."""
    for date_str, expected in [
        ("08/07/2026", datetime.date(2026, 8, 7)),
        ("August 7, 2026", datetime.date(2026, 8, 7)),
    ]:
        payload = {
            "title": "Format Test",
            "workoutDate": date_str,
            "qic": ["Dingo"],
            "pax": ["Dingo"],
            "aos": [{"name": "Gridiron", "slug": "gridiron"}],
        }
        res = client.post("/v2/workouts", json=payload, headers=auth_headers)
        assert res.status_code == 201
        w = db_session.query(Workout).filter(Workout.workout_id == res.json()["id"]).first()
        assert w is not None
        assert w.workout_date == expected


def test_add_workout_invalid_date_rejected(client: TestClient, auth_headers: dict[str, str]) -> None:
    """Verify POST /v2/workouts rejects invalid date format with 400."""
    payload = {
        "title": "Invalid Date Test",
        "workoutDate": "NotADate",
        "qic": ["Dingo"],
        "pax": ["Dingo"],
        "aos": [{"name": "Gridiron"}],
    }
    res = client.post("/v2/workouts", json=payload, headers=auth_headers)
    assert res.status_code == 400
    assert res.json()["errorCode"] == 1002


def test_add_workout_future_date_rejected(client: TestClient, auth_headers: dict[str, str]) -> None:
    """Verify POST /v2/workouts rejects future date with 400."""
    tomorrow = datetime.date.today() + datetime.timedelta(days=1)
    payload = {
        "title": "Future Test",
        "workoutDate": tomorrow.isoformat(),
        "qic": ["Dingo"],
        "pax": ["Dingo"],
        "aos": [{"name": "Gridiron"}],
    }
    res = client.post("/v2/workouts", json=payload, headers=auth_headers)
    assert res.status_code == 400
    assert res.json()["errorCode"] == 1003


def test_add_workout_duplicate_date_and_slug_rejected(client: TestClient, auth_headers: dict[str, str]) -> None:
    """Verify POST /v2/workouts rejects duplicate date and slug with HTTP 409."""
    payload = {
        "title": "Initial Beatdown",
        "workoutDate": "2026-08-01",
        "qic": ["Dingo"],
        "pax": ["Dingo"],
        "aos": [{"name": "Gridiron"}],
        "slug": "initial-beatdown",
    }
    res1 = client.post("/v2/workouts", json=payload, headers=auth_headers)
    assert res1.status_code == 201

    # Attempt second insertion with same date and slug
    res2 = client.post("/v2/workouts", json=payload, headers=auth_headers)
    assert res2.status_code == 409
    assert res2.json()["errorCode"] == 1007
    assert "already exists" in res2.json()["errorMessage"]


def test_add_workout_missing_required_entities_rejected(client: TestClient, auth_headers: dict[str, str]) -> None:
    """Verify POST /v2/workouts rejects empty Qs, PAX, or AOs."""
    base_payload = {
        "title": "Test",
        "workoutDate": "2026-08-01",
        "qic": ["Dingo"],
        "pax": ["Dingo"],
        "aos": [{"name": "Gridiron"}],
    }

    # Missing Qs
    p1 = base_payload.copy()
    p1["qic"] = []
    res1 = client.post("/v2/workouts", json=p1, headers=auth_headers)
    assert res1.status_code == 400
    assert res1.json()["errorCode"] == 1004

    # Missing PAX
    p2 = base_payload.copy()
    p2["pax"] = []
    res2 = client.post("/v2/workouts", json=p2, headers=auth_headers)
    assert res2.status_code == 400
    assert res2.json()["errorCode"] == 1005

    # Missing AOs
    p3 = base_payload.copy()
    p3["aos"] = []
    res3 = client.post("/v2/workouts", json=p3, headers=auth_headers)
    assert res3.status_code == 422 or res3.status_code == 400


def test_add_workout_unauthorized_without_token(client: TestClient) -> None:
    """Verify POST /v2/workouts returns 401 when token is missing."""
    res = client.post("/v2/workouts", json={"title": "No Token"})
    assert res.status_code == 401


def test_delete_workout_success_with_bearer_token(client: TestClient, db_session: Session, auth_headers: dict[str, str], admin_headers: dict[str, str]) -> None:
    """Verify DELETE /v2/workouts/{id} removes workout and all child records when authenticated."""
    # First create a workout
    create_res = client.post(
        "/v2/workouts",
        json={
            "title": "To Delete",
            "workoutDate": "2026-08-01",
            "qic": ["Dingo"],
            "pax": ["Dingo", "Lab Rat"],
            "aos": [{"name": "Gridiron"}],
            "body": "<p>Content</p>",
        },
        headers=auth_headers,
    )
    assert create_res.status_code == 201
    workout_id = create_res.json()["id"]

    # Delete with admin bearer token
    delete_res = client.delete(
        f"/v2/workouts/{workout_id}",
        headers=admin_headers,
    )
    assert delete_res.status_code == 200
    assert delete_res.json()["workoutId"] == workout_id

    # Verify deleted from DB
    assert db_session.query(Workout).filter(Workout.workout_id == workout_id).first() is None
    assert db_session.query(WorkoutDetails).filter(WorkoutDetails.workout_id == workout_id).first() is None
    assert db_session.query(WorkoutAO).filter(WorkoutAO.workout_id == workout_id).first() is None
    assert db_session.query(WorkoutQ).filter(WorkoutQ.workout_id == workout_id).first() is None
    assert db_session.query(WorkoutPax).filter(WorkoutPax.workout_id == workout_id).first() is None


def test_delete_workout_unauthorized_without_token(client: TestClient) -> None:
    """Verify DELETE /v2/workouts/{id} returns 401 without Bearer token."""
    res = client.delete("/v2/workouts/101")
    assert res.status_code == 401
    assert res.json()["errorCode"] == 4010


def test_delete_workout_forbidden_for_non_admin_member(client: TestClient, auth_headers: dict[str, str]) -> None:
    """Verify DELETE /v2/workouts/{id} returns 403 when called with non-admin member token."""
    res = client.delete("/v2/workouts/101", headers=auth_headers)
    assert res.status_code == 403
    assert res.json()["errorCode"] == 4003


def test_delete_workout_not_found_404(client: TestClient, admin_headers: dict[str, str]) -> None:
    """Verify DELETE /v2/workouts/99999 returns 404 for non-existent workout."""
    res = client.delete("/v2/workouts/99999", headers=admin_headers)
    assert res.status_code == 404
    assert res.json()["errorCode"] == 1001


def test_update_workout_success(client: TestClient, db_session: Session, auth_headers: dict[str, str]) -> None:
    """Verify PUT /v2/workouts/{id} successfully updates workout and replaces attendee records."""
    # 1. Create original workout by Dingo
    create_res = client.post(
        "/v2/workouts",
        json={
            "title": "Initial Beatdown",
            "workoutDate": "2026-08-01",
            "qic": "Dingo",
            "pax": "Dingo, Lab Rat",
            "aos": [{"name": "First Watch", "slug": "first-watch"}],
            "body": "<p>Initial Body</p>",
            "url": "https://f3rva.org/2026/08/01/initial-beatdown",
            "author": "Dingo",
            "slug": "initial-beatdown",
        },
        headers=auth_headers,
    )
    assert create_res.status_code == 201
    workout_id = create_res.json()["id"]

    # 2. Update workout with revised details (as author Dingo)
    update_payload = {
        "title": "Updated Beatdown",
        "workoutDate": "2026-08-02",
        "qic": ["Splinter", "Swag"],
        "pax": ["Splinter", "Swag", "Bleeder"],
        "aos": [{"name": "Spider Run", "slug": "spider-run"}],
        "body": "<p>Updated Body with 100 Merkins</p>",
        "url": "https://f3rva.org/2026/08/02/updated-beatdown",
        "author": "Splinter",
        "slug": "updated-beatdown",
    }
    update_res = client.put(f"/v2/workouts/{workout_id}", json=update_payload, headers=auth_headers)
    assert update_res.status_code == 200
    data = update_res.json()
    assert data["id"] == workout_id

    # 3. Verify DB record updates (original author Dingo is retained)
    w = db_session.query(Workout).filter(Workout.workout_id == workout_id).first()
    assert w is not None
    assert w.title == "Updated Beatdown"
    assert w.workout_date == datetime.date(2026, 8, 2)
    assert w.author == "Dingo"
    assert w.slug == "updated-beatdown"
    assert w.backblast_url == "https://f3rva.org/2026/08/02/updated-beatdown"
    assert w.slack_message_ts == "1729946793.000200"

    # Details updated
    det = db_session.query(WorkoutDetails).filter(WorkoutDetails.workout_id == workout_id).first()
    assert det is not None
    assert det.html_content == "<p>Updated Body with 100 Merkins</p>"

    # Qs replaced (now 2 Qs: Splinter, Swag)
    qs = db_session.query(WorkoutQ).filter(WorkoutQ.workout_id == workout_id).all()
    assert len(qs) == 2

    # PAX replaced (now 3 attendees)
    pax = db_session.query(WorkoutPax).filter(WorkoutPax.workout_id == workout_id).all()
    assert len(pax) == 3

    # AOs replaced (now Spider Run)
    aos = db_session.query(WorkoutAO).filter(WorkoutAO.workout_id == workout_id).all()
    assert len(aos) == 1


def test_update_workout_forbidden_for_non_author(client: TestClient, auth_headers: dict[str, str]) -> None:
    """Verify PUT /v2/workouts/{id} rejects edits by a non-author, non-admin with 403."""
    # Create workout by Dingo
    create_res = client.post(
        "/v2/workouts",
        json={
            "title": "Dingo's Workout",
            "workoutDate": "2026-08-01",
            "qic": ["Dingo"],
            "pax": ["Dingo"],
            "aos": [{"name": "First Watch"}],
            "author": "Dingo",
        },
        headers=auth_headers,
    )
    assert create_res.status_code == 201
    workout_id = create_res.json()["id"]

    # Try to edit as Attila (not author, not admin)
    attila_token = create_access_token(data={"sub": "U999", "member_id": 999, "f3_name": "Attila", "role": "member"})
    attila_headers = {"Authorization": f"Bearer {attila_token}"}

    update_res = client.put(
        f"/v2/workouts/{workout_id}",
        json={
            "title": "Attila's Hijack",
            "workoutDate": "2026-08-01",
            "qic": ["Attila"],
            "pax": ["Attila"],
            "aos": [{"name": "First Watch"}],
        },
        headers=attila_headers,
    )
    assert update_res.status_code == 403
    assert update_res.json()["errorCode"] == 4003


def test_update_workout_not_found_404(client: TestClient, auth_headers: dict[str, str]) -> None:
    """Verify PUT /v2/workouts/99999 returns 404 for non-existent workout."""
    payload = {
        "title": "Non-existent",
        "workoutDate": "2026-08-01",
        "qic": ["Dingo"],
        "pax": ["Dingo"],
        "aos": [{"name": "Gridiron"}],
    }
    res = client.put("/v2/workouts/99999", json=payload, headers=auth_headers)
    assert res.status_code == 404
    assert res.json()["errorCode"] == 1001


def test_update_workout_validation_errors(client: TestClient, auth_headers: dict[str, str]) -> None:
    """Verify PUT /v2/workouts/{id} rejects invalid date and future dates."""
    # Create workout first
    create_res = client.post(
        "/v2/workouts",
        json={
            "title": "Validation Test",
            "workoutDate": "2026-08-01",
            "qic": ["Dingo"],
            "pax": ["Dingo"],
            "aos": [{"name": "Gridiron"}],
            "author": "Dingo",
        },
        headers=auth_headers,
    )
    assert create_res.status_code == 201
    workout_id = create_res.json()["id"]

    # Invalid date format
    res_invalid_date = client.put(
        f"/v2/workouts/{workout_id}",
        json={
            "title": "Validation Test",
            "workoutDate": "invalid-date",
            "qic": ["Dingo"],
            "pax": ["Dingo"],
            "aos": [{"name": "Gridiron"}],
        },
        headers=auth_headers,
    )
    assert res_invalid_date.status_code == 400
    assert res_invalid_date.json()["errorCode"] == 1002

    # Future date
    tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
    res_future = client.put(
        f"/v2/workouts/{workout_id}",
        json={
            "title": "Validation Test",
            "workoutDate": tomorrow,
            "qic": ["Dingo"],
            "pax": ["Dingo"],
            "aos": [{"name": "Gridiron"}],
        },
        headers=auth_headers,
    )
    assert res_future.status_code == 400
    assert res_future.json()["errorCode"] == 1003


def test_add_workout_auto_generates_url_from_settings_prefix(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    """Verify POST /v2/workouts generates backblast_url using configurable BACKBLAST_URL_PREFIX."""
    with patch("src.services.workout_mutation_service.get_settings") as mock_settings:
        mock_settings.return_value.backblast_url_prefix = "https://custom.f3rva.org/"
        payload = {
            "title": "Custom Domain Test",
            "workoutDate": "2026-08-09",
            "qic": ["Dingo"],
            "pax": ["Dingo"],
            "aos": [{"name": "Gridiron"}],
            "slug": "custom-domain-test",
        }
        res = client.post("/v2/workouts", json=payload, headers=auth_headers)
        assert res.status_code == 201
        wid = res.json()["id"]

        w = db_session.query(Workout).filter(Workout.workout_id == wid).first()
        assert w is not None
        assert w.backblast_url == "https://custom.f3rva.org/2026/08/09/custom-domain-test"


def test_add_workout_with_fngs_and_drs(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    """Verify adding a workout with separate PAX, FNGs, and DRs."""
    payload = {
        "title": "FNG and DR Welcome Beatdown",
        "workoutDate": "2026-08-10",
        "qic": ["Dingo"],
        "pax": ["Lab Rat"],
        "fngs": ["Sparky (FNG)"],
        "drs": ["Outlaw"],
        "aos": [{"name": "First Watch"}],
        "slug": "fng-and-dr-welcome-beatdown",
    }
    res = client.post("/v2/workouts", json=payload, headers=auth_headers)
    assert res.status_code == 201
    wid = res.json()["id"]

    # Verify Sparky was cleaned and registered as non-DR
    sparky = db_session.query(Member).filter(Member.f3_name == "Sparky").first()
    assert sparky is not None
    assert sparky.is_dr is False

    # Verify Outlaw was registered with is_dr = True
    outlaw = db_session.query(Member).filter(Member.f3_name == "Outlaw").first()
    assert outlaw is not None
    assert outlaw.is_dr is True

    # Verify WorkoutPax records
    sparky_pax = db_session.query(WorkoutPax).filter(
        WorkoutPax.workout_id == wid, WorkoutPax.member_id == sparky.member_id
    ).first()
    assert sparky_pax is not None
    assert sparky_pax.pax_type == "FNG"

    outlaw_pax = db_session.query(WorkoutPax).filter(
        WorkoutPax.workout_id == wid, WorkoutPax.member_id == outlaw.member_id
    ).first()
    assert outlaw_pax is not None
    assert outlaw_pax.pax_type == "DR"

    # Verify GET /v2/workouts/{id} reflects categorized attendees
    get_res = client.get(f"/v2/workouts/{wid}")
    assert get_res.status_code == 200
    data = get_res.json()
    assert data["paxCount"] == 3
    assert len(data["pax"]) == 1
    assert data["pax"][0]["f3Name"] == "Lab Rat"
    assert len(data["fngs"]) == 1
    assert data["fngs"][0]["f3Name"] == "Sparky"
    assert len(data["drs"]) == 1
    assert data["drs"][0]["f3Name"] == "Outlaw"


def test_former_fng_is_regular_pax_in_subsequent_workout(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    """Verify that an FNG from a prior workout is recorded as regular PAX in subsequent workouts."""
    # Workout 1: Rookie is FNG
    res1 = client.post(
        "/v2/workouts",
        json={
            "title": "First Workout",
            "workoutDate": "2026-08-01",
            "qic": ["Dingo"],
            "pax": ["Dingo"],
            "fngs": ["Rookie"],
            "aos": [{"name": "First Watch"}],
            "slug": "first-workout",
        },
        headers=auth_headers,
    )
    assert res1.status_code == 201

    rookie = db_session.query(Member).filter(Member.f3_name == "Rookie").first()
    assert rookie is not None
    assert rookie.is_dr is False

    # Workout 2: Rookie is regular PAX
    res2 = client.post(
        "/v2/workouts",
        json={
            "title": "Second Workout",
            "workoutDate": "2026-08-02",
            "qic": ["Dingo"],
            "pax": ["Rookie", "Dingo"],
            "aos": [{"name": "First Watch"}],
            "slug": "second-workout",
        },
        headers=auth_headers,
    )
    assert res2.status_code == 201
    wid2 = res2.json()["id"]

    rookie_pax_2 = db_session.query(WorkoutPax).filter(
        WorkoutPax.workout_id == wid2, WorkoutPax.member_id == rookie.member_id
    ).first()
    assert rookie_pax_2 is not None
    assert rookie_pax_2.pax_type == "PAX"


def test_dr_member_always_remains_dr(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    """Verify that a member flagged as DR always remains DR even if submitted in the regular pax field."""
    # Workout 1: Visitor is DR
    res1 = client.post(
        "/v2/workouts",
        json={
            "title": "Visitor Workout",
            "workoutDate": "2026-08-03",
            "qic": ["Dingo"],
            "drs": ["VisitorBob"],
            "aos": [{"name": "First Watch"}],
            "slug": "visitor-workout",
        },
        headers=auth_headers,
    )
    assert res1.status_code == 201

    visitor = db_session.query(Member).filter(Member.f3_name == "VisitorBob").first()
    assert visitor is not None
    assert visitor.is_dr is True

    # Workout 2: Author mistakenly puts VisitorBob in regular pax list
    res2 = client.post(
        "/v2/workouts",
        json={
            "title": "Subsequent Workout",
            "workoutDate": "2026-08-04",
            "qic": ["Dingo"],
            "pax": ["VisitorBob"],
            "aos": [{"name": "First Watch"}],
            "slug": "subsequent-workout",
        },
        headers=auth_headers,
    )
    assert res2.status_code == 201
    wid2 = res2.json()["id"]

    visitor_pax_2 = db_session.query(WorkoutPax).filter(
        WorkoutPax.workout_id == wid2, WorkoutPax.member_id == visitor.member_id
    ).first()
    assert visitor_pax_2 is not None
    assert visitor_pax_2.pax_type == "DR"


def test_update_workout_with_fngs_and_drs(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    """Verify updating a workout correctly replaces and categorizes PAX, FNGs, and DRs."""
    res1 = client.post(
        "/v2/workouts",
        json={
            "title": "Original Workout",
            "workoutDate": "2026-08-05",
            "qic": ["Dingo"],
            "pax": ["Lab Rat"],
            "aos": [{"name": "First Watch"}],
            "slug": "original-workout",
        },
        headers=auth_headers,
    )
    assert res1.status_code == 201
    wid = res1.json()["id"]

    # Update to add FNG and DR
    update_res = client.put(
        f"/v2/workouts/{wid}",
        json={
            "title": "Updated Workout",
            "workoutDate": "2026-08-05",
            "qic": ["Dingo"],
            "pax": ["Lab Rat"],
            "fngs": ["NewGuy"],
            "drs": ["SeattleGuy"],
            "aos": [{"name": "First Watch"}],
            "slug": "original-workout",
        },
        headers=auth_headers,
    )
    assert update_res.status_code == 200

    get_res = client.get(f"/v2/workouts/{wid}")
    assert get_res.status_code == 200
    data = get_res.json()
    assert data["paxCount"] == 3
    assert len(data["pax"]) == 1
    assert len(data["fngs"]) == 1
    assert data["fngs"][0]["f3Name"] == "NewGuy"
    assert len(data["drs"]) == 1
    assert data["drs"][0]["f3Name"] == "SeattleGuy"


def test_update_workout_triggers_slack_update_when_ts_exists(
    client: TestClient, db_session: Session, auth_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    """Verify updating a workout with a stored slack_message_ts invokes update_backblast_summary with original author."""
    with patch(
        "src.services.workout_mutation_service.SlackNotificationService.post_backblast_summary",
        return_value="1729946999.123456",
    ) as mock_post, patch(
        "src.services.workout_mutation_service.SlackNotificationService.update_backblast_summary",
        return_value=True,
    ) as mock_update:
        # 1. Create workout as Dingo
        create_res = client.post(
            "/v2/workouts",
            json={
                "title": "Slack Tracked Beatdown",
                "workoutDate": "2026-08-05",
                "qic": ["Dingo"],
                "pax": ["Dingo", "Lab Rat"],
                "aos": [{"name": "First Watch"}],
                "author": "Dingo",
                "slug": "slack-tracked-beatdown",
            },
            headers=auth_headers,
        )
        assert create_res.status_code == 201
        wid = create_res.json()["id"]
        assert mock_post.called

        workout = db_session.query(Workout).filter(Workout.workout_id == wid).first()
        assert workout is not None
        assert workout.slack_message_ts == "1729946999.123456"

        # 2. Admin updates workout PAX list and sends "Admin" as payload author
        update_res = client.put(
            f"/v2/workouts/{wid}",
            json={
                "title": "Slack Tracked Beatdown",
                "workoutDate": "2026-08-05",
                "qic": ["Dingo"],
                "pax": ["Dingo", "Lab Rat", "Splinter"],
                "fngs": ["Rookie"],
                "drs": ["Outlaw"],
                "aos": [{"name": "First Watch"}],
                "author": "Admin",
                "slug": "slack-tracked-beatdown",
            },
            headers=admin_headers,
        )
        assert update_res.status_code == 200
        assert mock_update.called
        call_kwargs = mock_update.call_args.kwargs
        assert call_kwargs["slack_ts"] == "1729946999.123456"
        assert call_kwargs["author"] == "Dingo"
        assert call_kwargs["pax_names"] == ["Dingo", "Lab Rat", "Splinter"]
        assert call_kwargs["fng_names"] == ["Rookie"]
        assert call_kwargs["dr_names"] == ["Outlaw"]


def test_add_and_update_workout_pass_ai_summary_to_slack(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    """Verify add_workout and update_workout pass the AI-generated post teaser to SlackNotificationService."""
    with patch(
        "src.services.workout_mutation_service.AISummaryService.generate_post_teaser",
        return_value="Fifteen men, two hundred merkins, and zero dry shirts left on Cardiac Hill.",
    ) as mock_ai, patch(
        "src.services.workout_mutation_service.SlackNotificationService.post_backblast_summary",
        return_value="1729947000.000100",
    ) as mock_post, patch(
        "src.services.workout_mutation_service.SlackNotificationService.update_backblast_summary",
        return_value=True,
    ) as mock_update:
        create_res = client.post(
            "/v2/workouts",
            json={
                "title": "AI Summary Beatdown",
                "workoutDate": "2026-08-05",
                "qic": ["Dingo"],
                "pax": ["Dingo", "Lab Rat"],
                "aos": [{"name": "First Watch"}],
                "body": "<p>We did 200 merkins and hill sprints at First Watch.</p>",
                "author": "Dingo",
                "slug": "ai-summary-beatdown",
            },
            headers=auth_headers,
        )
        assert create_res.status_code == 201
        wid = create_res.json()["id"]
        assert mock_ai.call_count == 1
        assert (
            mock_post.call_args.kwargs["summary"]
            == "Fifteen men, two hundred merkins, and zero dry shirts left on Cardiac Hill."
        )

        update_res = client.put(
            f"/v2/workouts/{wid}",
            json={
                "title": "AI Summary Beatdown Updated",
                "workoutDate": "2026-08-05",
                "qic": ["Dingo"],
                "pax": ["Dingo", "Lab Rat", "Splinter"],
                "aos": [{"name": "First Watch"}],
                "body": "<p>We did 200 merkins and hill sprints at First Watch.</p>",
                "author": "Dingo",
                "slug": "ai-summary-beatdown",
            },
            headers=auth_headers,
        )
        assert update_res.status_code == 200
        assert mock_ai.call_count == 2
        assert (
            mock_update.call_args.kwargs["summary"]
            == "Fifteen men, two hundred merkins, and zero dry shirts left on Cardiac Hill."
        )



def test_update_workout_skips_slack_update_when_ts_is_none(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    """Verify updating a legacy workout without slack_message_ts does not call update_backblast_summary."""
    with patch(
        "src.services.workout_mutation_service.SlackNotificationService.post_backblast_summary",
        return_value=None,
    ), patch(
        "src.services.workout_mutation_service.SlackNotificationService.update_backblast_summary",
        return_value=True,
    ) as mock_update:
        create_res = client.post(
            "/v2/workouts",
            json={
                "title": "Legacy Workout Without Slack TS",
                "workoutDate": "2026-08-06",
                "qic": ["Dingo"],
                "pax": ["Dingo"],
                "aos": [{"name": "First Watch"}],
                "slug": "legacy-workout",
            },
            headers=auth_headers,
        )
        assert create_res.status_code == 201
        wid = create_res.json()["id"]

        workout = db_session.query(Workout).filter(Workout.workout_id == wid).first()
        assert workout is not None
        assert workout.slack_message_ts is None

        update_res = client.put(
            f"/v2/workouts/{wid}",
            json={
                "title": "Legacy Workout Updated",
                "workoutDate": "2026-08-06",
                "qic": ["Dingo"],
                "pax": ["Dingo", "Lab Rat"],
                "aos": [{"name": "First Watch"}],
                "slug": "legacy-workout",
            },
            headers=auth_headers,
        )
        assert update_res.status_code == 200
        assert not mock_update.called


