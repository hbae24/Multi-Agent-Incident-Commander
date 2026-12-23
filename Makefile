.PHONY: install backend frontend dev test eval build docker clean

install:            ## install backend + frontend dependencies
	cd backend && python3 -m pip install -e ".[dev,openai,anthropic]"
	cd frontend && npm install

backend:            ## run the API on :8000
	cd backend && uvicorn incident_commander.api.app:create_app --factory --reload --port 8000

frontend:           ## run the UI on :3000
	cd frontend && npm run dev

dev:                ## run both (Ctrl-C stops both)
	$(MAKE) -j2 backend frontend

test:               ## backend unit + integration + eval tests
	cd backend && python3 -m pytest -q

eval:               ## run the benchmark from the CLI (uses IC_LLM_MODEL if set)
	cd backend && python3 -m incident_commander.evals.cli --out ../evals_results

build:              ## type-check and build the frontend
	cd frontend && npx tsc --noEmit && npm run build

docker:             ## build and run everything with Docker Compose
	docker compose up --build

clean:
	rm -rf backend/data frontend/.next
