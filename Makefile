.DEFAULT_GOAL := help
.PHONY: help up down restart ps logs open load chaos calm test lint rebuild clean

SERVICES  := demo-service backend-service
GRAFANA   := http://localhost:3000
EDGE      := http://localhost:8000
# Requests per second is 1/LOAD_DELAY; override like: make load LOAD_DELAY=0.1
LOAD_DELAY ?= 0.4
CHAOS_RATE ?= 0.5

help:  ## Show this help
	@echo ""
	@echo "\033[1mops-agent-lab\033[0m — commands"
	@echo ""
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'
	@echo ""
	@echo "\033[1mWhere to look\033[0m"
	@echo ""
	@printf "  \033[32m%-42s\033[0m %s\n" "$(GRAFANA)/d/demo-overview"  "Graphs: traffic, errors, latency"
	@printf "  \033[32m%-42s\033[0m %s\n" "$(GRAFANA)/d/demo-slo"       "SLO: error budget, burn rate"
	@printf "  \033[32m%-42s\033[0m %s\n" "$(GRAFANA)/explore"          "Logs (pick Loki) and traces (pick Tempo)"
	@printf "  \033[32m%-42s\033[0m %s\n" "http://localhost:9090/alerts" "Alert rules: inactive / pending / firing"
	@printf "  \033[32m%-42s\033[0m %s\n" "http://localhost:9093"        "AlertManager: alerts that were delivered"
	@printf "  \033[32m%-42s\033[0m %s\n" "$(EDGE)/docs"                 "Swagger: fire a request by hand"
	@printf "  \033[32m%-42s\033[0m %s\n" "$(EDGE)/work"                 "The endpoint under test"
	@echo ""
	@echo "  Grafana login: admin / admin"
	@echo ""
	@echo "\033[1mTypical session\033[0m"
	@echo ""
	@echo "  make up        then   make load     (in a second terminal)"
	@echo "  make open      watch the graphs move"
	@echo "  make chaos     break it on purpose, watch alerts fire"
	@echo "  make calm      back to normal"
	@echo "  make down      stop everything"
	@echo ""

urls:  ## Print just the URLs (also checks which are responding)
	@for u in "$(GRAFANA)" "http://localhost:9090" "http://localhost:9093" \
	          "http://localhost:3100/ready" "http://localhost:3200/ready" \
	          "$(EDGE)/health" "http://localhost:8001/health"; do \
		if curl -sf -o /dev/null --max-time 2 "$$u"; then s="\033[32mUP  \033[0m"; else s="\033[31mDOWN\033[0m"; fi; \
		printf "  $$s %s\n" "$$u"; \
	done

up:  ## Build and start the whole stack
	docker compose up --build -d

down:  ## Stop the stack (all logs and traces are lost — no named volumes)
	docker compose down

restart:  ## Restart every service
	docker compose restart

ps:  ## Show container health
	docker compose ps

logs:  ## Follow logs from both application services
	docker compose logs -f demo-service backend-service

tail:  ## Follow the access log FILES in ./logs/
	@echo "./logs/demo-service/access.log  +  ./logs/backend-service/access.log"
	tail -f logs/*/access.log

lsl:  ## Show the access log files and their sizes
	@ls -lh logs/*/access.log* 2>/dev/null || echo "no logs yet — run 'make up' and send traffic"

open:  ## Open the overview dashboard in a browser
	open "$(GRAFANA)/d/demo-overview" 2>/dev/null || xdg-open "$(GRAFANA)/d/demo-overview"

load:  ## Generate continuous traffic until Ctrl-C
	@echo "Traffic to $(EDGE)/work every $(LOAD_DELAY)s — Ctrl-C to stop"
	@while true; do curl -s -o /dev/null $(EDGE)/work; sleep $(LOAD_DELAY); done

chaos:  ## Stage an incident — raise backend error rate (CHAOS_RATE, default 0.5)
	ERROR_RATE=$(CHAOS_RATE) docker compose up -d backend-service
	@echo "backend-service error rate is now $(CHAOS_RATE) — HighErrorRate should fire within ~1 min"

calm:  ## Restore the normal 10% error rate
	ERROR_RATE=0.1 docker compose up -d backend-service
	@echo "backend-service error rate restored to 0.1"

# Runs in python:3.11-slim because the pinned OTel protobuf build does not
# import on newer Pythons. This matches the CI environment exactly.
test:  ## Run both test suites in a Python 3.11 container
	@for s in $(SERVICES); do \
		echo "=== $$s ==="; \
		docker run --rm -v "$(PWD)/$$s":/app -w /app python:3.11-slim \
			sh -c "pip install -q -r requirements.txt -r requirements-dev.txt && pytest tests/ -q" \
			2>&1 | grep -E "passed|failed|error" | tail -3; \
	done

lint:  ## Run ruff against both services
	@for s in $(SERVICES); do \
		echo "=== $$s ==="; \
		docker run --rm -v "$(PWD)/$$s":/app -w /app python:3.11-slim \
			sh -c "pip install -q ruff==0.6.9 && ruff check ."; \
	done

rebuild:  ## Rebuild one service after a config edit, e.g. make rebuild SVC=prometheus
	@test -n "$(SVC)" || (echo "usage: make rebuild SVC=<service>"; exit 1)
	docker compose up -d --build $(SVC)

clean:  ## Remove local Python caches
	find . -type d \( -name __pycache__ -o -name .pytest_cache -o -name .ruff_cache \) \
		-prune -exec rm -rf {} +
