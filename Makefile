.PHONY: up down logs seed test lint format run-api run-ui

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f api streamlit

seed:
	docker compose exec api python -m scripts.ingest_nahdi_kb

test:
	pytest -v

lint:
	ruff check app tests scripts streamlit_app

format:
	ruff format app tests scripts streamlit_app

run-api:
	uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

run-ui:
	streamlit run streamlit_app/app.py --server.port 8501
