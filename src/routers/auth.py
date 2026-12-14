"""Slack DM Verification Code & User Authentication REST API Router."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.config.database import get_db
from src.models.schemas import (
    AuthUserProfile,
    ErrorResponse,
    SlackAuthRequest,
    SlackAuthResponse,
    SlackCodeRequest,
    SlackCodeSentResponse,
    SlackCodeVerifyRequest,
    SlackConfirmLinkRequest,
)
from src.models.workout import Member
from src.services.slack_auth_service import SlackAuthService
from src.utils.security import get_current_user

router = APIRouter()

DbSession = Annotated[Session, Depends(get_db)]


@router.post(
    "/slack/request-code",
    response_model=SlackCodeSentResponse,
    summary="Request 6-digit Slack DM sign-in code",
    description="Looks up an active F3 RVA Slack workspace member by email and dispatches a short-lived 6-digit verification code via Slack DM.",
    responses={
        200: {"description": "Verification code processed (anti-enumeration safe response)."},
        429: {"model": ErrorResponse, "description": "Resend cooldown active for this email."},
        500: {"model": ErrorResponse, "description": "Slack bot token or permissions misconfigured."},
        502: {"model": ErrorResponse, "description": "Upstream Slack API unreachable."},
    },
)
def request_slack_login_code(
    db: DbSession,
    payload: SlackCodeRequest,
) -> SlackCodeSentResponse:
    """Dispatch a 6-digit verification code via Slack DM if email matches an active workspace member."""
    return SlackAuthService.request_login_code(db=db, email=payload.email)


@router.post(
    "/slack/verify-code",
    response_model=SlackAuthResponse,
    summary="Verify 6-digit Slack DM sign-in code",
    description="Verifies a 6-digit Slack DM login code in constant time and issues either a 60-day JWT session or a first-time member profile link confirmation token.",
    responses={
        200: {"description": "Verification code accepted and Slack identity resolved."},
        400: {"model": ErrorResponse, "description": "Invalid, expired, or exhausted verification code."},
    },
)
def verify_slack_login_code(
    db: DbSession,
    payload: SlackCodeVerifyRequest,
) -> SlackAuthResponse:
    """Verify 6-digit Slack DM code and return JWT session or profile link prompt."""
    return SlackAuthService.verify_login_code(db=db, email=payload.email, code=payload.code)


@router.post(
    "/slack",
    response_model=SlackAuthResponse,
    deprecated=True,
    summary="[Deprecated] Slack OAuth code exchange and login",
    description=(
        "**Deprecated — scheduled for removal.** Use `POST /v2/auth/slack/request-code` and "
        "`POST /v2/auth/slack/verify-code` instead. Retained temporarily for rollout compatibility."
    ),
    responses={
        200: {"description": "Slack identity resolved successfully."},
        400: {"model": ErrorResponse, "description": "Invalid OAuth code or incomplete identity."},
        403: {"model": ErrorResponse, "description": "Unauthorized Slack workspace."},
    },
)
def slack_login(
    db: DbSession,
    payload: SlackAuthRequest,
    response: Response,
) -> SlackAuthResponse:
    """Deprecated: Handle legacy Slack OAuth authorization code exchange and member login."""
    response.headers["Deprecation"] = "true"
    response.headers["Link"] = '</v2/auth/slack/request-code>; rel="successor-version"'
    slack_user = SlackAuthService.exchange_code(code=payload.code, redirect_uri=payload.redirect_uri)
    return SlackAuthService.handle_slack_login(db=db, slack_user=slack_user)


@router.post(
    "/slack/confirm-link",
    response_model=SlackAuthResponse,
    summary="Confirm linking Slack identity to F3 Member",
    description="Persists confirmed association between Slack user and chosen F3 Member profile, then issues a signed JWT session.",
    responses={
        200: {"description": "Profile linked successfully and session token issued."},
        400: {"model": ErrorResponse, "description": "Invalid or expired temporary link token."},
        404: {"model": ErrorResponse, "description": "Selected Member ID not found."},
    },
)
def confirm_slack_link(
    db: DbSession,
    payload: SlackConfirmLinkRequest,
) -> SlackAuthResponse:
    """Confirm and persist member link to MEMBER_SLACK table."""
    return SlackAuthService.confirm_member_link(
        db=db, temp_token=payload.temp_token, member_id=payload.member_id
    )


@router.get(
    "/me",
    response_model=AuthUserProfile,
    summary="Get current authenticated user session",
    description="Retrieves the authenticated user profile and roles from the active Bearer JWT token.",
    responses={
        200: {"description": "Active user profile found."},
        401: {"model": ErrorResponse, "description": "Missing or expired Bearer token."},
    },
)
def get_current_user_profile(
    db: DbSession,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> AuthUserProfile:
    """Retrieve profile and roles for the current authenticated user session."""
    role = str(current_user.get("role", "member"))
    raw_roles = current_user.get("roles")
    roles: list[str] = (
        [str(r) for r in raw_roles]
        if isinstance(raw_roles, list) and raw_roles
        else ([role, "member"] if role != "member" else ["member"])
    )
    member_id = current_user.get("member_id")

    if not member_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"errorCode": 4010, "errorMessage": "Invalid session profile."},
        )

    member = db.execute(
        select(Member).where(Member.member_id == int(member_id))
    ).scalar_one_or_none()
    if not member:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"errorCode": 2001, "errorMessage": f"Member with ID {member_id} not found."},
        )

    primary_role = (
        "admin"
        if "admin" in roles
        else ("moderator" if "moderator" in roles else role)
    )
    return AuthUserProfile(
        memberId=member.member_id,
        f3Name=member.f3_name,
        slackUserId=str(current_user.get("sub", "")),
        role=primary_role,
        roles=roles,
    )
