import csv
import re
import tomllib
from datetime import date, datetime, time
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_CALLBACK = "http://localhost:8000/auth/google/callback"


class Source(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    provider: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1)
    sender: str = Field(pattern=r"^[^@\s]+@[^@\s]+$")
    parser: Literal["credit_card", "electricity", "ceb", "sampath", "commercial", "ndb", "water"]
    account_last4: str = Field(pattern=r"^\d{4}$")
    currency: str = Field(default="LKR", pattern=r"^[A-Z]{3}$")
    date_format: str = "%Y-%m-%d"
    password_env: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]*$")
    fields: dict[str, str] = Field(default_factory=dict)
    allow_self_forwarded: bool = False

    def accepts_sender(self, sender: str, mailbox: str) -> bool:
        sender = sender.casefold()
        return sender == self.sender.casefold() or (
            self.allow_self_forwarded and sender == mailbox.casefold()
        )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BILL_INBOX_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    database_url: SecretStr
    api_token: SecretStr = Field(min_length=32)
    dashboard_username: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._@-]{1,120}$")
    dashboard_password: SecretStr | None = Field(default=None, min_length=20)
    encryption_key: SecretStr
    mailbox: str = Field(pattern=r"^[^@\s]+@[^@\s]+$")
    oauth_client_file: Path
    sources_file: Path = Path("sources.toml")
    redirect_uri: str = DEFAULT_CALLBACK
    import_start: date = date(2026, 1, 1)
    timezone: str = "Asia/Colombo"
    max_pdf_bytes: int = Field(default=12 * 1024 * 1024, ge=1024, le=25 * 1024 * 1024)

    def cipher(self) -> Fernet:
        return Fernet(self.encryption_key.get_secret_value().encode("ascii"))

    def cutoff_ms(self) -> int:
        return int(
            datetime.combine(self.import_start, time.min, ZoneInfo(self.timezone)).timestamp()
            * 1000
        )

    def sources(self) -> dict[str, Source]:
        try:
            data = tomllib.loads(self.sources_file.read_text())
            sources = [Source.model_validate(raw) for raw in data["sources"]]
        except (OSError, ValueError, KeyError, TypeError):
            raise ValueError("Invalid source configuration. Check your sources TOML.") from None
        if not sources or len({source.id for source in sources}) != len(sources):
            raise ValueError("Configure at least one source with a unique source ID.")
        if len({source.label for source in sources}) != len(sources):
            raise ValueError("Configure one unique Gmail label per source account.")
        return {source.id: source for source in sources}

    def pdf_passwords(self, source: Source) -> tuple[str, ...]:
        if not source.password_env:
            return ()
        # Re-read private dotenv values so an operator can fix a PDF password and retry.
        from os import environ

        from dotenv import dotenv_values

        value = environ.get(source.password_env) or dotenv_values(".env").get(source.password_env)
        if not value:
            return ()
        return tuple(
            password.strip()
            for password in next(csv.reader([value], skipinitialspace=True))
            if password.strip()
        )


def parse_sender(header: str) -> str:
    from email.utils import getaddresses

    addresses = getaddresses([header])
    if len(addresses) == 1 and re.fullmatch(r"[^@\s]+@[^@\s]+", addresses[0][1]):
        return addresses[0][1].casefold()
    return ""
