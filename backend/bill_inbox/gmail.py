import base64
import hashlib
import json
import secrets
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from time import sleep
from urllib.parse import quote, urlencode

import httpx
from sqlalchemy import delete
from sqlalchemy.orm import sessionmaker

from bill_inbox.config import Settings
from bill_inbox.db import OAuthState, utcnow

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_URL = "https://gmail.googleapis.com/gmail/v1/users/me"


class GoogleError(Exception):
    def __init__(self, code: str, *, temporary: bool = False):
        super().__init__(code)
        self.code = code
        self.temporary = temporary


def client_credentials(path: Path, redirect_uri: str) -> tuple[str, str]:
    try:
        web = json.loads(path.read_text())["web"]
        if redirect_uri in web["redirect_uris"] and web["client_id"] and web["client_secret"]:
            return web["client_id"], web["client_secret"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise GoogleError("invalid_oauth_client")


def oauth_url(settings: Settings, db: sessionmaker) -> str:
    client_id, _ = client_credentials(settings.oauth_client_file, settings.redirect_uri)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    now = utcnow()
    with db.begin() as session:
        session.execute(delete(OAuthState).where(OAuthState.expires_at <= now))
        session.add(
            OAuthState(
                digest=hashlib.sha256(state.encode()).hexdigest(),
                encrypted_verifier=settings.cipher().encrypt(verifier.encode()),
                expires_at=now + timedelta(minutes=10),
            )
        )
    return (
        AUTH_URL
        + "?"
        + urlencode(
            {
                "client_id": client_id,
                "redirect_uri": settings.redirect_uri,
                "response_type": "code",
                "scope": SCOPE,
                "access_type": "offline",
                "prompt": "consent",
                "login_hint": settings.mailbox,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    )


def consume_state(settings: Settings, db: sessionmaker, state: str) -> str | None:
    with db.begin() as session:
        encrypted = session.scalar(
            delete(OAuthState)
            .where(
                OAuthState.digest == hashlib.sha256(state.encode()).hexdigest(),
                OAuthState.expires_at > utcnow(),
            )
            .returning(OAuthState.encrypted_verifier)
        )
    return settings.cipher().decrypt(encrypted).decode() if encrypted else None


class Google:
    def __init__(self, settings: Settings, client: httpx.Client, wait=sleep):
        self.settings = settings
        self.client = client
        self.wait = wait

    def request(self, method: str, url: str, *, retry: bool = True, **kwargs) -> dict:
        for attempt in range(4 if retry else 1):
            response = None
            try:
                response = self.client.request(method, url, **kwargs)
            except httpx.TransportError:
                error = GoogleError("google_network_error", temporary=True)
            else:
                try:
                    data = response.json()
                except ValueError:
                    data = None
                if response.is_success:
                    if isinstance(data, dict):
                        return data
                    error = GoogleError("invalid_google_response", temporary=True)
                else:
                    error = self.response_error(response.status_code, data)
            if not error.temporary or not retry or attempt == 3:
                raise error from None
            delay = 2**attempt
            if response is not None:
                retry_after = response.headers.get("Retry-After", "")
                if retry_after.isascii() and retry_after.isdigit() and len(retry_after) <= 5:
                    delay = max(delay, min(15, int(retry_after)))
            self.wait(delay)
        raise AssertionError("unreachable")

    @staticmethod
    def response_error(status: int, body: object) -> GoogleError:
        value = body.get("error") if isinstance(body, dict) else None
        if status == 401 or value == "invalid_grant":
            return GoogleError("reconnect_required")
        reasons = (
            {entry.get("reason") for entry in value.get("errors", []) if isinstance(entry, dict)}
            if isinstance(value, dict)
            else set()
        )
        if (
            status in {408, 429}
            or status >= 500
            or reasons & {"rateLimitExceeded", "userRateLimitExceeded"}
        ):
            return GoogleError("google_temporary_error", temporary=True)
        if status == 404:
            return GoogleError("gmail_item_missing")
        if status == 403:
            if reasons & {"accessNotConfigured", "serviceDisabled"}:
                return GoogleError("gmail_api_disabled")
            return GoogleError("gmail_access_denied")
        return GoogleError("google_request_rejected")

    def token(self, **fields) -> dict:
        client_id, client_secret = client_credentials(
            self.settings.oauth_client_file, self.settings.redirect_uri
        )
        return self.request(
            "POST",
            TOKEN_URL,
            retry=fields.get("grant_type") == "refresh_token",
            data={"client_id": client_id, "client_secret": client_secret, **fields},
        )

    def exchange(self, code: str, verifier: str) -> dict:
        result = self.token(
            grant_type="authorization_code",
            code=code,
            code_verifier=verifier,
            redirect_uri=self.settings.redirect_uri,
        )
        if not result.get("refresh_token") or not result.get("access_token"):
            raise GoogleError("offline_access_missing")
        if SCOPE not in result.get("scope", "").split():
            raise GoogleError("gmail_scope_missing")
        return result

    def refresh(self, refresh_token: str) -> dict:
        result = self.token(grant_type="refresh_token", refresh_token=refresh_token)
        if not result.get("access_token"):
            raise GoogleError("invalid_google_response")
        return result

    def get(self, access_token: str, path: str, **params) -> dict:
        return self.request(
            "GET",
            f"{GMAIL_URL}/{path}",
            headers={"Authorization": f"Bearer {access_token}"},
            params=params,
        )

    def profile(self, access_token: str) -> str:
        return self.get(access_token, "profile").get("emailAddress", "")

    def labels(self, access_token: str) -> dict[str, str]:
        return {
            label["name"]: label["id"]
            for label in self.get(access_token, "labels").get("labels", [])
        }

    @staticmethod
    def read_history_id(response: dict) -> str:
        value = response.get("historyId")
        if not isinstance(value, str) or not (
            1 <= len(value) <= 20 and value.isascii() and value.isdigit()
        ):
            raise GoogleError("invalid_google_history_id")
        return value

    def mailbox_history_id(self, access_token: str) -> str:
        return self.read_history_id(self.get(access_token, "profile"))

    def history_changes(
        self, access_token: str, label_id: str, start_history_id: str
    ) -> tuple[set[str], str]:
        params = {
            "startHistoryId": start_history_id,
            "labelId": label_id,
            "historyTypes": ["messageAdded", "labelAdded", "labelRemoved"],
            "maxResults": 500,
        }
        message_ids: set[str] = set()
        for page in self.pages(access_token, "history", **params):
            for change in page.get("history", []):
                message_ids.update(
                    item["message"]["id"] for item in change.get("messagesAdded", [])
                )
                message_ids.update(
                    item["message"]["id"]
                    for item in change.get("labelsAdded", [])
                    if label_id in item.get("labelIds", [])
                )
                message_ids.update(
                    item["message"]["id"]
                    for item in change.get("labelsRemoved", [])
                    if {"SPAM", "TRASH"}.intersection(item.get("labelIds", []))
                )
        latest = self.read_history_id(page)
        if int(latest) < int(start_history_id):
            raise GoogleError("gmail_history_moved_backwards")
        return message_ids, latest

    def message_ids(self, access_token: str, label_id: str, cutoff_ms: int) -> Iterator[str]:
        params = {"labelIds": label_id, "q": f"after:{cutoff_ms // 1000 - 1}", "maxResults": 500}
        for page in self.pages(access_token, "messages", **params):
            yield from (message["id"] for message in page.get("messages", []))

    def pages(self, access_token: str, path: str, **params) -> Iterator[dict]:
        page_tokens = set()
        while True:
            page = self.get(access_token, path, **params)
            yield page
            next_page = page.get("nextPageToken")
            if not next_page:
                return
            if next_page in page_tokens:
                raise GoogleError("repeated_page_token")
            page_tokens.add(next_page)
            params["pageToken"] = next_page

    def message(self, access_token: str, message_id: str) -> dict:
        return self.get(access_token, f"messages/{quote(message_id, safe='')}", format="full")

    def attachment(self, access_token: str, message_id: str, attachment_id: str) -> dict:
        return self.get(
            access_token,
            f"messages/{quote(message_id, safe='')}/attachments/{quote(attachment_id, safe='')}",
        )
