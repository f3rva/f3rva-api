"""SQLAlchemy ORM Data Models for Workouts, AOs, PAX, and Alias Requests."""

from __future__ import annotations

import datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class AO(Base):
    """Area of Operations (AO) database entity."""

    __tablename__ = "AO"

    ao_id: Mapped[int] = mapped_column("AO_ID", Integer, primary_key=True, autoincrement=True)
    description: Mapped[str] = mapped_column("DESCRIPTION", String(255), nullable=False)
    slug: Mapped[str | None] = mapped_column("SLUG", String(255), nullable=True)


class Member(Base):
    """F3 Member database entity."""

    __tablename__ = "MEMBER"

    member_id: Mapped[int] = mapped_column(
        "MEMBER_ID", Integer, primary_key=True, autoincrement=True
    )
    f3_name: Mapped[str] = mapped_column("F3_NAME", String(255), nullable=False)
    is_dr: Mapped[bool] = mapped_column("IS_DR", Boolean, default=False, nullable=False)


class MemberAlias(Base):
    """Member Alias database entity."""

    __tablename__ = "MEMBER_ALIAS"

    member_id: Mapped[int] = mapped_column(
        "MEMBER_ID", Integer, ForeignKey("MEMBER.MEMBER_ID"), primary_key=True
    )
    f3_alias: Mapped[str] = mapped_column("F3_ALIAS", String(255), primary_key=True)


class MemberSlack(Base):
    """Member Slack mapping entity with composite primary key (SLACK_TEAM_ID, SLACK_USER_ID)."""

    __tablename__ = "MEMBER_SLACK"

    slack_team_id: Mapped[str] = mapped_column("SLACK_TEAM_ID", String(32), primary_key=True)
    slack_user_id: Mapped[str] = mapped_column("SLACK_USER_ID", String(32), primary_key=True)
    member_id: Mapped[int] = mapped_column(
        "MEMBER_ID", Integer, ForeignKey("MEMBER.MEMBER_ID", ondelete="CASCADE"), nullable=False
    )
    slack_display_name: Mapped[str | None] = mapped_column(
        "SLACK_DISPLAY_NAME", String(255), nullable=True
    )
    slack_real_name: Mapped[str | None] = mapped_column(
        "SLACK_REAL_NAME", String(255), nullable=True
    )
    slack_email: Mapped[str | None] = mapped_column("SLACK_EMAIL", String(255), nullable=True)
    updated_at: Mapped[datetime.datetime | None] = mapped_column(
        "UPDATED_AT", DateTime, nullable=True
    )


