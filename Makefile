.PHONY: up up-dev down ps logs seed eval migrate test lint typecheck format check run-api run-ui

up:
	docker compose up -d --build

up-dev:
	docker compose --profile dev up -d --build

down:
	docker compose down

ps:
	docker compose ps

logs:
	docker compose logs -f api streamlit

seed:
	docker compose exec api python -m scripts.ingest_nahdi_kb

eval:
	python -m scripts.evaluate_rag

migrate:
	alembic upgrade head

test:
	pytest -v

lint:
	ruff check app tests scripts streamlit_app

typecheck:
	mypy app scripts

format:
	ruff format app tests scripts streamlit_app

check: lint typecheck test

run-api:
	uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

run-ui:
	streamlit run streamlit_app/app.py --server.port 8501
