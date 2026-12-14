# Bill Tracker

A dashboard for checking monthly bills, seeing recorded payment status, and opening bank statements with their transactions.

- `backend/` contains the FastAPI service, Gmail sync, and PostgreSQL migrations.
- `frontend/` contains the React and TypeScript dashboard.
- Expense Statistics compares six months of billed balances, breaks down the selected month by provider and category, and shows debits, credits, and installment amounts from complete card statements. It displays each currency separately.

## Run locally

Use Python 3.12+, Node 20.19+ or 22.12+, and Docker Compose with a reachable PostgreSQL database. Follow [the backend setup](backend/README.md) for a fresh database. If you reuse an existing Bill Inbox database, use its existing connection and encryption settings in `backend/.env`. Run only one scheduled sync against a given mailbox and database.

Start the API on port 8001 in one terminal.

```sh
cd backend
python3.12 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/alembic upgrade head
.venv/bin/bill-inbox serve --port 8001
```

Start the dashboard in another terminal.

```sh
cd frontend
npm ci
npm run dev
```

Open [http://127.0.0.1:5173](http://127.0.0.1:5173). The local frontend server proxies dashboard reads and same-origin payment updates to the API using the token from `backend/.env`. Set `BILL_INBOX_DASHBOARD_API_URL` there if you need a different API address. Both servers bind to the local machine. Keep the existing port 8000 setup for the Gmail OAuth callback when you need to reconnect.

Run `npm run build` in `frontend/` to type-check and build the dashboard. `npm run preview` serves the build locally on port 4173.

## Deploy on Dokploy

Follow the [Dokploy deployment guide](docs/DEPLOY_DOKPLOY.md) to use your existing PostgreSQL server, transfer local bills and payments, connect Gmail, and schedule daily sync.

## How the dashboard counts bills

A statement belongs to the month in which its billing period ends. The totals use the latest statement per account and currency in that month, and currencies are shown separately. The statements table includes earlier statements for the same account. The overview opens to the latest billing month available. The payment panel always shows the latest statement for each account, even when providers have different billing months. Earlier statements remain available from the month picker. Open a statement and choose **Record payment** to enter a payment amount and date, or **Edit** next to a manual entry. Unconfirmed means no payment was recorded in the tracker. Historical settlement confirmations have no payment date. Adding or editing a later manual payment replaces the confirmation for balance calculations. The dashboard then uses the total of recorded payments for that statement. Credits and refunds in a bank statement appear in the transaction list.

On card statements, use **Transactions → Installments** to find entries identified by their bank descriptions. PostgreSQL stores the installment details alongside each transaction. The migration fills in those details for existing transactions, and PostgreSQL generates them as new transactions are imported. The dashboard shows installment numbers when the statement includes them and separates installment charges, related fees and interest, and credits. In **Expense Statistics → Card statement activity → Installments**, select a statement to open its installment entries.

Use **Sync Gmail** in the dashboard header to check for new bills immediately. Manual and scheduled syncing use the same Gmail checkpoint. **Refresh** reloads the data already in Bill Tracker.

Open a Ceylon Electricity Board bill to see units consumed, the charge for those units, this month's charge, the payments CEB applied, and the total due. The first Gmail sync after upgrading revisits previously imported CEB PDFs to fill in the breakdown on the original bills.

In **Expense Statistics → Export CSV**, choose the selected billing month or all months. **Card transactions CSV** includes signed amounts, currencies, and installment details. **Bills CSV** includes card and utility bills, recorded payments, and remaining balances. The billing month filter uses the end date of each statement period.