class SlackLoginCode(Base):
    """Short-lived HMAC-hashed 6-digit Slack DM login verification code & cooldown sentinel."""

    __tablename__ = "SLACK_LOGIN_CODE"

    email_normalized: Mapped[str] = mapped_column(
        "EMAIL_NORMALIZED", String(255), primary_key=True
    )
    code_hash: Mapped[str] = mapped_column("CODE_HASH", String(64), nullable=False)
    slack_user_id: Mapped[str | None] = mapped_column("SLACK_USER_ID", String(32), nullable=True)
    slack_team_id: Mapped[str | None] = mapped_column("SLACK_TEAM_ID", String(32), nullable=True)
    slack_display_name: Mapped[str | None] = mapped_column(
        "SLACK_DISPLAY_NAME", String(255), nullable=True
    )
    slack_real_name: Mapped[str | None] = mapped_column(
        "SLACK_REAL_NAME", String(255), nullable=True
    )
    attempts: Mapped[int] = mapped_column("ATTEMPTS", Integer, default=0, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column("CREATED_AT", DateTime, nullable=False)
    expires_at: Mapped[datetime.datetime] = mapped_column("EXPIRES_AT", DateTime, nullable=False)


class MemberRole(Base):
    """Member Role assignment entity with composite primary key (MEMBER_ID, ROLE)."""

    __tablename__ = "MEMBER_ROLE"

    member_id: Mapped[int] = mapped_column(
        "MEMBER_ID", Integer, ForeignKey("MEMBER.MEMBER_ID", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column("ROLE", String(32), primary_key=True)
    granted_by: Mapped[int | None] = mapped_column(
        "GRANTED_BY", Integer, ForeignKey("MEMBER.MEMBER_ID", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime.datetime | None] = mapped_column(
        "CREATED_AT",
        DateTime,
        default=lambda: datetime.datetime.now(datetime.UTC),
        nullable=True,
    )


class MemberAliasRequest(Base):
    """Member Alias Claim Request entity using composite primary key (PRIMARY_ID, ALIAS_ID, STATUS)."""

    __tablename__ = "MEMBER_ALIAS_REQUEST"

    primary_id: Mapped[int] = mapped_column(
        "PRIMARY_ID", Integer, ForeignKey("MEMBER.MEMBER_ID"), primary_key=True
    )
    alias_id: Mapped[int] = mapped_column(
        "ALIAS_ID", Integer, ForeignKey("MEMBER.MEMBER_ID"), primary_key=True
    )
    status: Mapped[str] = mapped_column(
        "STATUS", String(32), default="pending", primary_key=True, nullable=False
    )


class MemberAliasAudit(Base):
    """Audit trail for merged member records."""

    __tablename__ = "MEMBER_ALIAS_AUDIT"

    old_member_id: Mapped[int] = mapped_column("OLD_MEMBER_ID", Integer, primary_key=True)
    workout_id: Mapped[int] = mapped_column("WORKOUT_ID", Integer, primary_key=True)
    member_type: Mapped[str] = mapped_column("MEMBER_TYPE", String(32), primary_key=True)
    old_f3_name: Mapped[str] = mapped_column("OLD_F3_NAME", String(255), nullable=False)


class Workout(Base):
    """Workout backblast database entity."""

    __tablename__ = "WORKOUT"

    workout_id: Mapped[int] = mapped_column(
        "WORKOUT_ID", Integer, primary_key=True, autoincrement=True
    )
    workout_date: Mapped[datetime.date] = mapped_column("WORKOUT_DATE", Date, nullable=False)
    title: Mapped[str] = mapped_column("TITLE", String(255), nullable=False)
    author: Mapped[str | None] = mapped_column("AUTHOR", String(255), nullable=True)
    slug: Mapped[str | None] = mapped_column("SLUG", String(255), nullable=True)
    backblast_url: Mapped[str | None] = mapped_column("BACKBLAST_URL", String(512), nullable=True)
    slack_message_ts: Mapped[str | None] = mapped_column(
        "SLACK_MESSAGE_TS", String(32), nullable=True
    )


class WorkoutAO(Base):
    """Many-to-many relationship mapping Workouts to AOs."""

    __tablename__ = "WORKOUT_AO"

    workout_id: Mapped[int] = mapped_column(
        "WORKOUT_ID", Integer, ForeignKey("WORKOUT.WORKOUT_ID"), primary_key=True
    )
    ao_id: Mapped[int] = mapped_column("AO_ID", Integer, ForeignKey("AO.AO_ID"), primary_key=True)


class WorkoutQ(Base):
    """Many-to-many relationship mapping Workouts to Workout Leaders (Qs)."""

    __tablename__ = "WORKOUT_Q"

    workout_id: Mapped[int] = mapped_column(
        "WORKOUT_ID", Integer, ForeignKey("WORKOUT.WORKOUT_ID"), primary_key=True
    )
    member_id: Mapped[int] = mapped_column(
        "MEMBER_ID", Integer, ForeignKey("MEMBER.MEMBER_ID"), primary_key=True
    )


class WorkoutPax(Base):
    """Many-to-many relationship mapping Workouts to Attendees (PAX)."""

    __tablename__ = "WORKOUT_PAX"

    workout_id: Mapped[int] = mapped_column(
        "WORKOUT_ID", Integer, ForeignKey("WORKOUT.WORKOUT_ID"), primary_key=True
    )
    member_id: Mapped[int] = mapped_column(
        "MEMBER_ID", Integer, ForeignKey("MEMBER.MEMBER_ID"), primary_key=True
    )
    pax_type: Mapped[str] = mapped_column("PAX_TYPE", String(16), default="PAX", nullable=False)


class WorkoutDetails(Base):
    """1:1 metadata and HTML content for workouts."""

    __tablename__ = "WORKOUT_DETAILS"

    workout_id: Mapped[int] = mapped_column(
        "WORKOUT_ID", Integer, ForeignKey("WORKOUT.WORKOUT_ID"), primary_key=True
    )
    html_content: Mapped[str | None] = mapped_column("HTML_CONTENT", Text, nullable=True)
