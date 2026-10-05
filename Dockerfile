 FROM python:3.12-slim AS builder
     COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
     WORKDIR /app
     COPY requirements.txt .
     RUN --mount=type=cache,target=/root/.cache/uv \
         uv venv /opt/venv && uv pip install --python /opt/venv/bin/python -r requirements.txt

     FROM python:3.12-slim AS runtime
     COPY --from=builder /opt/venv /opt/venv
     ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1
     RUN useradd -u 10001 -m appuser && mkdir -p /app/data && chown -R appuser:appuser /app
     WORKDIR /app
     COPY app/ /app/app/
     USER appuser
     EXPOSE 8000
     CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
