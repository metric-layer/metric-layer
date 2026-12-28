# Shortcuts for working on ml itself. `make` alone lists them.
.DEFAULT_GOAL := help
PORT ?= 4031
ML := uv run --project $(CURDIR) ml

help:  ## list these
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  make %-6s %s\n", $$1, $$2}'

demo:  ## the sample project, made fresh from this checkout, on http://127.0.0.1:4031
	rm -rf scratch/demo
	@$(MAKE) --no-print-directory dev

dev:  ## the same, keeping the sample that is there (made the first time)
	mkdir -p scratch
	test -f scratch/demo/ml.yml || (cd scratch && $(ML) demo)
	test -f scratch/demo/data/warehouse.duckdb || (cd scratch/demo && $(ML) build)
	cd scratch/demo && $(ML) dev --no-mcp --port $(PORT)
