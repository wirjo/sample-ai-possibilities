# AgentCore Runtime runs ARM64 containers; deploy.py builds with --platform linux/arm64.
FROM public.ecr.aws/docker/library/python:3.12-slim

WORKDIR /app

# git fetches the pinned ZEOS dependency.
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
COPY case/ ./case/

ENV PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1 \
    AGENT_OBSERVABILITY_ENABLED=true \
    OTEL_PYTHON_DISTRO=aws_distro \
    OTEL_PYTHON_CONFIGURATOR=aws_configurator

RUN useradd --create-home --uid 1000 mission
USER mission

EXPOSE 8080

# The AWS Distro for OpenTelemetry exports the kernel's journal spans to CloudWatch.
CMD ["opentelemetry-instrument", "python", "-m", "zeos_warehouse.runtime_app"]
