# Build from the repository root:
#   docker build -f receiver/Dockerfile -t lan-save-sync-receiver .
FROM python:3.12-slim
WORKDIR /app
COPY receiver/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY py_modules/savesync py_modules/savesync
COPY receiver/savesync_receiver receiver/savesync_receiver
ENV PYTHONPATH=/app/py_modules:/app/receiver PYTHONUNBUFFERED=1 SAVESYNC_RECEIVER_DATA=/data
VOLUME /data
ENTRYPOINT ["python", "-m", "savesync_receiver"]
