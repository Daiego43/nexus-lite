FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY backend/src/ backend/src/
COPY backend/config/factory.json backend/config/factory.json
COPY frontend/ frontend/

USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "backend.src.visualization:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "3"]
