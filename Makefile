.PHONY: install demo simulate replay run test lint api dashboard dagster up down clean

DATA ?= data

install:
	pip install -e ".[all]"

simulate:
	bus-audit --data-dir $(DATA) simulate

replay:
	bus-audit --data-dir $(DATA) replay

run:
	bus-audit --data-dir $(DATA) run

demo: clean simulate replay run

test:
	pytest

lint:
	ruff check src tests

api:
	bus-audit --data-dir $(DATA) serve --port 8000

dashboard:
	BUS_AUDIT_DATA_DIR=$(DATA) streamlit run src/bus_audit/dashboard/app.py

dagster:
	mkdir -p .dagster && BUS_AUDIT_DATA_DIR=$(DATA) DAGSTER_HOME=$(PWD)/.dagster dagster dev -m bus_audit.orchestration.definitions

up:
	docker compose up --build

down:
	docker compose --profile stream down

clean:
	rm -rf $(DATA)
