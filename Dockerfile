FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    WEB_HOST=0.0.0.0 \
    WEB_PORT=8765 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright

WORKDIR /app

# Copy application files
COPY webapp /app/webapp
COPY start_web.sh VERSION README_WEB.md requirements-web.txt /app/

# Ensure start script is executable and data directory exists
RUN chmod +x /app/start_web.sh \
    && /app/start_web.sh --prepare-only \
    && /app/.venv/bin/python -m playwright install --with-deps chromium \
    && mkdir -p /app/data

VOLUME ["/app/data"]

EXPOSE 8765

CMD ["/app/start_web.sh"]
