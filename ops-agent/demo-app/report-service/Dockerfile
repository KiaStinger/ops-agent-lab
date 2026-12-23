FROM python:3.11-slim

LABEL service="report-service"

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

ENV PYTHONUNBUFFERED=1
ENV METRICS_COLLECTOR_URL=http://metrics-collector:8001
ENV ALERT_SERVICE_URL=http://alert-service:8002

EXPOSE 8003
CMD ["python", "app.py"]
