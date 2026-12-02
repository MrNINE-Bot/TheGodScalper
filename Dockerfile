FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY memebot ./memebot
# config.toml and state.json live in the mounted /data volume
WORKDIR /data
CMD ["python", "-m", "memebot", "-c", "/data/config.toml"]
