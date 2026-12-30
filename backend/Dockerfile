# Satu image untuk semua service backend; perintah start berbeda per service
# (lihat infra/docker-compose.yml atau deploy/railway/*.toml). Build context = root repo.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

# pg_dump/pg_restore 18 dari repo PGDG (harus >= versi server: Railway PG 18, server sendiri PG 16) untuk backup
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg postgresql-common \
 && /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y \
 && apt-get install -y --no-install-recommends postgresql-client-18 ffmpeg \
 && apt-get purge -y --auto-remove curl gnupg \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 app
WORKDIR /srv

COPY packages/ara_common /srv/packages/ara_common
COPY backend /srv/backend
COPY knowledge /srv/knowledge
COPY ops /srv/ops
RUN pip install /srv/packages/ara_common /srv/backend

WORKDIR /srv/backend
USER app
EXPOSE 8000
# Sengaja GAGAL bila start command per service belum diset (supaya tidak tampil "Completed" palsu)
CMD ["sh", "-c", "echo 'ERROR: start command belum diset untuk service ini (lihat docs/DEPLOY_RAILWAY.md)' >&2; exit 1"]
