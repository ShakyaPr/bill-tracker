# Deploy Bill Tracker on Dokploy

The production Compose file builds a single `bill-tracker` container with the dashboard, FastAPI backend, and sync command. Dokploy serves it over HTTPS. The container connects to a dedicated database on your existing PostgreSQL server and applies database migrations on startup.

## 1. Choose the dashboard domain

Create a DNS A record for a subdomain such as `bills.example.com` pointing to your VPS. Use the same hostname for DNS, Dokploy, and Google OAuth. For a regular Let's Encrypt setup, the VPS must accept traffic on ports 80 and 443. Keep the GitHub repository private and give the Dokploy GitHub integration access to it. [Dokploy domain setup](https://docs.dokploy.com/docs/core/domains)

## 2. Create a database and login on the existing PostgreSQL server

Open the existing PostgreSQL service in Dokploy and copy its internal hostname and port. Use that hostname on the shared Docker network, typically `dokploy-network`. If PostgreSQL runs in a different Docker network, connect the app and the database through a shared private network before deploying. The PostgreSQL service needs no new published port. [Dokploy Compose networking](https://docs.dokploy.com/docs/core/docker-compose/domains)

From the VPS over SSH, identify the running PostgreSQL container with `docker ps`, then open `psql` as an existing PostgreSQL administrator. Replace the placeholders with the container name and the PostgreSQL administrator username.

```sh
PG_CONTAINER=your-existing-postgres-container
PG_ADMIN=your-postgres-admin
docker exec -it "$PG_CONTAINER" psql -U "$PG_ADMIN" -d postgres
```

In `psql`, create the dedicated login and database. The password prompt keeps the new password out of command history. A long random hexadecimal password can be used as-is in the connection URL.

```sql
CREATE ROLE bill_tracker_app LOGIN;
\password bill_tracker_app
CREATE DATABASE bill_tracker OWNER bill_tracker_app;
REVOKE CONNECT ON DATABASE bill_tracker FROM PUBLIC;
\q
```

The application's connection URL will look like this. Percent-encode special characters in the password segment. For example, a password of `demo@word` becomes `demo%40word` in the URL. Keep the final `@` as the separator before the hostname. [SQLAlchemy URL escaping](https://docs.sqlalchemy.org/en/20/core/engines.html#escaping-special-characters-such-as-signs-in-passwords)

```text
postgresql+psycopg://bill_tracker_app:PASSWORD@INTERNAL_POSTGRES_HOST:5432/bill_tracker
```

## 3. Move your existing bills and payments

Complete this step **before the first deployment** to carry over existing bills, transactions, manual payments, historical settlements, and the Gmail sync checkpoint. Pause the Mac's scheduled sync and stop entering payments locally while you make the cutover. For a fresh dashboard, skip the restore and proceed to Google OAuth setup.

If you installed the repository's macOS schedule, disable and unload that job before taking the dump.

```sh
launchctl disable "gui/$(id -u)/local.bill-inbox.sync"
launchctl bootout "gui/$(id -u)/local.bill-inbox.sync"
```

On your Mac, run this in `bill-tracker/backend`. The example uses this repository's local Compose database. If your app uses another database, dump the database configured in your local `BILL_INBOX_DATABASE_URL` instead.

```sh
umask 077
docker compose exec -T db pg_dump -U bill_inbox -d bill_inbox \
  --format=custom --no-owner --no-privileges > bill-tracker.dump
scp bill-tracker.dump your-ssh-user@your-vps:~/bill-tracker.dump
```

On the VPS, restore into the empty `bill_tracker` database. Use the `PG_CONTAINER` and `PG_ADMIN` settings from step 2. The local Compose database uses PostgreSQL 17. Use PostgreSQL 17 or newer for this restore. [PostgreSQL dump](https://www.postgresql.org/docs/17/app-pgdump.html) · [PostgreSQL restore](https://www.postgresql.org/docs/17/app-pgrestore.html)

```sh
docker exec -i "$PG_CONTAINER" pg_restore -U "$PG_ADMIN" \
  --dbname=bill_tracker --role=bill_tracker_app \
  --no-owner --no-privileges --exit-on-error --single-transaction \
  < "$HOME/bill-tracker.dump"

docker exec -it "$PG_CONTAINER" psql -U "$PG_ADMIN" -d bill_tracker \
  -c 'SELECT (SELECT count(*) FROM bills) AS bills, (SELECT count(*) FROM bill_transactions) AS transactions, (SELECT count(*) FROM payments) AS payments;'
```

Keep the dump private. To reuse an existing Gmail connection after restoring, use the same Google Web OAuth client and copy the exact local `BILL_INBOX_ENCRYPTION_KEY` into Dokploy. A new OAuth client or an expired refresh token requires reconnecting Gmail. Keep the encryption key backed up separately from the database.

## 4. Register the HTTPS Gmail callback

For a new installation, follow the [Gmail OAuth setup guide](GMAIL_OAUTH.md) to create your own Google project and Web OAuth client. If you are moving an existing Bill Tracker deployment to this VPS and keeping the same Google client, follow the steps below.

1. In Google Cloud Console, open **Google Auth Platform → Clients** and select the existing **Web application** client.
2. Add `https://bills.example.com/auth/google/callback` to **Authorized redirect URIs**, substituting your own hostname. Keep your localhost URI if you still use it for development.
3. Save the client and download its JSON for the Dokploy file mount. Confirm that its `web.redirect_uris` list includes the exact HTTPS callback. If you use an existing private copy of the JSON, update the list there after registering the URL in Google Cloud.
4. Confirm the Gmail API is enabled for this project. If the OAuth app is External and in Testing, Google normally expires this app's Gmail refresh token after seven days. Plan to reconnect or use an audience/publishing configuration suitable for ongoing personal use. [Google Web OAuth guide](https://developers.google.com/identity/protocols/oauth2/web-server) · [Google refresh token expiration](https://developers.google.com/identity/protocols/oauth2#expiration)

## 5. Configure and deploy Docker Compose

1. Push the deployment commit to the branch Dokploy will read. For example, run `git push origin main` from the repository root if you deploy from `main`.
2. In Dokploy, open your project and create a **Docker Compose** service. Select the **Docker Compose** mode, configure the GitHub repository and deployment branch, and enter `compose.dokploy.yaml` as the Compose path. This setup uses the shared Docker network, so leave **Isolated Deployments** off. [Dokploy Compose setup](https://docs.dokploy.com/docs/core/docker-compose)
3. In **Environment**, use [the environment template](../deploy/dokploy.env.example). Fill in the PostgreSQL URL from step 2, the HTTPS OAuth callback, the Gmail address, a dashboard login, the API token, and the encryption key. Copy every PDF password variable named by your local `sources.toml`, preserving comma-separated password lists. Use a distinct dashboard password of at least 20 characters and an API token of at least 32 characters. `openssl rand -hex 32` can generate either. For a new database, generate a Fernet encryption key from the repository root with the command below.

   ```sh
   backend/.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
   ```
4. Under **Advanced → Mounts**, create one **File Mount** per row. In **File Path**, enter only the filename. In **Content**, paste the full contents of the corresponding private file.

   | File Path | Content |
   | --- | --- |
   | `google-client.json` | Google Web OAuth client JSON from step 4 |
   | `sources.toml` | Your existing `backend/sources.toml` with all credit card and utility sources |

   The Compose form has two fields. The saved mount list may show `/` as the default mount path. Leave that value as displayed. Dokploy saves the files under its persistent `../files` folder, and the `volumes` entries in [`compose.dokploy.yaml`](../compose.dokploy.yaml) mount them under `/run/bill-tracker/` inside the container. [Dokploy Compose file mounts](https://docs.dokploy.com/docs/core/troubleshooting/volumes-mounts#creating-configuration-files)

5. Under **Domains**, add your hostname and select service `bill-tracker`. Set **Container Port** to `8000`, keep the path at `/`, and enable HTTPS with Let's Encrypt. Keep the default entrypoints so Dokploy redirects HTTP to HTTPS. Deploy after saving the domain. [Dokploy Compose domains](https://docs.dokploy.com/docs/core/docker-compose/domains) · [HTTPS entrypoints](https://docs.dokploy.com/docs/core/domains#understanding-custom-entrypoint)
6. Check **Logs** and **Monitoring**. The container should finish its Alembic migrations and become healthy. Open `https://bills.example.com` and enter the dashboard credentials at the browser login prompt. If you migrated data, check a known statement and one of its existing payments.

## 6. Verify Gmail and schedule daily sync

1. In Dokploy, open the terminal for the running `bill-tracker` container and run `bill-inbox check-gmail`. This checks the authorization and source labels. If you need to authorize or reconnect, visit `https://bills.example.com/connect-gmail`, select **Continue to Google**, and approve access using the configured Gmail account. Then rerun the check.
2. Run `bill-inbox sync` in that container. A database with no sync checkpoint imports matching emails starting January 1, 2026, by default. A restored database uses its saved checkpoint if Gmail still accepts it and the source configuration matches. The import can recover from an expired checkpoint and deduplicates statements using the restored records.
3. In the Compose service's **Schedules** tab, add a **Compose Job** for service `bill-tracker` and command `bill-inbox sync`. Use `0 7 * * *` with timezone `Asia/Colombo`. If the available scheduler is set to UTC, use `30 1 * * *` for 7:00 a.m. Sri Lanka time. Run the job once from Dokploy and check its log. Leave the Mac's scheduled sync paused once the VPS takes over. [Dokploy scheduled jobs](https://docs.dokploy.com/docs/core/schedule-jobs) · [Schedule timezone support](https://github.com/Dokploy/dokploy/pull/3190)
4. Include the new `bill_tracker` database in your VPS backup routine so that recorded payments survive a restore. Keep private copies of the environment settings and the two mounted files for redeployment. [Dokploy database backups](https://docs.dokploy.com/docs/core/databases#backups)

## Troubleshoot a failed first deployment

| Symptom | Check |
| --- | --- |
| PostgreSQL hostname in the error contains `@` | Check for an unescaped `@` in the password segment of `BILL_INBOX_DATABASE_URL`. Encode it as `%40`, save the environment setting, and redeploy. If the error exposed part of the password, replace the application role's password. |
| Cannot resolve or reach PostgreSQL | Use the database's internal hostname and port. Verify the database and app share a Docker network. |
| PostgreSQL password authentication fails | Verify the new application role and password. Percent-encode password characters when building the URL. |
| Compose cannot find a bind mount | Verify both file names under **Advanced → Mounts**. Mounted files must be readable by the app's container user, UID 10001. |
| Google reports `redirect_uri_mismatch` | Verify the exact HTTPS callback in Google Cloud, in the mounted JSON, and in the Dokploy environment. |
| The dashboard responds with `Unknown host` | Verify that the domain in the browser matches the hostname in `BILL_INBOX_REDIRECT_URI` and that the proxy preserves it. |
| The worker reports missing labels or failed PDF decryption | Compare the mounted `sources.toml` and the PDF password variables with the working local setup. Redeploy after making corrections. |
