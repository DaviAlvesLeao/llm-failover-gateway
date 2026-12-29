FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY pyproject.toml README.md ./
COPY src src
COPY config config
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 gateway
USER gateway

CMD ["python", "-m", "llm_gateway"]
