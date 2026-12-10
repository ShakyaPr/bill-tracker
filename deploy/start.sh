#!/bin/sh
set -eu

cd /app/backend
alembic upgrade head
exec uvicorn bill_inbox.dashboard:create_dashboard_app --factory --host 0.0.0.0 --port 8000 --no-access-log
