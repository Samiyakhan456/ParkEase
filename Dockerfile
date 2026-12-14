# ParkEase API and worker image (the same image runs both; compose picks the command).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv

RUN useradd --create-home --uid 1000 parkease \
    && mkdir -p /data/uploads /data/private \
    && chown -R parkease:parkease /data

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY frontend ./frontend
COPY scripts/seed.py scripts/seed_activity.py scripts/demo.py scripts/deploy_seeded.py scripts/render_start.sh ./scripts/

USER parkease
EXPOSE 8000

# Production-style default; docker-compose.yml overrides it for development (migrate + reload).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
