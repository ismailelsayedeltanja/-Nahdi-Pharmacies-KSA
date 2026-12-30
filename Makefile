.PHONY: up up-dev up-monitoring down ps logs logs-worker seed eval migrate migrate-docker backup test lint typecheck format compose-check check run-api run-worker run-ui

up:
	docker compose up -d --build

up-dev:
	docker compose --profile dev up -d --build

up-monitoring:
	docker compose --profile monitoring up -d --build

down:
	docker compose --profile dev --profile monitoring down

ps:
	docker compose --profile dev --profile monitoring ps

logs:
	docker compose logs -f api worker streamlit caddy

logs-worker:
	docker compose logs -f worker

seed:
	docker compose exec -T api python -m scripts.ingest_nahdi_kb

eval:
	python -m scripts.evaluate_rag

migrate:
	alembic upgrade head

migrate-docker:
	docker compose exec -T api alembic upgrade head

backup:
	pwsh -File scripts/backup.ps1

test:
	pytest -v

lint:
	ruff check app tests scripts streamlit_app

typecheck:
	mypy app scripts

format:
	ruff format app tests scripts streamlit_app

compose-check:
	docker compose --profile dev --profile monitoring config --quiet

check: lint typecheck compose-check test

run-api:
	uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

run-worker:
	arq app.workers.arq_worker.WorkerSettings

run-ui:
	streamlit run streamlit_app/app.py --server.port 8501
