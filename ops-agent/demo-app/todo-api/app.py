"""
Todo API — демо-приложение для тестирования K8s стека.

Архитектура:
  Flask API → PostgreSQL (хранение) + Redis (кэш 30 сек)
  /metrics  → Prometheus scraping
"""

import json
import os
import time

import psycopg2
import redis
from flask import Flask, jsonify, request
from prometheus_client import (
    Counter, Histogram, Gauge,
    generate_latest, CONTENT_TYPE_LATEST,
)

app = Flask(__name__)

# ── Prometheus метрики ────────────────────────────────────────────────────────
REQUEST_COUNT   = Counter("http_requests_total", "Всего HTTP запросов", ["method", "endpoint", "status"])
REQUEST_LATENCY = Histogram("http_request_duration_seconds", "Латентность запросов", ["endpoint"])
DB_CONNECTIONS  = Gauge("db_active_connections", "Активные соединения с PostgreSQL")
CACHE_HITS      = Counter("redis_cache_hits_total", "Попаданий в кэш Redis")
CACHE_MISSES    = Counter("redis_cache_misses_total", "Промахов кэша Redis")
TODO_COUNT      = Gauge("todos_total", "Всего задач в базе")


# ── DB/Redis helpers ──────────────────────────────────────────────────────────
def _parse_port(raw: str, default: int) -> int:
    # K8s инжектирует POSTGRES_PORT как "tcp://ip:port" — берём только число
    if raw and raw.startswith("tcp://"):
        raw = raw.rsplit(":", 1)[-1]
    try:
        return int(raw)
    except (ValueError, TypeError):
        return default


def get_db():
    return psycopg2.connect(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=_parse_port(os.environ.get("POSTGRES_PORT", "5432"), 5432),
        dbname=os.environ.get("POSTGRES_DB", "tododb"),
        user=os.environ.get("POSTGRES_USER", "todo"),
        password=os.environ.get("POSTGRES_PASSWORD", "todo123"),
    )


def get_redis():
    return redis.Redis(
        host=os.environ.get("REDIS_HOST", "redis"),
        port=_parse_port(os.environ.get("REDIS_PORT", "6379"), 6379),
        decode_responses=True,
        socket_timeout=2,
    )


def init_db():
    for attempt in range(10):
        try:
            conn = get_db()
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS todos (
                    id SERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    done BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)
            conn.commit()
            cur.close()
            conn.close()
            print("✓ БД инициализирована")
            return
        except Exception as e:
            print(f"  Попытка {attempt+1}/10: {e}")
            time.sleep(3)
    print("✗ Не удалось подключиться к PostgreSQL")


# ── Endpoints ─────────────────────────────────────────────────────────────────
@app.route("/health")
def health():
    db_ok, redis_ok = False, False
    try:
        conn = get_db(); conn.close(); db_ok = True
    except Exception:
        pass
    try:
        r = get_redis(); r.ping(); redis_ok = True
    except Exception:
        pass
    status = "ok" if db_ok and redis_ok else "degraded"
    return jsonify({
        "status": status,
        "service": "todo-api",
        "postgres": "ok" if db_ok else "down",
        "redis": "ok" if redis_ok else "down",
    }), 200 if status == "ok" else 503


@app.route("/metrics")
def metrics():
    # Обновляем gauge количества задач перед отдачей метрик
    try:
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM todos")
        TODO_COUNT.set(cur.fetchone()[0])
        cur.close(); conn.close()
    except Exception:
        pass
    return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}


@app.route("/api/todos", methods=["GET"])
def list_todos():
    start = time.time()
    cache_key = "todos:all"

    # Проверяем кэш
    try:
        r = get_redis()
        cached = r.get(cache_key)
        if cached:
            CACHE_HITS.inc()
            REQUEST_COUNT.labels("GET", "/api/todos", 200).inc()
            REQUEST_LATENCY.labels("/api/todos").observe(time.time() - start)
            return jsonify({"todos": json.loads(cached), "source": "cache"})
        CACHE_MISSES.inc()
    except Exception:
        CACHE_MISSES.inc()

    # Читаем из БД
    try:
        DB_CONNECTIONS.inc()
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT id, title, done, created_at::text FROM todos ORDER BY id")
        rows = [{"id": r[0], "title": r[1], "done": r[2], "created_at": r[3]} for r in cur.fetchall()]
        cur.close(); conn.close()
        DB_CONNECTIONS.dec()

        # Кладём в кэш на 30 секунд
        try:
            get_redis().setex(cache_key, 30, json.dumps(rows))
        except Exception:
            pass

        REQUEST_COUNT.labels("GET", "/api/todos", 200).inc()
        REQUEST_LATENCY.labels("/api/todos").observe(time.time() - start)
        return jsonify({"todos": rows, "source": "database", "count": len(rows)})
    except Exception as e:
        DB_CONNECTIONS.dec()
        REQUEST_COUNT.labels("GET", "/api/todos", 500).inc()
        return jsonify({"error": str(e)}), 500


@app.route("/api/todos", methods=["POST"])
def create_todo():
    start = time.time()
    data = request.get_json() or {}
    title = data.get("title", "").strip()
    if not title:
        return jsonify({"error": "title обязателен"}), 400

    try:
        DB_CONNECTIONS.inc()
        conn = get_db()
        cur = conn.cursor()
        cur.execute("INSERT INTO todos (title) VALUES (%s) RETURNING id, created_at::text", (title,))
        row = cur.fetchone()
        conn.commit(); cur.close(); conn.close()
        DB_CONNECTIONS.dec()

        # Инвалидируем кэш
        try:
            get_redis().delete("todos:all")
        except Exception:
            pass

        REQUEST_COUNT.labels("POST", "/api/todos", 201).inc()
        REQUEST_LATENCY.labels("/api/todos").observe(time.time() - start)
        return jsonify({"id": row[0], "title": title, "done": False, "created_at": row[1]}), 201
    except Exception as e:
        DB_CONNECTIONS.dec()
        REQUEST_COUNT.labels("POST", "/api/todos", 500).inc()
        return jsonify({"error": str(e)}), 500


@app.route("/api/todos/<int:todo_id>", methods=["PATCH"])
def update_todo(todo_id):
    data = request.get_json() or {}
    done = data.get("done", False)
    try:
        conn = get_db()
        cur = conn.cursor()
        cur.execute("UPDATE todos SET done=%s WHERE id=%s RETURNING id", (done, todo_id))
        if not cur.fetchone():
            return jsonify({"error": "не найдено"}), 404
        conn.commit(); cur.close(); conn.close()
        try:
            get_redis().delete("todos:all")
        except Exception:
            pass
        return jsonify({"id": todo_id, "done": done})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=8080, debug=False)
