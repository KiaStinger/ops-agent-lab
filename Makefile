.DEFAULT_GOAL := help
.PHONY: help up down wipe restart ps logs open load chaos slow calm test lint rebuild clean

SERVICES  := backend-service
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
	@printf "  \033[32m%-42s\033[0m %s\n" "$(GRAFANA)/explore"          "Logs — pick Loki as the datasource"
	@printf "  \033[32m%-42s\033[0m %s\n" "http://localhost:9090/alerts" "Alert rules: inactive / pending / firing"
	@printf "  \033[32m%-42s\033[0m %s\n" "http://localhost:9093"        "AlertManager: alerts that were delivered"
	@printf "  \033[32m%-42s\033[0m %s\n" "$(EDGE)/docs"                 "Swagger: fire a request by hand"
	@printf "  \033[32m%-42s\033[0m %s\n" "$(EDGE)/process"                 "The endpoint under test"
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
	          "http://localhost:3100/ready" \
	          "$(EDGE)/health"; do \
		if curl -sf -o /dev/null --max-time 2 "$$u"; then s="\033[32mUP  \033[0m"; else s="\033[31mDOWN\033[0m"; fi; \
		printf "  $$s %s\n" "$$u"; \
	done

up:  ## Build and start the whole stack
	docker compose up --build -d
	@python3 ops-agent/deployments.py $@ || echo "Warning: backend history unavailable" >&2

down:  ## Stop the stack (anonymous volumes survive — use wipe to clear them)
	docker compose down

wipe:  ## Stop AND delete stored metrics/logs — needed after changing metric labels
	docker compose down -v

restart:  ## Restart every service
	docker compose restart
	@python3 ops-agent/deployments.py $@ || echo "Warning: backend history unavailable" >&2

ps:  ## Show container health
	docker compose ps

logs:  ## Follow the service's container logs
	docker compose logs -f backend-service

tail:  ## Follow the access log FILE in ./logs/
	@echo "./logs/backend-service/access.log"
	tail -f logs/*/access.log

lsl:  ## Show the access log files and their sizes
	@ls -lh logs/*/access.log* 2>/dev/null || echo "no logs yet — run 'make up' and send traffic"

open:  ## Open the overview dashboard in a browser
	open "$(GRAFANA)/d/demo-overview" 2>/dev/null || xdg-open "$(GRAFANA)/d/demo-overview"

load:  ## Generate continuous traffic until Ctrl-C
	@echo "Traffic to $(EDGE)/process every $(LOAD_DELAY)s — Ctrl-C to stop"
	@while true; do curl -s -o /dev/null $(EDGE)/process; sleep $(LOAD_DELAY); done

chaos:  ## Stage an incident — raise backend error rate (CHAOS_RATE, default 0.5)
	ERROR_RATE=$(CHAOS_RATE) docker compose up -d backend-service
	@python3 ops-agent/deployments.py $@ || echo "Warning: backend history unavailable" >&2
	@echo "backend-service error rate is now $(CHAOS_RATE) — HighErrorRate should fire within ~1 min"

slow:  ## Stage a LATENCY incident — the tail gets fatter and slower
	TAIL_RATE=0.4 TAIL_MAX_MS=1200 docker compose up -d backend-service
	@python3 ops-agent/deployments.py $@ || echo "Warning: backend history unavailable" >&2
	@echo "tail is now 40% of requests, up to 1200ms — HighLatency should fire within ~5 min"

calm:  ## Restore normal error rate AND latency
	docker compose up -d --force-recreate backend-service
	@python3 ops-agent/deployments.py $@ || echo "Warning: backend history unavailable" >&2
	@echo "backend-service restored to defaults (10% errors, normal latency)"

# Runs in python:3.11-slim because the pinned OTel protobuf build does not
# import on newer Pythons. This matches the CI environment exactly.
test:  ## Run the test suite in a Python 3.11 container
	@for s in $(SERVICES); do \
		echo "=== $$s ==="; \
		docker run --rm -v "$(PWD)/$$s":/app -w /app python:3.11-slim \
			sh -c "pip install -q -r requirements.txt -r requirements-dev.txt && pytest tests/ -q" \
			2>&1 | grep -E "passed|failed|error" | tail -3; \
	done

lint:  ## Run ruff against the service
	@for s in $(SERVICES); do \
		echo "=== $$s ==="; \
		docker run --rm -v "$(PWD)/$$s":/app -w /app python:3.11-slim \
			sh -c "pip install -q ruff==0.6.9 && ruff check ."; \
	done

rebuild:  ## Rebuild one service after a config edit, e.g. make rebuild SVC=prometheus
	@test -n "$(SVC)" || (echo "usage: make rebuild SVC=<service>"; exit 1)
	docker compose up -d --build $(SVC)
	@if [ "$(SVC)" = backend-service ]; then python3 ops-agent/deployments.py $@ || echo "Warning: backend history unavailable" >&2; fi

clean:  ## Remove local Python caches
	find . -type d \( -name __pycache__ -o -name .pytest_cache -o -name .ruff_cache \) \
		-prune -exec rm -rf {} +

.PHONY: investigate
investigate:  ## Read backend-service thresholds from Prometheus (Python 3, no LLM)
	@python3 ops-agent/investigate.py

.PHONY: demo
demo:  ## Offline example, no Docker, SDK or credentials
	@python3 ops-agent/investigate.py --demo slow

.PHONY: watch-incident
watch-incident:  ## Record HighLatency until recovery or timeout (JSONL, read only)
	@python3 ops-agent/watch.py

.PHONY: episodes
episodes:  ## List recently delivered lab episodes and runbooks
	@docker compose exec -T receiver python -B receiver.py list

.PHONY: correlate
correlate:  ## Summarize backend access logs for the newest episode
.PHONY: diagnose
diagnose:  ## Combine episode logs, backend starts and historical Prometheus checks
correlate diagnose:
	@project=$$(docker compose config --format json | python3 -c 'import sys,json; print(json.load(sys.stdin)["name"])') && \
	docker compose exec -T receiver python -B receiver.py list | python3 ops-agent/correlate.py --project "$$project" $(if $(filter diagnose,$@),--diagnose)

.PHONY: record-deployment
record-deployment:  ## Record the current backend start in the local ledger
	@python3 ops-agent/deployments.py

.PHONY: evaluate
evaluate:  ## Score built-in synthetic triage cases offline
	@python3 ops-agent/evaluate.py

.PHONY: vm-status
vm-status:  ## Read the single-guest Prometheus and HTTP probe signals
	@python3 ops-agent/vm.py

.PHONY: unit-status
unit-status:  ## Read local ops-lab.service state and recent journal counts
	@python3 ops-agent/unit_status.py

.PHONY: vm-diagnose
vm-diagnose:  ## Combine the lab VM's HTTP, systemd and journal signals via Prometheus
	@python3 ops-agent/vm_diagnose.py

.PHONY: preview
preview:  ## Simulate review of the lab slow profile without changing the backend
	@python3 ops-agent/preview.py

.PHONY: dashboard-sync
dashboard-sync:  ## Export sanitized receiver history for the local dashboard
	@project=$$(docker compose config --format json | python3 -c 'import sys,json; print(json.load(sys.stdin)["name"])') && \
	docker compose exec -T receiver python -B receiver.py list | python3 ops-agent/dashboard.py "$$project"
