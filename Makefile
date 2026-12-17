.PHONY: install dev test test-cov lint format deploy

install:
	pip install -r requirements-dev.txt

dev:
	uvicorn app.main:app --reload --port 8000

test:
	pytest -q

test-cov:
	pytest --cov=app --cov-report=html

lint:
	ruff check . && ruff format --check .

format:
	ruff format .

deploy:
	func azure functionapp publish $(AZURE_FUNCTION_APP_NAME)
