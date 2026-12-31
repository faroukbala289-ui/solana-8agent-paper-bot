FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY pyproject.toml config.yaml ./
COPY src ./src
COPY docs ./docs

RUN pip install --no-cache-dir .

RUN mkdir -p /app/data /app/docs/data

EXPOSE 8080

CMD ["solana-bot", "run"]
