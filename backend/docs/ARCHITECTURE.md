# Architecture

FastAPI handles the Gmail consent callback and reads or writes API data in PostgreSQL. The sync worker uses the same Python package and database and runs as a separate command. The API credential is local. Gmail refresh tokens are encrypted with a key held outside the database, and the callback verifies the mailbox before storing the credential.

The worker lists Gmail message IDs for each source during a backfill. It records a history ID from before the backfill began, then reads each source’s paginated Gmail history from the last successful checkpoint on later runs. The checkpoint advances only after all configured sources succeed. An expired checkpoint or a change to the labels, senders, or start date triggers a backfill. Pending messages with temporary errors are retried independently of Gmail history. PostgreSQL remembers message and MIME part IDs. Each accepted statement is saved in the same transaction as its completed attachment. A session-level advisory lock serializes syncs, while individual attachments commit independently. The database groups statements by source, account, period end, and currency. It links matching copies without changing existing bills or their payments.

The parser layer accepts only validated field sets. PDF bytes and text are processed in memory, with structured issue codes available to the dashboard. The bill balance is computed from the statement's due amount and recorded payments. The current view selects the latest bill for each configured account before applying filters.

## Dokploy deployment

The production image serves the compiled dashboard and its API from a single FastAPI process behind Dokploy's HTTPS proxy. The production entry point authenticates dashboard requests, forwards only the routes used by the dashboard, and requires the dashboard's origin for payment writes and Gmail consent initiation. The local development API continues to use its bearer token. The production process listens on an internal port and applies Alembic migrations before serving traffic.

The existing PostgreSQL service hosts the dedicated application database. Private file mounts supply the Gmail client and sources. Dokploy passes the database connection, encryption key, and PDF passwords to both the web process and the scheduled sync command through the same container configuration. The [deployment guide](../../docs/DEPLOY_DOKPLOY.md) covers setup and transfer of existing data.
