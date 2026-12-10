# Bill Tracker API

A local, single-user FastAPI service that imports Sampath Bank, Commercial Bank, and NDB Bank credit card statements along with Ceylon Electricity Board (CEB) and National Water Supply & Drainage Board eBills from Gmail. It stores bills and payments you record in PostgreSQL. It uses one command for the January 2026 backfill and subsequent daily syncs.

## Start locally

You need Python 3.12 or newer, Docker Compose, and a Google Web application OAuth client with the Gmail API enabled. Its registered redirect URI must be `http://localhost:8000/auth/google/callback`.

```sh
python3.12 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/bill-inbox init-local    # Run only if .env does not exist
docker compose up -d --wait db
.venv/bin/alembic upgrade head
.venv/bin/bill-inbox serve
```

Use an existing `.env` if you have one. The corresponding example lists the required settings. Set `BILL_INBOX_MAILBOX` to your Gmail address and `BILL_INBOX_OAUTH_CLIENT_FILE` to the downloaded client JSON. The local config can use an absolute path to the JSON outside this checkout.

In `sources.toml`, enter the exact Gmail labels, sender addresses, and last four characters of each account. Keep source IDs stable and use one label per account. The Sampath source reads `SAMPATH_BILL_PASSWORD` from the environment or your private `.env`. The example sender values are placeholders. Set Gmail filters to label both the historical messages you want to import and new incoming statements.

Each source's `password_env` variable accepts one password or a comma-separated list. The importer tries them from left to right for each encrypted attachment. For Commercial Bank, use `COMBANK_BILL_PASSWORD='older-password,newer-password'` in the local `.env`. If a password contains a literal comma, wrap that entry in double quotes inside the single-quoted environment value. Use `commercial` as the parser and a unique source ID. For a nested Gmail label, enter the full name including its parent path. NDB statements use parser `ndb` and `NDB_BILL_PASSWORD`. The optional `allow_self_forwarded` flag accepts forwards from the connected Gmail account for that source. The PDF must still match the configured card suffix.

For water bills, set `parser = "water"` and use the last four digits of the water account number, ignoring slashes. The importer reads the HTML or plain-text email body for the amount due, account, and due date. The email subject provides the billing month. It records the bill with a link to the Gmail message and does not store the email body. Water bills are grouped under Utilities on the dashboard.

To validate one PDF before granting Gmail access, run `.venv/bin/bill-inbox check-pdf credit-card /path/to/statement.pdf` or use the `electricity` source ID. The command prints normalized fields locally, with a masked account reference.

## Connect, import, and schedule

With the API running, use a second terminal in the repository:

```sh
.venv/bin/bill-inbox connect       # Approve read-only access in the browser
.venv/bin/bill-inbox check-gmail   # Refreshes access and reads one PDF in memory
.venv/bin/bill-inbox sync          # Backfills from the configured start date
.venv/bin/bill-inbox install-schedule
```

The first successful sync after setup or upgrading to Gmail history checks all selected labels from the configured start date. Later syncs read new email and label changes from Gmail since the last successful sync. If Gmail expires the saved history ID or you change which email qualifies, the next sync checks the full date range again and skips completed imports.

The macOS installer requires a successful scan and registers the same sync command for 07:00 in your Mac's local time zone. Set the Mac to Asia/Colombo if you want 07:00 Sri Lanka time. Docker and the Mac must be available to run the job. Missed days are covered on the next successful run. The API server is needed for reconnection and dashboard requests. The worker can run on its own.

If the status shows `reconnect_required`, run `bill-inbox connect` again. Google OAuth projects configured as External in Testing can issue Gmail refresh tokens that expire after seven days. Google Personal mode avoids that particular expiry for single-account projects. [Google OAuth documentation](https://developers.google.com/identity/protocols/oauth2#expiration)

## Read and record bills

Open [local Swagger UI](http://localhost:8000/docs) and authorize with `BILL_INBOX_API_TOKEN` from your private `.env`. The checked-in [OpenAPI contract](postman/specs/bill-inbox.openapi.json) describes every route. The default bills view shows only the latest bill per account. Pass `view=history` to include older bills. Payment status reflects manual entries.

Bill detail (`GET /v1/bills/{id}`) includes the itemized Sampath transactions in statement order. Each entry has the purchase date, posting date, description, and amount in the statement currency. A negative amount is a credit. When the PDF shows a foreign-currency amount, the original amount and currency are included. These are stored in `bill_transactions` and are separate from manual payment entries.

To import transactions for statements already saved, run `.venv/bin/bill-inbox backfill-transactions`. Repeating it skips statements with complete transaction imports. If a statement needs review, its bill detail shows the extraction issue.

The Sampath format uses the statement date as the period end and leaves the period start empty when the PDF omits it. The CEB layout uses the meter-reading dates and the summary's **Total Due** field. Its separate overdue notice does not supply a general bill due date, so the sampled layout leaves issue and due dates empty. Scans, a missing or incorrect password, and conflicting statements go to `GET /v1/sync/issues`. After correcting the problem, run `.venv/bin/bill-inbox retry <attachment_id>`. The backend stores bill fields and references rather than retaining PDFs or extracted text.

## Verify changes

Create a disposable PostgreSQL database with a name beginning with `test_`, then migrate and test against it. Tests truncate data in that database.

```sh
BILL_INBOX_DATABASE_URL="$TEST_DATABASE_URL" .venv/bin/alembic upgrade head
BILL_INBOX_TEST_DATABASE_URL="$TEST_DATABASE_URL" .venv/bin/pytest -q
```

For the optional HTTP simulation, start `postman simulation run postman/simulations/gmail.sim.yaml --port 4016 --no-history` in another terminal. Set `BILL_INBOX_POSTMAN_ORIGIN=http://127.0.0.1:4016/gmail` when running pytest. The [Postman collection](postman/collections/Bill%20Inbox%20API) uses the variables `baseUrl`, `bearerToken`, `billId`, `paymentAmount`, `paymentDate`, and `idempotencyKey`. Use the payment request only against a bill you intend to record a payment on.
