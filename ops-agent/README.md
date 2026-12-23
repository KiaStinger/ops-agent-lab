# Ops Agent

## Диагностика без ключей

Из корня репозитория запусти `make demo`. Команда работает на стандартной библиотеке Python 3.11+ и выводит JSON с меткой synthetic. Другие примеры доступны через `python3 ops-agent/investigate.py --demo healthy`. Вместо healthy можно указать slow, errors, down или missing.

Для данных лаборатории запусти `make up`, в другом терминале `make load`. Дождись нескольких успешных сборов и выполни `make investigate`. Для другого адреса используй `PROMETHEUS_URL=http://localhost:9090 make investigate`. Ожидаются метрики и метки из [правил лаборатории](../prometheus/alerts.yml). CLI можно запускать отдельно от Compose.

- **within_limit** — текущее значение в пределах порога.
- **breach** — порог нарушен. Проверь длительность в Prometheus и открой файл runbook из ответа.
- **unknown** — нет пригодных данных. При ошибке запроса сам скрипт завершается с кодом 2. При отсутствии серии ошибок доля ошибок остаётся неизвестной.

Команды `make slow` и `make calm` меняют тестовый backend. Продолжай нагрузку и сравни p95 после обновления пятиминутного окна. В обычном режиме доля ошибок около 10% всё ещё выше порога 5%. Метрика up проверяет сбор данных, доступность HTTP приложения проверяй отдельно.

## Необязательный чат

Из каталога ops-agent в отдельном окружении Python 3.11 или 3.12 выполни

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp config.example.yaml config.yaml
cp .env.example .env
```

Выбери в config.yaml согласованные provider, доступную в аккаунте model и api_key_env. Для gemini укажи GEMINI_API_KEY в .env, для groq — GROQ_API_KEY, для anthropic — ANTHROPIC_API_KEY. В секции prometheus укажи url. Чат может передавать провайдеру запрос и результаты диагностики. Используй разрешённые данные.

Запусти `python main.py` или `python web.py --port 8787` и открой http://127.0.0.1:8787. Спроси «Проверь задержку backend-service через lab_diagnosis и укажи, каких данных не хватает».

По умолчанию доступен только lab_diagnosis, автоматический сбор снимка кластера отключён. Веб-чат не имеет авторизации. Не выставляй его в сеть. Флаг agent.enable_legacy_tools подключает весь набор старых инструментов, включая операции изменения инфраструктуры. Оставь его выключенным до появления контроля доступа. Каталог demo-app содержит отдельные примеры из архива, в Compose они не входят.

## Проверка

```bash
pip install pytest
python -c "import main, web, groq, agent.llm_gemini"
python -m pytest -m 'not integration'
```

Тест связи с правилами предполагает наличие полного монорепозитория. Тестировать backend отдельно со своими зависимостями.
