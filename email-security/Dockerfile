# yara-python has no prebuilt wheel for this Python yet: compile it here, with a
# compiler the runtime image doesn't carry.
FROM python:3.15-slim-bookworm AS yara-build
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc libc6-dev libssl-dev \
 && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml /src/
RUN python -c "import tomllib; print('\\n'.join(tomllib.load(open('/src/pyproject.toml', 'rb'))['project']['optional-dependencies']['yara']))" > /tmp/yara-req.txt
RUN pip wheel --no-cache-dir --no-deps --wheel-dir /wheels -r /tmp/yara-req.txt

FROM python:3.15-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=yara-build /wheels /wheels
COPY pyproject.toml ./
COPY hannah_email_security ./hannah_email_security
COPY migrations ./migrations
COPY rules ./rules
# Editable, so the migrations are found beside the package.
RUN pip install --no-cache-dir --find-links /wheels -e ".[yara]" && rm -rf /wheels && useradd --system --no-create-home emailsec
USER emailsec
EXPOSE 8100
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/health/ready', timeout=4)"]
CMD ["uvicorn", "hannah_email_security.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8100", "--no-access-log", "--no-server-header", "--no-proxy-headers"]
