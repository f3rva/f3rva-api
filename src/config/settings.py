"""Application Settings & Environment Configuration with AWS SSM Support."""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

try:
    import boto3
except ImportError:
    boto3 = None  # type: ignore[assignment]


def _fetch_ssm_parameters(env_key: str) -> dict[str, Any]:
    """Fetch all SSM parameters under /f3rva/{env}/ in a single batch call with decryption.

    Priority:
    - Skipped if in 'testing' environment or if ENABLE_SSM is explicitly set to false.
    - Only runs when in AWS (AWS_LAMBDA_FUNCTION_NAME / AWS_EXECUTION_ENV) or when ENABLE_SSM is 'true'.
    """
    if boto3 is None or os.getenv("ENVIRONMENT") == "testing":
        return {}

    # Only fetch SSM if running in AWS Lambda or explicitly enabled for local testing
    is_in_aws = bool(os.getenv("AWS_LAMBDA_FUNCTION_NAME") or os.getenv("AWS_EXECUTION_ENV"))
    is_explicitly_enabled = os.getenv("ENABLE_SSM", "").lower() == "true"
    if not (is_in_aws or is_explicitly_enabled):
        return {}

    try:
        region = os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "us-east-1"))
        ssm = boto3.client("ssm", region_name=region)
        prefix = f"/f3rva/{env_key}/"
        paginator = ssm.get_paginator("get_parameters_by_path")
        params: dict[str, Any] = {}

        for page in paginator.paginate(Path=prefix, WithDecryption=True):
            for param in page.get("Parameters", []):
                param_name = param.get("Name")
                param_value = param.get("Value")
                if not param_name or param_value is None:
                    continue

                raw_name = param_name.removeprefix(prefix).lower().replace("-", "_")
                # Normalize key names to match Settings attribute names
                if raw_name == "f3nation_api_key":
                    attr_name = "f3_nation_api_key"
                else:
                    attr_name = raw_name
                params[attr_name] = param_value
        return params
    except Exception:
        return {}


class Settings(BaseSettings):
    """Application settings strictly externalized via AWS SSM Parameter Store and OS environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Core Application Configuration
    app_name: str | None = Field(default=None, description="Application name displayed in OpenAPI and logs")
    app_version: str | None = Field(default=None, description="Fallback application version")
    environment: str | None = Field(default=None, description="Runtime environment name (development, testing, production)")
    debug: bool | None = Field(default=None, description="Debug mode flag")
    port: int | None = Field(default=None, description="Server listen port")

    # Database Configuration
    database_url: str | None = Field(default=None, description="Full database connection URL")
    db_pool_pre_ping: bool | None = Field(default=None, description="Enable connection pre-ping")
    db_pool_recycle: int | None = Field(default=None, description="Connection recycle duration in seconds")
    db_connect_args: dict[str, Any] | None = Field(default=None, description="Custom database engine connection arguments")

    # Security & JWT Authentication
    jwt_secret_key: str | None = Field(default=None, description="JWT secret key for signing authentication tokens")

    # F3 Nation Schedule Integration
    f3_nation_api_key: str | None = Field(default=None, description="API Key for api.f3nation.com")
    f3_region_id: str | None = Field(default=None, description="F3 Nation Region ID for Richmond VA")
    client_id: str | None = Field(default=None, description="Client identifier for upstream F3 Nation API")

    # Slack Integration & Authentication
    slack_client_id: str | None = Field(
        default=None, description="Deprecated: Legacy Slack App Client ID for OAuth"
    )
    slack_client_secret: str | None = Field(
        default=None, description="Deprecated: Legacy Slack App Client Secret for OAuth"
    )
    slack_bot_token: str | None = Field(
        default=None,
        description="Slack App Bot User OAuth Token (xoxb-...) for DM login codes (users:read.email, chat:write) and channel notifications",
    )
    slack_allowed_team_id: str | None = Field(
        default=None, description="Allowed Slack Team/Workspace ID (e.g., f3-rva-workspace)"
    )
    slack_backblast_channel_id: str | None = Field(default=None, description="Slack Channel ID for #backblasts notifications")
    slack_fitness_channel_id: str | None = Field(default=None, description="Slack Channel ID for #1st-f-fitness weekly digest posts")

    # Backblast & Email Configuration
    backblast_url_prefix: str | None = Field(default=None, description="Public site base URL prefix for constructing backblast permalinks")
    admin_email: str | None = Field(default=None, description="Admin email address for SES notifications (e.g., admin@f3rva.org)")

    # AI / AWS Bedrock Configuration
    bedrock_model_id_post_teaser: str | None = Field(default=None, description="AWS Bedrock model or inference profile ID for per-post movie-trailer teasers")
    bedrock_model_id_weekly_digest: str | None = Field(default=None, description="AWS Bedrock model or inference profile ID for weekly #1st-f-fitness digests")

    # CORS Configuration
    cors_allowed_origins: str | None = Field(default=None, description="Optional comma-separated list of additional allowed CORS origins")


@lru_cache
def get_settings() -> Settings:
    """Return a cached singleton instance of Settings with SSM parameters prioritized over environment variables."""
    env = os.getenv("ENVIRONMENT", "development").lower()
    env_key = "prod" if env in ("production", "prod") else "dev"

    # Fetch batch parameters from AWS SSM if enabled
    ssm_overrides = _fetch_ssm_parameters(env_key)

    # Instantiate Settings: keyword arguments (SSM) take highest priority,
    # falling back to OS environment variables / .env, and finally model defaults.
    return Settings(**ssm_overrides)
