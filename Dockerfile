# Omni Agent - container image (linux/amd64 + linux/arm64)
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 OMNI_HOME=/data AGENT_WORKSPACE=/workspace \
    AGENT_GATEWAY_HOST=0.0.0.0
RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates chromium fonts-noto-core \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 omni && mkdir -p /data /workspace && chown omni:omni /data /workspace
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY agent ./agent
COPY config ./config
COPY workflows ./workflows
COPY omni_entry.py .env.example README.md ./
USER omni
VOLUME ["/data", "/workspace"]
EXPOSE 8780 20128
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
  CMD curl -fs -o /dev/null http://127.0.0.1:20128/v1/models || curl -fs -o /dev/null -w '%{http_code}' http://127.0.0.1:20128/v1/models | grep -q 401
# The UI token is printed in `docker logs`; set AGENT_UI_TOKEN to choose your own.
ENTRYPOINT ["python", "-m", "agent"]
CMD ["ui", "--host", "0.0.0.0", "--port", "8780", "--no-browser"]
