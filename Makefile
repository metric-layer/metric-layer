# Shortcuts for working on ml itself. `make` alone lists them.
.DEFAULT_GOAL := help
PORT ?= 4031
ML := uv run --project $(CURDIR) ml

# Colors, as dbt has them, in a terminal only: a pipe stays plain, and so does everything with NO_COLOR=1.
ESC := $(shell printf '\033')
define PAINT_RULES
s/^[A-Z].*:$$/$(ESC)[1m&$(ESC)[0m/
s/make [a-z-]+/$(ESC)[36m&$(ESC)[0m/g
s/[A-Z_]+=[^] ]+/$(ESC)[33m&$(ESC)[0m/g
s,https?://[A-Za-z0-9.:]*[A-Za-z0-9],$(ESC)[4m&$(ESC)[0m,g
endef
export PAINT_RULES
PAINT = if [ -t 1 ] && [ -z "$$NO_COLOR" ] && [ "$$TERM" != dumb ]; then LC_ALL=C sed -E "$$PAINT_RULES"; else cat; fi

help:
	@$(MAKE_COMMAND) --no-print-directory help-text | $(PAINT)

help-text:
	@echo "Run ml from this checkout, on the sample project:"
	@echo
	@awk -F ':.*## ' '/^[a-z-]+:.*## / {printf "  make %-6s %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@echo
	@echo "Opens at http://127.0.0.1:$(PORT). Ctrl+C stops it. For another port: make dev PORT=4032"
	@echo
	@echo "Save a change to ml's code or a dashboard, and the page updates by itself."
	@echo "A change to the sample's template (src/metric_layer/template) needs make demo."

dev:  ## start it, keeping the sample you have
	mkdir -p scratch
	test -f scratch/demo/ml.yml || (cd scratch && $(ML) demo)
	test -f scratch/demo/data/warehouse.duckdb || (cd scratch/demo && $(ML) build)
	cd scratch/demo && uv run --project $(CURDIR) python $(CURDIR)/scripts/live.py --no-mcp --port $(PORT)

demo:  ## start it with a new sample (deletes scratch/demo)
	rm -rf scratch/demo
	@$(MAKE) --no-print-directory dev
