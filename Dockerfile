# One image for the whole project. It starts both parts by default (used on Render);
# docker-compose.yml runs the same image twice, once for each part.

# Stage 1: install the libraries
FROM python:3.13-slim AS build
COPY requirements.txt .
RUN python -m venv /venv && /venv/bin/pip install --no-cache-dir -r requirements.txt

# Stage 2: the image that runs, without pip's leftovers
FROM python:3.13-slim
WORKDIR /app
RUN useradd --create-home app && mkdir storage && chown app:app storage
COPY --from=build /venv /venv
COPY .streamlit .streamlit
COPY backend backend
COPY frontend frontend
COPY sample_data sample_data
COPY run.py docker-entrypoint.sh ./

ENV PATH=/venv/bin:$PATH \
    HOME=/home/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    APP_HOST=0.0.0.0 \
    PORT=8501 \
    APP_DB=/app/storage/insightdeck.db

EXPOSE 8501
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s \
    CMD ["python", "-c", "import os, urllib.request as u; u.urlopen(f\"http://127.0.0.1:{os.environ['PORT']}/_stcore/health\", timeout=4)"]
ENTRYPOINT ["sh", "/app/docker-entrypoint.sh"]
CMD ["python", "run.py"]
