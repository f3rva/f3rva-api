"""Service handling Slack DM 6-digit verification code login, member matching, and user session management."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import logging
import secrets
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from src.config.settings import get_settings
from src.models.schemas import (
    AuthUserProfile,
    MemberSummary,
    SlackAuthResponse,
    SlackCodeSentResponse,
    SlackUserProfile,
)
from src.models.workout import Member, MemberAlias, MemberRole, MemberSlack, SlackLoginCode
from src.utils.logging import timed_service
from src.utils.security import create_access_token, decode_access_token

logger = logging.getLogger(__name__)

# Regular members enjoy a 60-day session lifespan
MEMBER_SESSION_DURATION = datetime.timedelta(days=60)
MEMBER_SESSION_EXPIRES_IN = int(MEMBER_SESSION_DURATION.total_seconds())  # 5,184,000 seconds

# Slack DM 6-digit verification code configuration
LOGIN_CODE_TTL = datetime.timedelta(minutes=10)
LOGIN_CODE_EXPIRES_IN = int(LOGIN_CODE_TTL.total_seconds())  # 600 seconds
LOGIN_CODE_COOLDOWN = datetime.timedelta(seconds=60)
LOGIN_CODE_COOLDOWN_SECONDS = int(LOGIN_CODE_COOLDOWN.total_seconds())  # 60 seconds
LOGIN_CODE_MAX_ATTEMPTS = 5
LOGIN_CODE_CLEANUP_GRACE = datetime.timedelta(hours=1)
GENERIC_CODE_SENT_MESSAGE = (
    "If that email matches an active F3 RVA Slack account, "
    "a 6-digit verification code has been sent via Slack DM."
)


class SlackAuthService:
    """Business logic for Slack DM 6-digit verification code authentication and F3 member linking."""

    @staticmethod
    def _utc_now_naive() -> datetime.datetime:
        """Return current UTC datetime stripped of tzinfo for consistent MySQL/SQLite comparisons."""
        return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)

    @staticmethod
    def _as_naive_utc(dt: datetime.datetime) -> datetime.datetime:
        """Normalize a datetime value to timezone-naive UTC."""
        if dt.tzinfo is not None:
            return dt.astimezone(datetime.UTC).replace(tzinfo=None)
        return dt

    @staticmethod
    def _hash_login_code(secret_key: str, email_normalized: str, code: str) -> str:
        """Compute keyed HMAC-SHA256 digest of email + 6-digit verification code."""
        msg = f"{email_normalized}:{code}".encode()
        return hmac.new(secret_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()

    @staticmethod
    def _upsert_login_code_row(
        db: Session,
        existing: SlackLoginCode | None,
        *,
        email_normalized: str,
        code_hash: str,
        slack_user_id: str | None,
        slack_team_id: str | None,
        slack_display_name: str | None,
        slack_real_name: str | None,
        attempts: int,
        now: datetime.datetime,
    ) -> None:
        """Insert or update a SLACK_LOGIN_CODE challenge or anti-enumeration sentinel row."""
        expires_at = now + LOGIN_CODE_TTL
        if existing is not None:
            existing.code_hash = code_hash
            existing.slack_user_id = slack_user_id
            existing.slack_team_id = slack_team_id
            existing.slack_display_name = slack_display_name
            existing.slack_real_name = slack_real_name
            existing.attempts = attempts
            existing.created_at = now
            existing.expires_at = expires_at
        else:
            db.add(
                SlackLoginCode(
                    email_normalized=email_normalized,
                    code_hash=code_hash,
                    slack_user_id=slack_user_id,
                    slack_team_id=slack_team_id,
                    slack_display_name=slack_display_name,
                    slack_real_name=slack_real_name,
                    attempts=attempts,
                    created_at=now,
                    expires_at=expires_at,
                )
            )
        db.commit()

    @classmethod
    @timed_service
    def request_login_code(cls, db: Session, email: str) -> SlackCodeSentResponse:
        """Look up Slack workspace user by email and dispatch a 6-digit verification code via DM."""
        settings = get_settings()
        if not settings.slack_bot_token or not settings.jwt_secret_key:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={"errorCode": 5001, "errorMessage": "Slack bot authentication is not configured."},
            )

        email_norm = email.strip().lower()
        now = cls._utc_now_naive()

        # Opportunistically prune stale rows older than 1 hour past expiration
        db.execute(
            delete(SlackLoginCode).where(
                SlackLoginCode.expires_at < now - LOGIN_CODE_CLEANUP_GRACE
            )
        )

        existing = db.execute(
            select(SlackLoginCode).where(SlackLoginCode.email_normalized == email_norm)
        ).scalar_one_or_none()

        if existing is not None:
            elapsed = now - cls._as_naive_utc(existing.created_at)
            if elapsed < LOGIN_CODE_COOLDOWN:
                remaining = max(1, int((LOGIN_CODE_COOLDOWN - elapsed).total_seconds()))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "errorCode": 4029,
                        "errorMessage": f"Please wait {remaining} seconds before requesting another verification code.",
                    },
                )

        slack_user_raw = cls._lookup_slack_user_by_email(settings.slack_bot_token, email_norm)

        user_id: str | None = None
        team_id: str | None = None
        is_eligible = False

        if slack_user_raw:
            raw_id = slack_user_raw.get("id")
            enterprise_user = slack_user_raw.get("enterprise_user")
            raw_team = slack_user_raw.get("team_id") or (
                enterprise_user.get("enterprise_id") if isinstance(enterprise_user, dict) else None
            )
            is_active_human = (
                isinstance(raw_id, str)
                and bool(raw_id)
                and raw_id != "USLACKBOT"
                and not slack_user_raw.get("deleted")
                and not slack_user_raw.get("is_bot")
                and isinstance(raw_team, str)
                and bool(raw_team)
            )
            team_matches = (
                not settings.slack_allowed_team_id or raw_team == settings.slack_allowed_team_id
            )
            if is_active_human and team_matches:
                user_id = str(raw_id)
                team_id = str(raw_team)
                is_eligible = True

        if not is_eligible or not user_id or not team_id or not slack_user_raw:
            # Record sentinel row so cooldown applies identically regardless of workspace membership
            cls._upsert_login_code_row(
                db,
                existing,
                email_normalized=email_norm,
                code_hash="",
                slack_user_id=None,
                slack_team_id=None,
                slack_display_name=None,
                slack_real_name=None,
                attempts=LOGIN_CODE_MAX_ATTEMPTS,
                now=now,
            )
            return SlackCodeSentResponse(
                message=GENERIC_CODE_SENT_MESSAGE,
                expiresIn=LOGIN_CODE_EXPIRES_IN,
                resendCooldownSeconds=LOGIN_CODE_COOLDOWN_SECONDS,
            )

        raw_profile = slack_user_raw.get("profile")
        profile: dict[str, Any] = raw_profile if isinstance(raw_profile, dict) else {}
        real_name = (
            profile.get("real_name")
            or slack_user_raw.get("real_name")
            or slack_user_raw.get("name")
            or "PAX"
        )
        display_name = (
            profile.get("display_name")
            or profile.get("display_name_normalized")
            or slack_user_raw.get("name")
            or real_name
        )

        code = f"{secrets.randbelow(1_000_000):06d}"
        code_hash = cls._hash_login_code(settings.jwt_secret_key, email_norm, code)

        # Dispatch DM first so transient network failures don't lock the user into a cooldown
        cls._send_login_code_dm(
            settings.slack_bot_token,
            user_id,
            code,
            site_url=settings.backblast_url_prefix,
        )

        cls._upsert_login_code_row(
            db,
            existing,
            email_normalized=email_norm,
            code_hash=code_hash,
            slack_user_id=user_id,
            slack_team_id=team_id,
            slack_display_name=str(display_name),
            slack_real_name=str(real_name) if real_name else None,
            attempts=0,
            now=now,
        )

        return SlackCodeSentResponse(
            message=GENERIC_CODE_SENT_MESSAGE,
            expiresIn=LOGIN_CODE_EXPIRES_IN,
            resendCooldownSeconds=LOGIN_CODE_COOLDOWN_SECONDS,
        )

    @classmethod
    @timed_service
    def verify_login_code(cls, db: Session, email: str, code: str) -> SlackAuthResponse:
        """Verify 6-digit Slack DM login code in constant time and issue JWT or link prompt."""
        settings = get_settings()
        if not settings.jwt_secret_key:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={"errorCode": 5001, "errorMessage": "Authentication signing key is not configured."},
            )

        email_norm = email.strip().lower()
        clean_code = code.strip()
        now = cls._utc_now_naive()

        row = db.execute(
            select(SlackLoginCode).where(SlackLoginCode.email_normalized == email_norm)
        ).scalar_one_or_none()

        invalid_exc = HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "errorCode": 4011,
                "errorMessage": "Invalid or expired verification code. Please request a new code.",
            },
        )

        if row is None or not row.slack_user_id or not row.slack_team_id or not row.code_hash:
            raise invalid_exc

        if cls._as_naive_utc(row.expires_at) <= now or row.attempts >= LOGIN_CODE_MAX_ATTEMPTS:
            db.delete(row)
            db.commit()
            raise invalid_exc

        expected_hash = cls._hash_login_code(settings.jwt_secret_key, email_norm, clean_code)
        if not secrets.compare_digest(row.code_hash, expected_hash):
            row.attempts += 1
            if row.attempts >= LOGIN_CODE_MAX_ATTEMPTS:
                db.delete(row)
            db.commit()
            raise invalid_exc

        slack_user = SlackUserProfile(
            slackUserId=row.slack_user_id,
            slackTeamId=row.slack_team_id,
            displayName=row.slack_display_name or row.slack_real_name or "PAX",
            realName=row.slack_real_name,
            email=email_norm,
        )

        # Enforce strict single-use consumption before session creation
        db.delete(row)
        db.commit()

        return cls.handle_slack_login(db=db, slack_user=slack_user)

    @classmethod
    @timed_service
    def exchange_code(cls, code: str, redirect_uri: str) -> SlackUserProfile:
        """Deprecated: Exchange legacy OAuth authorization code with Slack for user profile."""
        logger.warning(
            "Deprecated Slack OAuth exchange_code invoked; migrate clients to /v2/auth/slack/request-code."
        )
        settings = get_settings()
        if not settings.slack_client_id or not settings.slack_client_secret:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={"errorCode": 5001, "errorMessage": "Slack OAuth credentials not configured."},
            )

        payload = {
            "client_id": settings.slack_client_id,
            "client_secret": settings.slack_client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
        }
        data_encoded = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(
            url="https://slack.com/api/openid.connect.token",
            data=data_encoded,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                body = response.read().decode("utf-8")
                token_data = json.loads(body)
        except urllib.error.URLError as err:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={"errorCode": 5002, "errorMessage": f"Failed to contact Slack OAuth server: {err}."},
            ) from None

        if not token_data.get("ok"):
            error_msg = token_data.get("error", "Unknown Slack OAuth error")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"errorCode": 5003, "errorMessage": f"Slack OAuth exchange failed: {error_msg}."},
            )

        access_token = token_data.get("access_token")
        id_token_payload = cls._parse_id_token(token_data.get("id_token", ""))

        # Fetch detailed user profile via userInfo if token available
        user_info: dict[str, Any] = {}
        if access_token:
            user_info = cls._fetch_user_info(access_token)

        user_id = (
            user_info.get("https://slack.com/user_id")
            or id_token_payload.get("https://slack.com/user_id")
            or user_info.get("sub")
        )
        team_id = user_info.get("https://slack.com/team_id") or id_token_payload.get("https://slack.com/team_id")
        email = user_info.get("email") or id_token_payload.get("email")
        full_name = user_info.get("name") or id_token_payload.get("name") or "PAX"
        given_name = user_info.get("given_name") or id_token_payload.get("given_name")

        if not user_id or not team_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"errorCode": 5004, "errorMessage": "Incomplete Slack identity received."},
            )

        # Enforce Workspace / Team ID restriction if configured
        if settings.slack_allowed_team_id and team_id != settings.slack_allowed_team_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"errorCode": 4003, "errorMessage": "Access denied: Unauthorized Slack workspace."},
            )

        display_name = None
        real_name = full_name or given_name

        # If bot token is configured, query users.info to retrieve actual workspace display_name
        if settings.slack_bot_token and user_id:
            bot_user = cls._fetch_bot_user_profile(settings.slack_bot_token, user_id)
            if bot_user:
                profile = bot_user.get("profile", {})
                display_name = (
                    profile.get("display_name")
                    or profile.get("display_name_normalized")
                )
                real_name = profile.get("real_name") or bot_user.get("real_name") or real_name
                if not email:
                    email = profile.get("email")

        # Fallback priority for display_name
        if not display_name:
            display_name = (
                user_info.get("nickname")
                or user_info.get("preferred_username")
                or id_token_payload.get("nickname")
                or id_token_payload.get("preferred_username")
                or full_name
            )

        return SlackUserProfile(
            slackUserId=user_id,
            slackTeamId=team_id,
            displayName=display_name,
            realName=real_name,
            email=email,
        )

    @classmethod
    def get_member_roles(cls, db: Session, member_id: int) -> list[str]:
        """Retrieve all assigned roles for a member from MEMBER_ROLE, always including base 'member' role."""
        assigned_roles = (
            db.execute(
                select(MemberRole.role)
                .where(MemberRole.member_id == member_id)
                .order_by(MemberRole.role.asc())
            )
            .scalars()
            .all()
        )
        roles: list[str] = [r.strip().lower() for r in assigned_roles if r and r.strip()]
        if "member" not in roles:
            roles.append("member")
        return roles

    @classmethod
    @timed_service
    def handle_slack_login(cls, db: Session, slack_user: SlackUserProfile) -> SlackAuthResponse:
        """Check if Slack user is linked in MEMBER_SLACK; if linked, issue JWT; otherwise suggest profile."""
        linked = db.execute(
            select(MemberSlack).where(
                MemberSlack.slack_team_id == slack_user.slack_team_id,
                MemberSlack.slack_user_id == slack_user.slack_user_id,
            )
        ).scalar_one_or_none()

        if linked:
            # Refresh cached metadata in MEMBER_SLACK
            linked.slack_display_name = slack_user.display_name
            linked.slack_real_name = slack_user.real_name
            linked.slack_email = slack_user.email
            linked.updated_at = datetime.datetime.now(datetime.UTC)
            db.commit()

            member = db.execute(
                select(Member).where(Member.member_id == linked.member_id)
            ).scalar_one_or_none()
            if not member:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"errorCode": 2001, "errorMessage": f"Linked member {linked.member_id} not found."},
                )

            roles = cls.get_member_roles(db, member.member_id)
            primary_role = (
                "admin"
                if "admin" in roles
                else ("moderator" if "moderator" in roles else "member")
            )

            token = create_access_token(
                data={
                    "sub": slack_user.slack_user_id,
                    "member_id": member.member_id,
                    "f3_name": member.f3_name,
                    "role": primary_role,
                    "roles": roles,
                    "type": "access",
                },
                expires_delta=MEMBER_SESSION_DURATION,
            )
            return SlackAuthResponse(
                isLinked=True,
                accessToken=token,
                tokenType="bearer",
                expiresIn=MEMBER_SESSION_EXPIRES_IN,
                user=AuthUserProfile(
                    memberId=member.member_id,
                    f3Name=member.f3_name,
                    slackUserId=slack_user.slack_user_id,
                    role=primary_role,
                    roles=roles,
                ),
            )

        # Unlinked first-time login: find suggestion for user confirmation
        suggested_member = cls._find_suggested_member(db, slack_user.display_name)

        # Generate short-lived temporary token (15 mins) for link confirmation
        temp_token = create_access_token(
            data={
                "sub": slack_user.slack_user_id,
                "team_id": slack_user.slack_team_id,
                "display_name": slack_user.display_name,
                "real_name": slack_user.real_name,
                "email": slack_user.email,
                "type": "slack_temp_link",
            },
            expires_delta=datetime.timedelta(minutes=15),
        )

        return SlackAuthResponse(
            isLinked=False,
            suggestedMember=suggested_member,
            slackUser=slack_user,
            tempToken=temp_token,
        )

    @classmethod
    @timed_service
    def confirm_member_link(cls, db: Session, temp_token: str, member_id: int) -> SlackAuthResponse:
        """Validate temp token, persist MEMBER_SLACK mapping, and issue full session JWT."""
        payload = decode_access_token(temp_token)
        if payload.get("type") != "slack_temp_link":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"errorCode": 4010, "errorMessage": "Invalid link confirmation token."},
            )

        slack_user_id = payload.get("sub")
        slack_team_id = payload.get("team_id")
        if not slack_user_id or not slack_team_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"errorCode": 4010, "errorMessage": "Missing Slack user identity in token."},
            )

        member = db.execute(
            select(Member).where(Member.member_id == member_id)
        ).scalar_one_or_none()
        if not member:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"errorCode": 2001, "errorMessage": f"Member ID {member_id} not found."},
            )

        # Ensure target member ID is not already linked to another Slack user in this workspace
        already_claimed = db.execute(
            select(MemberSlack).where(
                MemberSlack.slack_team_id == slack_team_id,
                MemberSlack.member_id == member_id,
                MemberSlack.slack_user_id != slack_user_id,
            )
        ).scalar_one_or_none()
        if already_claimed:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "errorCode": 2004,
                    "errorMessage": f"Member ID {member_id} is already linked to another Slack account in this workspace.",
                },
            )

        # Check existing mapping or insert new
        existing = db.execute(
            select(MemberSlack).where(
                MemberSlack.slack_team_id == slack_team_id,
                MemberSlack.slack_user_id == slack_user_id,
            )
        ).scalar_one_or_none()

        if existing:
            if existing.member_id != member_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "errorCode": 2004,
                        "errorMessage": "Your Slack account is already linked to a different member profile.",
                    },
                )
            existing.slack_display_name = payload.get("display_name")
            existing.slack_real_name = payload.get("real_name")
            existing.slack_email = payload.get("email")
            existing.updated_at = datetime.datetime.now(datetime.UTC)
        else:
            db.add(
                MemberSlack(
                    member_id=member_id,
                    slack_team_id=slack_team_id,
                    slack_user_id=slack_user_id,
                    slack_display_name=payload.get("display_name"),
                    slack_real_name=payload.get("real_name"),
                    slack_email=payload.get("email"),
                    updated_at=datetime.datetime.now(datetime.UTC),
                )
            )

        db.commit()

        roles = cls.get_member_roles(db, member.member_id)
        primary_role = (
            "admin"
            if "admin" in roles
            else ("moderator" if "moderator" in roles else "member")
        )

        token = create_access_token(
            data={
                "sub": slack_user_id,
                "member_id": member.member_id,
                "f3_name": member.f3_name,
                "role": primary_role,
                "roles": roles,
                "type": "access",
            },
            expires_delta=MEMBER_SESSION_DURATION,
        )

        return SlackAuthResponse(
            isLinked=True,
            accessToken=token,
            tokenType="bearer",
            expiresIn=MEMBER_SESSION_EXPIRES_IN,
            user=AuthUserProfile(
                memberId=member.member_id,
                f3Name=member.f3_name,
                slackUserId=slack_user_id,
                role=primary_role,
                roles=roles,
            ),
        )

    @classmethod
    def _find_suggested_member(cls, db: Session, display_name: str) -> MemberSummary | None:
        """Find candidate member matching display name or alias (case-insensitive)."""
        clean = display_name.strip()
        if not clean:
            return None

        # 1. Primary name exact match
        member = db.execute(
            select(Member).where(text("UPPER(F3_NAME) = :n")),
            {"n": clean.upper()},
        ).scalar_one_or_none()
        if member:
            return MemberSummary(memberId=member.member_id, f3Name=member.f3_name)

        # 2. Alias mapping exact match
        alias = db.execute(
            select(MemberAlias).where(text("UPPER(F3_ALIAS) = :a")),
            {"a": clean.upper()},
        ).scalar_one_or_none()
        if alias:
            aliased_member = db.execute(
                select(Member).where(Member.member_id == alias.member_id)
            ).scalar_one_or_none()
            if aliased_member:
                return MemberSummary(memberId=aliased_member.member_id, f3Name=aliased_member.f3_name)

        return None

    @classmethod
    def _lookup_slack_user_by_email(cls, bot_token: str, email: str) -> dict[str, Any] | None:
        """Look up Slack workspace member by email via users.lookupByEmail."""
        url = f"https://slack.com/api/users.lookupByEmail?email={urllib.parse.quote(email)}"
        req = urllib.request.Request(
            url=url,
            headers={"Authorization": f"Bearer {bot_token}"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                body = response.read().decode("utf-8")
                res: Any = json.loads(body)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as err:
            logger.warning("Network error calling Slack users.lookupByEmail: %s", err)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={"errorCode": 5002, "errorMessage": "Failed to contact Slack service. Please try again."},
            ) from None

        if not isinstance(res, dict):
            return None

        if res.get("ok"):
            user_obj = res.get("user")
            return dict(user_obj) if isinstance(user_obj, dict) else None

        slack_err = str(res.get("error", "unknown_error"))
        if slack_err == "users_not_found":
            return None

        if slack_err in ("missing_scope", "invalid_auth", "not_authed", "account_inactive", "token_revoked"):
            logger.error("Slack bot configuration/scope error on users.lookupByEmail: %s", slack_err)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "errorCode": 5001,
                    "errorMessage": "Slack authentication bot is missing required permissions.",
                },
            )

        logger.warning("Unexpected Slack error on users.lookupByEmail: %s", slack_err)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"errorCode": 5002, "errorMessage": "Unable to verify Slack account right now. Please try again."},
        )

    @staticmethod
    def _format_site_link(site_url: str | None) -> str:
        """Format an environment-specific clickable Slack mrkdwn link from BACKBLAST_URL_PREFIX."""
        if isinstance(site_url, str):
            clean = site_url.strip().rstrip("/")
            if clean and not any(c in clean for c in ("<", ">", "|", " ", "\n", "\r", "\t")):
                parsed = urllib.parse.urlsplit(clean)
                if parsed.scheme in ("http", "https") and parsed.netloc:
                    return f"<{clean}|{parsed.netloc}>"
        return "<https://f3rva.org|f3rva.org>"

    @classmethod
    def _send_login_code_dm(
        cls,
        bot_token: str,
        user_id: str,
        code: str,
        site_url: str | None = None,
    ) -> None:
        """Send a 6-digit verification code via Slack DM using chat.postMessage."""
        site_link = cls._format_site_link(site_url)
        text_msg = (
            f"*F3 RVA Sign-In Code:*\n```\n{code}\n```\n"
            f"Enter this 6-digit code on {site_link} to finish signing in. "
            "It expires in 10 minutes.\n"
            "_Never share this code with anyone. If you didn't request it, you can safely ignore this message._"
        )
        payload = {
            "channel": user_id,
            "text": text_msg,
        }
        data_encoded = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url="https://slack.com/api/chat.postMessage",
            data=data_encoded,
            headers={
                "Authorization": f"Bearer {bot_token}",
                "Content-Type": "application/json; charset=utf-8",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                body = response.read().decode("utf-8")
                res: Any = json.loads(body)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as err:
            logger.warning("Network error sending Slack login code DM: %s", err)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={"errorCode": 5002, "errorMessage": "Failed to send verification code via Slack DM."},
            ) from None

        if not isinstance(res, dict) or not res.get("ok"):
            slack_err = res.get("error") if isinstance(res, dict) else "unknown_error"
            logger.error("Slack chat.postMessage failed sending login code DM: %s", slack_err)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={"errorCode": 5002, "errorMessage": "Failed to send verification code via Slack DM."},
            )

    @classmethod
    def _fetch_bot_user_profile(cls, bot_token: str, user_id: str) -> dict[str, Any]:
        """Fetch full Slack user profile via users.info using bot token."""
        url = f"https://slack.com/api/users.info?user={urllib.parse.quote(user_id)}"
        req = urllib.request.Request(
            url=url,
            headers={"Authorization": f"Bearer {bot_token}"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                body = response.read().decode("utf-8")
                res: Any = json.loads(body)
                if isinstance(res, dict) and res.get("ok"):
                    return dict(res.get("user", {}))
                return {}
        except Exception:
            return {}

    @classmethod
    def _fetch_user_info(cls, access_token: str) -> dict[str, Any]:
        """Fetch openid.connect.userInfo from Slack."""
        req = urllib.request.Request(
            url="https://slack.com/api/openid.connect.userInfo",
            headers={"Authorization": f"Bearer {access_token}"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                body = response.read().decode("utf-8")
                res: Any = json.loads(body)
                return dict(res) if isinstance(res, dict) else {}
        except Exception:
            return {}

    @classmethod
    def _parse_id_token(cls, id_token: str) -> dict[str, Any]:
        """Decode unverified claims from id_token without signature verification for claims extraction."""
        if not id_token or id_token.count(".") < 2:
            return {}
        try:
            import base64

            payload_segment = id_token.split(".")[1]
            padded = payload_segment + "=" * (4 - len(payload_segment) % 4)
            decoded = base64.urlsafe_b64decode(padded).decode("utf-8")
            res: Any = json.loads(decoded)
            return dict(res) if isinstance(res, dict) else {}
        except Exception:
            return {}
