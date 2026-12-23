FROM python:3.11-slim
WORKDIR /app
COPY --chmod=0444 receiver.py .
USER 65534:65534
CMD ["python", "-B", "receiver.py"]
