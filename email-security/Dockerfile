FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml ./
COPY hannah_email_security ./hannah_email_security
COPY migrations ./migrations
COPY rules ./rules
# Editable, so the migrations are found beside the package.
RUN pip install --no-cache-dir -e ".[yara]" && useradd --system --no-create-home emailsec
USER emailsec
EXPOSE 8100
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/health/ready', timeout=4)"]
CMD ["uvicorn", "hannah_email_security.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8100", "--no-access-log", "--no-server-header", "--no-proxy-headers"]
