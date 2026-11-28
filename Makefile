# NYC Taxi Insight Hub - common commands.
# On Windows without make, run the docker compose command shown under each target.

# STAGE=dev: the development copy (bootstrap --dev), its own project, volumes and ports;
# production otherwise. Example: make up STAGE=dev
STAGE   ?= prod
ifeq ($(STAGE),dev)
COMPOSE := docker compose -p nyc-taxi-dev --env-file .env.dev
else
COMPOSE := docker compose
endif
CORE    := $(COMPOSE) --profile core
TOOLS   := $(COMPOSE) --profile core --profile tools
ORCH    := $(COMPOSE) --profile core --profile orchestration
MONTH   ?= 2025-01

.PHONY: help up down ps logs ingest ingest-force zones test-ingestion lint-ingestion psql \
	airflow-up run-month run-month-force dbt-build test-ops smoke eval backup backup-pull \
	dev-env deploy light wake full

help: ## List the available targets
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-18s %s\n", $$1, $$2}'

up: ## Start the core services (PostgreSQL, RustFS)
	$(CORE) up -d --wait

down: ## Stop the services (volumes are kept)
	$(COMPOSE) --profile core --profile orchestration --profile tools down

ps: ## Show service status and health
	$(CORE) ps

logs: ## Follow the service logs
	$(CORE) logs -f

zones: ## Ingest the taxi zone lookup
	$(TOOLS) run --rm ingestion zones

ingest: ## Ingest one month: make ingest MONTH=2025-01
	$(TOOLS) run --rm ingestion yellow --month $(MONTH)

ingest-force: ## Re-ingest one month even if the source is unchanged
	$(TOOLS) run --rm ingestion yellow --month $(MONTH) --force

test-ingestion: ## Unit tests of the ingestion package
	$(TOOLS) run --rm --no-deps --entrypoint pytest ingestion -q -p no:cacheprovider

lint-ingestion: ## Lint and format check of the ingestion package
	$(TOOLS) run --rm --no-deps --entrypoint sh ingestion -c "ruff format --no-cache --check src tests && ruff check --no-cache src tests"

airflow-up: ## Start the core services and Airflow (UI on http://localhost:8080)
	$(ORCH) up -d --wait

run-month: ## Run the whole pipeline for one month in Airflow: make run-month MONTH=2025-02
	$(ORCH) exec airflow-scheduler airflow dags trigger monthly_yellow_pipeline \
		--conf '{"month": "$(MONTH)", "force": false}'

run-month-force: ## Same, reloading the file even if it did not change
	$(ORCH) exec airflow-scheduler airflow dags trigger monthly_yellow_pipeline \
		--conf '{"month": "$(MONTH)", "force": true}'

dbt-build: ## Build and test the dbt project outside Airflow
	$(TOOLS) run --rm dbt build

test-ops: ## Unit tests of the pipeline operations logic (signals, gate, dbt results)
	$(TOOLS) run --rm --no-deps -v "$(CURDIR)/airflow:/airflow" -e PYTHONPATH=/airflow/include \
		--entrypoint pytest ingestion -q -p no:cacheprovider /airflow/tests

smoke: ## End-to-end smoke test of the running platform (add WITH_MODEL=--with-model)
	$(TOOLS) run --rm --no-deps -T -v "$(CURDIR):/repo" -w /repo --entrypoint python ingestion \
		tests/smoke/smoke_test.py --token "$$API_TOKEN" $(WITH_MODEL)

eval: ## Evaluation pack of the assistant (writes docs/evidence/q10/eval_results.md)
	$(TOOLS) run --rm --no-deps -T -v "$(CURDIR):/repo" -w /repo --entrypoint python ingestion \
		evals/run_evals.py --api http://api:8000 --token "$$API_TOKEN" --skip-model-down

backup: ## Back up now what cannot be rebuilt, then restore it to check it (also every night)
	$(CORE) run --rm --no-deps -T backup run

backup-pull: ## Copy the latest backup off the server: backups/<stamp>/ on this machine
	mkdir -p backups && $(CORE) run --rm --no-deps -T backup pack | tar -x -C backups

# Light mode for a 16 GB server (and the video): only the services in use run; the others
# sleep and wake with one command. Their data stays in volumes. MLflow stays awake: the monthly forecast records its runs there.
ALL_PROFILES := --profile core --profile orchestration --profile bi --profile ai --profile ml \
	--profile stream --profile observability
AWAKE  := postgres rustfs backup statsd-exporter airflow-apiserver airflow-scheduler \
	airflow-dag-processor redis superset api web prometheus alertmanager node-exporter \
	cadvisor postgres-exporter redis-exporter grafana mlflow
ASLEEP := kafka kafka-ui stream-consumer kafka-exporter tempo alloy loki speech
WAKE_stream  := kafka stream-consumer kafka-exporter kafka-ui
WAKE_tracing := loki tempo alloy
WAKE_speech  := speech

light: ## Light mode: what is used runs, the rest sleeps (make wake SERVICE=stream|tracing|speech)
	$(COMPOSE) $(ALL_PROFILES) up -d --no-deps $(AWAKE)
	$(COMPOSE) $(ALL_PROFILES) stop $(ASLEEP)

wake: ## Wake a sleeping group: SERVICE=stream, tracing or speech
	$(COMPOSE) $(ALL_PROFILES) up -d --no-deps $(WAKE_$(SERVICE))

full: ## Every service of the platform running again
	$(COMPOSE) $(ALL_PROFILES) up -d --no-deps $(AWAKE) $(ASLEEP)

dev-env: ## Create .env.dev for the development copy (ports +10000, no schedule, no backup)
	python scripts/bootstrap.py env --dev

deploy: ## Deploy main to the production server, then run the evaluation pack (HOST, SERVICES)
	bash scripts/deploy.sh $(HOST) $(SERVICES)

psql: ## Open psql on the warehouse as the admin user
	$(CORE) exec postgres sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'
