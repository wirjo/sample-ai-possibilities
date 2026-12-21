# ARM64 is AgentCore Runtime's default architecture.
FROM --platform=linux/arm64 ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /app

# zeos installs from a git URL (requirements.txt); the base image needs git
# for pip/uv to fetch it at build time.
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# Dependencies first, for layer caching -- these change far less often than
# application code.
COPY requirements.txt ./
RUN uv pip install --system --no-cache -r requirements.txt

# Application code and the case(s) it runs.
COPY src/ ./src/
COPY cases/ ./cases/

ENV PYTHONPATH=/app/src
EXPOSE 8080

# AgentCore Runtime starts the container by running this CMD -- there is no
# separate shell-level startup step it executes first, so everything this
# agent needs happens inside zeos_agentcore/main.py, not here.
CMD ["python", "-m", "uvicorn", "zeos_agentcore.main:app", "--host", "0.0.0.0", "--port", "8080"]
