# Container for running one polling pass at a time, e.g. as a Cloud Run job triggered
# by Cloud Scheduler. See docs/DEPLOY.md.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
# House rules for Claude, if the client has written any (the glob makes the file optional).
COPY instructions.example.txt instructions.tx[t] ./
COPY vendor_accounts.example.txt vendor_accounts.tx[t] ./
RUN pip install . && rm -rf build && useradd --create-home --uid 10001 app

USER app
ENTRYPOINT ["python", "-m", "drive_extractor"]
CMD ["run", "--once"]
