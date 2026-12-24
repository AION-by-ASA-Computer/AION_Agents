"""Backup configuration: env keys, defaults, validation and restic repository."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

BACKUP_DIR_NAME = "_backups"

# Environment keys persisted in data/runtime.env (admin overrides) or .env.
KEY_ENABLED = "AION_BACKUP_ENABLED"
KEY_SCHEDULE_CRON = "AION_BACKUP_SCHEDULE_CRON"
KEY_TIMEZONE = "AION_BACKUP_TIMEZONE"
KEY_KEEP_DAILY = "AION_BACKUP_KEEP_DAILY"
KEY_KEEP_WEEKLY = "AION_BACKUP_KEEP_WEEKLY"
KEY_KEEP_MONTHLY = "AION_BACKUP_KEEP_MONTHLY"
KEY_INCLUDE_SESSIONS = "AION_BACKUP_INCLUDE_SESSIONS"
KEY_DESTINATION = "AION_BACKUP_DESTINATION"
KEY_LOCAL_PATH = "AION_BACKUP_LOCAL_PATH"
KEY_S3_ENDPOINT_URL = "AION_BACKUP_S3_ENDPOINT_URL"
KEY_S3_BUCKET = "AION_BACKUP_S3_BUCKET"
KEY_S3_PREFIX = "AION_BACKUP_S3_PREFIX"
KEY_S3_REGION = "AION_BACKUP_S3_REGION"
KEY_S3_ACCESS_KEY_ID = "AION_BACKUP_S3_ACCESS_KEY_ID"
KEY_S3_SECRET_ACCESS_KEY = "AION_BACKUP_S3_SECRET_ACCESS_KEY"
KEY_REPO_PASSWORD = "AION_BACKUP_REPO_PASSWORD"
KEY_RESTIC_BIN = "AION_BACKUP_RESTIC_BIN"
KEY_ARCHIVE_PASSWORD = "AION_BACKUP_ARCHIVE_PASSWORD"
KEY_ARCHIVE_KEEP = "AION_BACKUP_ARCHIVE_KEEP"
KEY_TIMEOUT_SEC = "AION_BACKUP_TIMEOUT_SEC"
KEY_CHECK_AFTER = "AION_BACKUP_CHECK_AFTER"

ALL_KEYS = (
    KEY_ENABLED,
    KEY_SCHEDULE_CRON,
    KEY_TIMEZONE,
    KEY_KEEP_DAILY,
    KEY_KEEP_WEEKLY,
    KEY_KEEP_MONTHLY,
    KEY_INCLUDE_SESSIONS,
    KEY_DESTINATION,
    KEY_LOCAL_PATH,
    KEY_S3_ENDPOINT_URL,
    KEY_S3_BUCKET,
    KEY_S3_PREFIX,
    KEY_S3_REGION,
    KEY_S3_ACCESS_KEY_ID,
    KEY_S3_SECRET_ACCESS_KEY,
    KEY_REPO_PASSWORD,
    KEY_RESTIC_BIN,
    KEY_ARCHIVE_PASSWORD,
    KEY_ARCHIVE_KEEP,
    KEY_TIMEOUT_SEC,
    KEY_CHECK_AFTER,
)

SECRET_KEYS = frozenset({KEY_S3_SECRET_ACCESS_KEY, KEY_REPO_PASSWORD})

DEFAULTS = {
    "enabled": False,
    "schedule_cron": "0 2 * * *",
    "timezone": "UTC",
    "keep_daily": 7,
    "keep_weekly": 4,
    "keep_monthly": 12,
    "include_sessions": True,
    "destination": "local",
    "local_path": "",
    "s3_endpoint_url": "",
    "s3_bucket": "",
    "s3_prefix": "aion-agent",
    "s3_region": "us-east-1",
    "s3_access_key_id": "",
    "s3_secret_access_key": "",
    "repo_password": "",
    "restic_bin": "restic",
}


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    raw = (os.getenv("AION_DATA_DIR") or "data").strip() or "data"
    p = Path(raw)
    if not p.is_absolute():
        p = repo_root() / p
    return p


def backups_dir() -> Path:
    return data_dir() / BACKUP_DIR_NAME


def default_local_path() -> Path:
    return backups_dir() / "restic"


def _bool(raw: Any, default: bool) -> bool:
    if raw is None:
        return default
    text = str(raw).strip().lower()
    if text == "":
        return default
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


def _int(raw: Any, default: int, minimum: int = 1, maximum: int = 10000) -> int:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        n = int(float(str(raw)))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, n))


@dataclass(frozen=True)
class BackupConfig:
    enabled: bool = False
    schedule_cron: str = "0 2 * * *"
    timezone: str = "UTC"
    keep_daily: int = 7
    keep_weekly: int = 4
    keep_monthly: int = 12
    include_sessions: bool = True
    destination: str = "local"
    local_path: str = ""
    s3_endpoint_url: str = ""
    s3_bucket: str = ""
    s3_prefix: str = "aion-agent"
    s3_region: str = "us-east-1"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    repo_password: str = ""
    restic_bin: str = "restic"

    @classmethod
    def from_mapping(cls, env: Mapping[str, Any]) -> "BackupConfig":
        def g(key: str, default: Any = "") -> Any:
            val = env.get(key)
            return default if val is None else val

        destination = str(g(KEY_DESTINATION, DEFAULTS["destination"])).strip().lower()
        if destination not in ("local", "s3"):
            destination = "local"
        return cls(
            enabled=_bool(g(KEY_ENABLED), DEFAULTS["enabled"]),
            schedule_cron=(
                str(g(KEY_SCHEDULE_CRON, DEFAULTS["schedule_cron"])).strip()
                or DEFAULTS["schedule_cron"]
            ),
            timezone=(str(g(KEY_TIMEZONE, DEFAULTS["timezone"])).strip() or "UTC"),
            keep_daily=_int(g(KEY_KEEP_DAILY), DEFAULTS["keep_daily"]),
            keep_weekly=_int(g(KEY_KEEP_WEEKLY), DEFAULTS["keep_weekly"]),
            keep_monthly=_int(g(KEY_KEEP_MONTHLY), DEFAULTS["keep_monthly"]),
            include_sessions=_bool(
                g(KEY_INCLUDE_SESSIONS), DEFAULTS["include_sessions"]
            ),
            destination=destination,
            local_path=str(g(KEY_LOCAL_PATH, DEFAULTS["local_path"])).strip(),
            s3_endpoint_url=str(
                g(KEY_S3_ENDPOINT_URL, DEFAULTS["s3_endpoint_url"])
            ).strip(),
            s3_bucket=str(g(KEY_S3_BUCKET, DEFAULTS["s3_bucket"])).strip(),
            s3_prefix=str(g(KEY_S3_PREFIX, DEFAULTS["s3_prefix"])).strip().strip("/"),
            s3_region=(
                str(g(KEY_S3_REGION, DEFAULTS["s3_region"])).strip() or "us-east-1"
            ),
            s3_access_key_id=str(
                g(KEY_S3_ACCESS_KEY_ID, DEFAULTS["s3_access_key_id"])
            ).strip(),
            s3_secret_access_key=str(
                g(KEY_S3_SECRET_ACCESS_KEY, DEFAULTS["s3_secret_access_key"])
            ),
            repo_password=str(g(KEY_REPO_PASSWORD, DEFAULTS["repo_password"])),
            restic_bin=(
                str(g(KEY_RESTIC_BIN, DEFAULTS["restic_bin"])).strip() or "restic"
            ),
        )

    @classmethod
    def from_env(cls) -> "BackupConfig":
        return cls.from_mapping(os.environ)

    @property
    def destination_configured(self) -> bool:
        if self.destination == "s3":
            return bool(self.s3_bucket)
        return True

    @property
    def missing_fields(self) -> List[str]:
        missing: List[str] = []
        if not self.repo_password:
            missing.append("repo_password")
        if self.destination == "s3" and not self.s3_bucket:
            missing.append("s3_bucket")
        return missing

    @property
    def configured(self) -> bool:
        return not self.missing_fields

    def local_repo_path(self) -> Path:
        raw = self.local_path or ""
        p = Path(raw).expanduser() if raw else default_local_path()
        if not p.is_absolute():
            p = repo_root() / p
        return p.resolve()

    def restic_repository(self) -> str:
        if self.destination == "s3":
            endpoint = self.s3_endpoint_url.strip().rstrip("/")
            bucket = self.s3_bucket.strip().strip("/")
            path = bucket
            if self.s3_prefix:
                path = f"{path}/{self.s3_prefix.strip('/')}"
            if endpoint:
                if "://" not in endpoint:
                    endpoint = f"https://{endpoint}"
                return f"s3:{endpoint}/{path}"
            region = self.s3_region.strip() or "us-east-1"
            return f"s3:s3.{region}.amazonaws.com/{path}"
        return str(self.local_repo_path())

    def restic_env(self) -> Dict[str, str]:
        env = dict(os.environ)
        env["RESTIC_REPOSITORY"] = self.restic_repository()
        env["RESTIC_PASSWORD"] = self.repo_password
        if self.destination == "s3":
            if self.s3_access_key_id:
                env["AWS_ACCESS_KEY_ID"] = self.s3_access_key_id
            if self.s3_secret_access_key:
                env["AWS_SECRET_ACCESS_KEY"] = self.s3_secret_access_key
            env["AWS_DEFAULT_REGION"] = self.s3_region or "us-east-1"
        return env

    def public_dict(self) -> Dict[str, Any]:
        """Config suitable for the admin UI: no secret values, only set flags."""
        return {
            "enabled": self.enabled,
            "schedule_cron": self.schedule_cron,
            "timezone": self.timezone,
            "keep_daily": self.keep_daily,
            "keep_weekly": self.keep_weekly,
            "keep_monthly": self.keep_monthly,
            "include_sessions": self.include_sessions,
            "destination": self.destination,
            "local_path": self.local_path,
            "s3_endpoint_url": self.s3_endpoint_url,
            "s3_bucket": self.s3_bucket,
            "s3_prefix": self.s3_prefix,
            "s3_region": self.s3_region,
            "s3_access_key_id": self.s3_access_key_id,
            "s3_secret_access_key_set": bool(self.s3_secret_access_key),
            "repo_password_set": bool(self.repo_password),
            "restic_repository": self.restic_repository(),
            "configured": self.configured,
            "missing_fields": self.missing_fields,
        }


def env_updates_from_payload(
    payload: Mapping[str, Any], current: BackupConfig
) -> Dict[str, str]:
    """Map an admin API payload to env key/values, preserving secrets when omitted."""

    def b(v: Any) -> str:
        return "1" if bool(v) else "0"

    destination = str(payload.get("destination", current.destination)).strip().lower()
    if destination not in ("local", "s3"):
        destination = "local"

    secret_in = payload.get("s3_secret_access_key")
    secret = current.s3_secret_access_key
    if payload.get("clear_s3_secret_access_key"):
        secret = ""
    elif secret_in is not None and str(secret_in) != "":
        secret = str(secret_in)

    password_in = payload.get("repo_password")
    password = current.repo_password
    if payload.get("clear_repo_password"):
        password = ""
    elif password_in is not None and str(password_in) != "":
        password = str(password_in)

    updates = {
        KEY_ENABLED: b(payload.get("enabled", current.enabled)),
        KEY_SCHEDULE_CRON: str(
            payload.get("schedule_cron", current.schedule_cron)
        ).strip(),
        KEY_TIMEZONE: str(payload.get("timezone", current.timezone)).strip() or "UTC",
        KEY_KEEP_DAILY: str(payload.get("keep_daily", current.keep_daily)),
        KEY_KEEP_WEEKLY: str(payload.get("keep_weekly", current.keep_weekly)),
        KEY_KEEP_MONTHLY: str(payload.get("keep_monthly", current.keep_monthly)),
        KEY_INCLUDE_SESSIONS: b(
            payload.get("include_sessions", current.include_sessions)
        ),
        KEY_DESTINATION: destination,
        KEY_LOCAL_PATH: str(payload.get("local_path", current.local_path)).strip(),
        KEY_S3_ENDPOINT_URL: str(
            payload.get("s3_endpoint_url", current.s3_endpoint_url)
        ).strip(),
        KEY_S3_BUCKET: str(payload.get("s3_bucket", current.s3_bucket)).strip(),
        KEY_S3_PREFIX: str(payload.get("s3_prefix", current.s3_prefix))
        .strip()
        .strip("/"),
        KEY_S3_REGION: str(payload.get("s3_region", current.s3_region)).strip()
        or "us-east-1",
        KEY_S3_ACCESS_KEY_ID: str(
            payload.get("s3_access_key_id", current.s3_access_key_id)
        ).strip(),
        KEY_S3_SECRET_ACCESS_KEY: secret,
        KEY_REPO_PASSWORD: password,
    }
    return updates


def local_repo_path_allowed(cfg: BackupConfig) -> bool:
    """Local repositories must live under ``<data>/_backups`` (never in sessions)."""
    try:
        root = backups_dir().resolve()
        path = cfg.local_repo_path().resolve()
    except OSError:
        return False
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    return bool(rel.parts)


def validate_config(cfg: BackupConfig) -> Optional[str]:
    """Return an error code for an invalid config, or None when valid."""
    from src.runtime.cron_expression import (
        expand_cron_dow,
        parse_cron_fields,
        validate_cron_expression,
    )

    try:
        validate_cron_expression(cfg.schedule_cron, cfg.timezone)
        fields = parse_cron_fields(cfg.schedule_cron)
        expand_cron_dow(fields["day_of_week"])
    except ValueError:
        return "invalid_schedule"
    for value in (cfg.keep_daily, cfg.keep_weekly, cfg.keep_monthly):
        if value < 1 or value > 10000:
            return "invalid_retention"
    if cfg.destination not in ("local", "s3"):
        return "invalid_destination"
    if cfg.destination == "s3" and not cfg.s3_bucket:
        return "s3_bucket_required"
    if cfg.destination == "local" and not local_repo_path_allowed(cfg):
        return "invalid_local_path"
    if cfg.s3_bucket and (
        any(c.isspace() for c in cfg.s3_bucket) or "/" in cfg.s3_bucket
    ):
        return "invalid_s3_bucket"
    if cfg.s3_endpoint_url and any(c.isspace() for c in cfg.s3_endpoint_url):
        return "invalid_s3_endpoint"
    for value in (
        cfg.schedule_cron,
        cfg.timezone,
        cfg.local_path,
        cfg.s3_endpoint_url,
        cfg.s3_bucket,
        cfg.s3_prefix,
        cfg.s3_region,
        cfg.s3_access_key_id,
        cfg.s3_secret_access_key,
        cfg.repo_password,
    ):
        if "\n" in value or "\r" in value:
            return "invalid_value"
    if cfg.enabled and not cfg.configured:
        return "incomplete_config"
    # restic accepts short passphrases but production backups deserve more.
    if cfg.repo_password and len(cfg.repo_password) < 8:
        return "weak_password"
    return None
