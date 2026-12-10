import argparse
import json
import os
import plistlib
import subprocess
import sys
import webbrowser
from dataclasses import asdict
from datetime import date
from pathlib import Path

import httpx
import uvicorn
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from bill_inbox.api import RUN_FIELDS, columns, create_app
from bill_inbox.config import Settings, parse_sender
from bill_inbox.db import SyncInProgress, SyncRun, database, sessions
from bill_inbox.gmail import Google, GoogleError
from bill_inbox.parsers import LAYOUT_PARSERS, NeedsReview, extract_text, parse_statement
from bill_inbox.settlements import settle_through
from bill_inbox.sync import Sync, pdf_bytes, pdf_parts
from bill_inbox.water import bill_from_email

LAUNCH_LABEL = "local.bill-inbox.sync"


def init_local() -> None:
    import secrets

    env = Path(".env")
    if env.exists():
        raise ValueError("Local .env already exists.")
    candidates = list(Path.cwd().glob("client_secret*.json"))
    credentials = candidates[0] if len(candidates) == 1 else Path("private/google-client.json")
    password = secrets.token_hex(24)
    template = Path(".env.example").read_text()
    content = (
        template.replace("replace-with-random-hex", password)
        .replace("replace-with-a-random-token-at-least-32-characters", secrets.token_urlsafe(40))
        .replace("replace-with-a-Fernet-key", Fernet.generate_key().decode())
        .replace("private/google-client.json", str(credentials))
    )
    descriptor = os.open(env, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(content)
    sources = Path("sources.toml")
    try:
        with sources.open("x") as stream:
            stream.write(Path("sources.example.toml").read_text())
        sources.chmod(0o600)
    except FileExistsError:
        pass
    print("Created local configuration. Set BILL_INBOX_MAILBOX and edit sources.toml.")


def smoke_gmail(sync: Sync) -> None:
    sources = sync.settings.sources()
    token = sync.access_token()
    labels = sync.google.labels(token)
    missing = [source.id for source in sources.values() if source.label not in labels]
    if missing:
        print("Missing label for source IDs: " + ", ".join(missing), file=sys.stderr)
        raise GoogleError("configured_labels_missing")
    for source in sources.values():
        for message_id in sync.google.message_ids(token, labels[source.label], sync.cutoff_ms):
            incoming = sync.google.message(token, message_id)
            if int(incoming["internalDate"]) < sync.cutoff_ms:
                continue
            payload = incoming["payload"]
            from_headers = [
                header["value"]
                for header in payload.get("headers", [])
                if header["name"].casefold() == "from"
            ]
            if len(from_headers) != 1 or not source.accepts_sender(
                parse_sender(from_headers[0]), sync.settings.mailbox
            ):
                continue
            if source.parser == "water":
                bill_from_email(sync.google, token, message_id, payload, source)
                print(
                    f"Refreshed Gmail access, resolved {len(sources)} labels and read a water bill email."
                )
                return
            for _, body in pdf_parts(payload):
                pdf = pdf_bytes(sync.google, token, message_id, body, sync.settings.max_pdf_bytes)
                if pdf.startswith(b"%PDF-"):
                    print(
                        f"Refreshed Gmail access, resolved {len(sources)} labels and read a PDF in memory."
                    )
                    return
    raise GoogleError("no_matching_statement")


def schedule(engine) -> None:
    if sys.platform != "darwin":
        raise ValueError("The bundled schedule uses macOS launchd.")
    with sessions(engine)() as session:
        if session.scalar(select(SyncRun.id).where(SyncRun.status == "succeeded").limit(1)) is None:
            raise ValueError("Run a successful full sync before installing the daily schedule.")
    executable = Path(sys.argv[0]).absolute()
    launch_dir = Path.home() / "Library" / "LaunchAgents"
    path = launch_dir / f"{LAUNCH_LABEL}.plist"
    launch_dir.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    existing = subprocess.run(
        ["launchctl", "print", f"{domain}/{LAUNCH_LABEL}"], capture_output=True, check=False
    )
    if existing.returncode == 0:
        subprocess.run(["launchctl", "bootout", f"{domain}/{LAUNCH_LABEL}"], check=True)
    configuration = {
        "Label": LAUNCH_LABEL,
        "ProgramArguments": [str(executable), "sync"],
        "WorkingDirectory": str(Path.cwd()),
        "StartCalendarInterval": {"Hour": 7, "Minute": 0},
        "ProcessType": "Background",
    }
    with path.open("wb") as stream:
        plistlib.dump(configuration, stream)
    subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True)
    print("Installed the daily sync for 07:00 in your Mac's local time zone.")


