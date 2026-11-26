FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY . .

RUN mkdir -p /app/runs
EXPOSE 8123

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8123/api/health', timeout=2)"

CMD ["python", "-m", "engine.cli", "serve", "--host", "0.0.0.0", "--port", "8123"]
