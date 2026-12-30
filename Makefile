MODE ?= uds
CLUSTER := sltrace
IMAGES := dev.local/order-api:dev dev.local/order-writer:dev dev.local/sltrace-sidecar:dev
VENV := client/.venv

include deploy/versions.env

.DEFAULT_GOAL := help

.PHONY: help
help: ## Show this help
	@grep -hE '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

.PHONY: check-tools
check-tools: ## Check the tools, their versions and the Linux kernel limits kind needs
	@scripts/check-tools.sh

.PHONY: up
up: check-tools ## Create the cluster with Knative Serving and Jaeger
	deploy/cluster/up.sh core

.PHONY: up-kafka
up-kafka: check-tools ## Create the cluster with Knative, Jaeger, Kafka and PostgreSQL, without monitoring
	deploy/cluster/up.sh kafka

.PHONY: up-full
up-full: check-tools ## Create the cluster with every component
	deploy/cluster/up.sh full

.PHONY: down
down: ## Delete the cluster
	kind delete cluster --name $(CLUSTER)

.PHONY: build
build: ## Build the images and load them into the cluster
	docker build -t dev.local/order-api:dev -f functions/Dockerfile --build-arg FUNCTION=order-api .
	docker build -t dev.local/order-writer:dev -f functions/Dockerfile --build-arg FUNCTION=order-writer .
	docker build -t dev.local/sltrace-sidecar:dev sidecar
	kind load docker-image --name $(CLUSTER) $(IMAGES)

.PHONY: deploy
deploy: ## Deploy the functions, e.g. make deploy MODE=none (none|otel-sync|otel-batch|uds)
	@scripts/check-context.sh
	kubectl apply -k deploy/functions/overlays/$(MODE)
	kubectl wait ksvc --all -n functions --for=condition=Ready --timeout=180s

.PHONY: deploy-eventing
deploy-eventing: ## Connect Kafka to order-writer (needs up-kafka or up-full)
	@scripts/check-context.sh
	kubectl apply -f deploy/functions/eventing/kafka-source.yaml

.PHONY: smoke
smoke: ## Send an order through the pipeline and check its trace and database row (needs up-kafka and deploy-eventing)
	@scripts/check-context.sh
	python3 scripts/smoke.py

.PHONY: shutdown-test
shutdown-test: ## Test the container shutdown order for risk R1 (SCENARIO=in-flight|scale-to-zero)
	@scripts/check-context.sh
	SCENARIO=$(or $(SCENARIO),in-flight) deploy/tests/shutdown/run.sh

.PHONY: startup-test
startup-test: ## Test whether cold-start requests arrive before the sidecar listens (WAIT_FOR_SOCKET=5 to compare)
	@scripts/check-context.sh
	WAIT_FOR_SOCKET=$(or $(WAIT_FOR_SOCKET),0) RUNS=$(or $(RUNS),3) deploy/tests/shutdown/startup.sh

$(VENV)/.installed: client/pyproject.toml experiments/requirements.txt
	python$(PYTHON_VERSION) -m venv $(VENV)
	$(VENV)/bin/pip install --quiet -e 'client[dev]' -r experiments/requirements.txt
	touch $@

.PHONY: experiments
experiments: $(VENV)/.installed ## Run E1, E2 and E3 unattended with the final settings (about 12.5 hours)
	experiments/run_all.sh

.PHONY: analyze
analyze: $(VENV)/.installed ## Write the results and figures, e.g. make analyze RESULTS=experiments/results/e1-... (default: the newest)
	$(VENV)/bin/python experiments/analysis/analyze.py $(RESULTS)

.PHONY: test
test: test-client test-sidecar test-experiments ## Run all unit tests

.PHONY: test-client
test-client: $(VENV)/.installed
	cd client && .venv/bin/pytest

.PHONY: test-sidecar
test-sidecar:
	cd sidecar && go test -race ./...

.PHONY: test-experiments
test-experiments: $(VENV)/.installed
	$(VENV)/bin/pytest experiments/tests

.PHONY: lint
lint: $(VENV)/.installed ## Run the formatters and linters in check mode
	$(VENV)/bin/ruff check client functions scripts deploy/tests experiments
	$(VENV)/bin/ruff format --check client functions scripts deploy/tests experiments
	cd sidecar && test -z "$$(gofmt -l .)" && go vet ./...
	scripts/check-versions.sh
	scripts/validate-manifests.sh
