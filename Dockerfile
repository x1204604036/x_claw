FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONUTF8=1 SESSION_DATABASE=/state/sessions.sqlite3 PERSONA_DIR=/state/persona TOOL_ROOT=/state/workspace LOG_FILE=/state/logs/app.log MODEL_IO_LOG_FILE=/state/logs/model.log REQUEST_FLOW_LOG_FILE=/state/logs/flow.log
WORKDIR /app
COPY pyproject.toml README.md ./
COPY x_claw ./x_claw
COPY evals ./evals
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 xclaw && mkdir /state && chown xclaw:xclaw /state
USER xclaw
VOLUME ["/state"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready',timeout=3)"
CMD ["uvicorn", "x_claw.web.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-graceful-shutdown", "30"]
