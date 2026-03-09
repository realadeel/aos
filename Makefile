.PHONY: test test-unit test-service coverage lint clean

test:
	python -m pytest tests/ -v

test-unit:
	python -m pytest tests/unit/ -v

test-service:
	python -m pytest tests/service/ -v

coverage:
	python -m pytest tests/ --cov --cov-report=term-missing

lint:
	python -m flake8 tests/ --max-line-length=100

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	rm -rf .pytest_cache .coverage htmlcov