def main() -> int:
    parser = argparse.ArgumentParser(prog="bill-inbox")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-local", help="Create ignored local configuration files")
    serve = commands.add_parser("serve", help="Start the local API")
    serve.add_argument("--port", type=int, default=8000)
    commands.add_parser("connect", help="Open the Gmail consent screen in your browser")
    commands.add_parser(
        "check-gmail", help="Verify a token refresh, configured labels, and one PDF"
    )
    check_pdf = commands.add_parser(
        "check-pdf", help="Validate a local sample with a configured parser"
    )
    check_pdf.add_argument("source_id")
    check_pdf.add_argument("pdf", type=Path)
    commands.add_parser("sync", help="Backfill and poll the configured Gmail labels")
    commands.add_parser(
        "backfill-transactions", help="Import transactions from stored bank statements"
    )
    settlement = commands.add_parser(
        "settle-through", help="Confirm historical balances as settled"
    )
    settlement.add_argument("cutoff", type=date.fromisoformat)
    retry = commands.add_parser("retry", help="Retry one unresolved attachment")
    retry.add_argument("attachment_id", type=int)
    commands.add_parser("install-schedule", help="Install the 07:00 macOS launchd job")
    args = parser.parse_args()

    try:
        if args.command == "init-local":
            init_local()
            return 0
        settings = Settings()
        if args.command == "serve":
            uvicorn.run(create_app(settings), host="127.0.0.1", port=args.port, access_log=False)
            return 0
        if args.command == "check-pdf":
            source = settings.sources().get(args.source_id)
            if source is None:
                raise ValueError("Unknown source ID.")
            if source.parser == "water":
                raise ValueError("Water bills are read from the Gmail message body.")
            if args.pdf.stat().st_size > settings.max_pdf_bytes:
                raise NeedsReview("pdf_size_limit")
            extracted = extract_text(
                args.pdf.read_bytes(),
                settings.pdf_passwords(source),
                layout=source.parser in LAYOUT_PARSERS,
            )
            print(json.dumps(asdict(parse_statement(extracted, source)), default=str))
            return 0
        if args.command == "connect":
            response = httpx.post(
                "http://localhost:8000/v1/gmail/connect",
                headers={"Authorization": f"Bearer {settings.api_token.get_secret_value()}"},
                timeout=15,
                trust_env=False,
            )
            if response.status_code != 200:
                print(
                    f"Could not start Gmail authorization (HTTP {response.status_code}).",
                    file=sys.stderr,
                )
                return 1
            if not webbrowser.open(response.json()["authorization_url"]):
                print(
                    "Could not open a browser. Open the authorization URL from the local API.",
                    file=sys.stderr,
                )
                return 1
            print("Approve Gmail access in the open browser tab.")
            return 0

        engine = database(settings)
        try:
            if args.command == "settle-through":
                print(json.dumps({"statements_confirmed": settle_through(engine, args.cutoff)}))
                return 0
            if args.command == "install-schedule":
                schedule(engine)
                return 0
            with httpx.Client(timeout=30, trust_env=False) as client:
                sync = Sync(settings, engine, Google(settings, client))
                if args.command == "check-gmail":
                    smoke_gmail(sync)
                    return 0
                if args.command == "backfill-transactions":
                    results = sync.backfill_transactions()
                    print(json.dumps(results))
                    return 1 if results["needs_review"] else 0
                attachment_id = args.attachment_id if args.command == "retry" else None
                if attachment_id is not None and attachment_id <= 0:
                    raise ValueError("The attachment ID must be positive.")
                run = sync.run(attachment_id)
                print(json.dumps(columns(run, RUN_FIELDS), default=str))
                return 0 if run.status in {"succeeded", "retry_succeeded"} else 1
        finally:
            engine.dispose()
    except SyncInProgress:
        print("A Gmail sync is already running.", file=sys.stderr)
        return 1
    except (GoogleError, NeedsReview) as error:
        print(str(error), file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print(
            "Database operation failed. Check PostgreSQL, local configuration and migrations.",
            file=sys.stderr,
        )
        return 1
    except httpx.HTTPError:
        print("Could not reach the local API. Start bill-inbox serve first.", file=sys.stderr)
        return 1
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
