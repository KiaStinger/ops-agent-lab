# =====================================================
# Dockerfile — AI DevOps Agent
# =====================================================
# Контейнер с агентом. Содержит Python + все зависимости
# + SSH-клиент (для Ansible).
#
# Сборка:  docker build -t devops-agent .
# Запуск:  docker run -it --env-file .env devops-agent
# =====================================================

FROM python:3.11-slim

# Системные зависимости.
# openssh-client — для Ansible (подключение по SSH).
# sshpass — для SSH-аутентификации по паролю.
# git — для Jenkins pipeline (клонирование репозиториев).
RUN apt-get update && apt-get install -y --no-install-recommends \
    openssh-client \
    sshpass \
    git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app

# Интерактивный агент — запускается с TTY.
CMD ["python", "main.py"]
