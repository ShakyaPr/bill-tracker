# syntax=docker/dockerfile:1
FROM node:22-bookworm-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app/backend
RUN groupadd --gid 10001 billtracker \
    && useradd --uid 10001 --gid 10001 --no-create-home billtracker
COPY backend/pyproject.toml backend/alembic.ini ./
COPY backend/bill_inbox/ ./bill_inbox/
COPY backend/migrations/ ./migrations/
RUN pip install --no-cache-dir .
COPY --from=frontend /build/frontend/dist /app/frontend/dist
COPY deploy/start.sh /usr/local/bin/start-bill-tracker
RUN chmod 0555 /usr/local/bin/start-bill-tracker
USER 10001:10001
EXPOSE 8000
CMD ["/usr/local/bin/start-bill-tracker"]
