# Build from the repository root:
#   docker build -f storage/Dockerfile -t lansavesync-storage .
FROM python:3.12-slim
WORKDIR /app
COPY storage/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY py_modules/savesync py_modules/savesync
COPY storage/savesync_storage storage/savesync_storage
ENV PYTHONPATH=/app/py_modules:/app/storage PYTHONUNBUFFERED=1 SAVESYNC_STORAGE_DATA=/data
VOLUME /data
ENTRYPOINT ["python", "-m", "savesync_storage"]
