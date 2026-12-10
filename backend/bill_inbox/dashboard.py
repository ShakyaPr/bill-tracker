import base64
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from sqlalchemy.engine import Engine
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from starlette.staticfiles import StaticFiles

from bill_inbox.api import create_app
from bill_inbox.config import Settings
from bill_inbox.db import sessions
from bill_inbox.gmail import GoogleError, client_credentials, oauth_url

READ_API = re.compile(
    r"/api/(?:bills(?:/[0-9]+)?|sync/(?:status|runs/[0-9]+)|exports/(?:bills|transactions)\.csv)"
)
POST_API = re.compile(r"/api/(?:bills/[0-9]+/payments|sync/run)")
PAYMENT_EDIT = re.compile(r"/api/bills/[0-9]+/payments/[0-9]+")


def create_dashboard_app(
    settings: Settings | None = None,
    *,
    engine: Engine | None = None,
    frontend_dir: Path = Path("/app/frontend/dist"),
) -> FastAPI:
    """Serve one private HTTPS dashboard behind the Dokploy proxy."""
    settings = settings or Settings()
    redirect = urlsplit(settings.redirect_uri)
    if (
        redirect.scheme != "https"
        or not redirect.hostname
        or redirect.username is not None
        or redirect.path != "/auth/google/callback"
        or redirect.query
        or redirect.fragment
    ):
        raise ValueError("Configure the HTTPS dashboard OAuth callback URL.")
    if settings.dashboard_username is None or settings.dashboard_password is None:
        raise ValueError("Configure a dashboard username and password.")
    settings.cipher()
    settings.sources()
    try:
        client_credentials(settings.oauth_client_file, settings.redirect_uri)
    except GoogleError:
        raise ValueError("Mount the Google Web client JSON with the HTTPS callback URL.") from None

    origin = f"https://{redirect.netloc}"
    password = settings.dashboard_password.get_secret_value()
    expected_basic = base64.b64encode(f"{settings.dashboard_username}:{password}".encode())
    bearer = f"Bearer {settings.api_token.get_secret_value()}".encode("ascii")
    app = create_app(settings, engine=engine)
    db = sessions(app.state.db_engine)

    @app.middleware("http")
    async def protect_dashboard(request: Request, call_next):
        path = request.url.path
        method = request.method
        if path == "/healthz" and method == "GET":
            return PlainTextResponse("ok")
        if request.headers.get("host", "").casefold() != redirect.netloc.casefold():
            return PlainTextResponse("Unknown host", status_code=421)

        scheme, _, credential = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "basic" or not secrets.compare_digest(
            credential.encode(), expected_basic
        ):
            return PlainTextResponse(
                "Sign in to Bill Tracker.",
                status_code=401,
                headers={
                    "WWW-Authenticate": 'Basic realm="Bill Tracker", charset="UTF-8"',
                    "Cache-Control": "no-store",
                },
            )

        if path.startswith("/api/"):
            read = method == "GET" and READ_API.fullmatch(path)
            write = (method == "POST" and POST_API.fullmatch(path)) or (
                method == "PATCH" and PAYMENT_EDIT.fullmatch(path)
            )
            if not (read or write):
                return PlainTextResponse("Unknown dashboard endpoint", status_code=404)
            if write and (
                request.headers.get("origin") != origin
                or request.headers.get("content-type", "").split(";")[0].strip()
                != "application/json"
            ):
                return PlainTextResponse("Dashboard origin required", status_code=403)
            api_path = "/v1/" + path.removeprefix("/api/")
            request.scope["path"] = api_path
            request.scope["raw_path"] = api_path.encode("ascii")
            request.scope["headers"] = [
                (name, value)
                for name, value in request.scope["headers"]
                if name.lower() != b"authorization"
            ] + [(b"authorization", bearer)]
        elif path.startswith(("/v1", "/docs", "/redoc", "/openapi.json")):
            return PlainTextResponse("Not found", status_code=404)
        elif (
            path == "/connect-gmail"
            and method == "POST"
            and request.headers.get("origin") != origin
        ):
            return PlainTextResponse("Dashboard origin required", status_code=403)

        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self' https://accounts.google.com"
        )
        return response

    @app.get("/connect-gmail", response_class=HTMLResponse, include_in_schema=False)
    def gmail_connection_page() -> str:
        return (
            '<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>Connect Gmail · Bill Tracker</title><h1>Connect Gmail</h1>"
            "<p>Authorize read-only access to your bill emails.</p>"
            '<form method="post"><button type="submit">Continue to Google</button></form>'
            '<p><a href="/">Back to dashboard</a></p></html>'
        )

    @app.post("/connect-gmail", include_in_schema=False)
    def connect_gmail() -> RedirectResponse:
        try:
            destination = oauth_url(settings, db)
        except GoogleError as error:
            raise HTTPException(503, error.code) from None
        return RedirectResponse(destination, status_code=303)

    app.mount("/", StaticFiles(directory=frontend_dir, html=True))
    return app
