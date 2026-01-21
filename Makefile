# can-busload: CAN / CAN FD bus load from a DBC by analysis, simulation and SocketCAN traffic
#
# `make` (or `make help`) lists every target and variable. A target marked * asks
# for its parameters when run on a terminal without VAR=value; agents and CI never
# get a prompt, so the defaults apply.
SHELL := /bin/bash
.DEFAULT_GOAL := help

## Example network for `make demo` [powertrain|adas_fd]
NET ?= powertrain
## Nominal bit rate for `make demo`, e.g. 500k
BITRATE ?= 500k
## Which tests `make test` runs [all|python|native|vcan]
SCOPE ?= all
## SocketCAN interface for SCOPE=vcan (Linux; created with sudo when missing)
VCAN ?= vcan0

PROMPT_demo := NET BITRATE
PROMPT_test := SCOPE

INTERACTIVE_TARGETS := $(patsubst PROMPT_%,%,$(filter PROMPT_%,$(.VARIABLES)))
GOAL := $(firstword $(or $(MAKECMDGOALS),$(.DEFAULT_GOAL)))
ifeq ($(MAKELEVEL)$(strip $(MAKEOVERRIDES)),0)
ifneq ($(strip $(PROMPT_$(GOAL))),)
include $(shell bash scripts/make/prompt.sh $(firstword $(MAKEFILE_LIST)) $(GOAL) \
  $(foreach v,$(PROMPT_$(GOAL)),'$(v)=$($(v))' '$(v)@choices=$(CHOICES_$(v))'))
endif
endif

.PHONY: help setup demo test check figures

##@ Help
help: ## Show targets, variables and interactive mode
	@awk -v it=" $(INTERACTIVE_TARGETS) " -v color=$$([ -t 1 ] && [ -z "$$NO_COLOR" ] && echo 1) \
		-f scripts/make/help.awk $(firstword $(MAKEFILE_LIST))

##@ Setup
setup: ## Create the virtualenv with uv and build the C++ monitor
	uv sync --frozen
	cmake -S cpp -B build -DCMAKE_BUILD_TYPE=Release
	cmake --build build -j

##@ Run
demo: ## Analyze, sweep and simulate an example network (NET, BITRATE)
	uv run busload analyze examples/$(NET).dbc -b $(BITRATE) --by-sender
	uv run busload sweep examples/$(NET).dbc
	uv run busload simulate examples/$(NET).dbc -b $(BITRATE) --offsets spread

##@ Quality
test: ## Run the tests (SCOPE picks which)
	@case "$(SCOPE)" in \
	  python) uv run pytest -q --ignore=tests/test_native.py ;; \
	  native) $(MAKE) --no-print-directory _build && BUSLOAD_REQUIRE_NATIVE=1 uv run pytest -q tests/test_native.py ;; \
	  vcan) $(MAKE) --no-print-directory _vcan _build && BUSLOAD_VCAN=$(VCAN) uv run pytest -q -m vcan ;; \
	  all) $(MAKE) --no-print-directory _build && uv run pytest -q ;; \
	  *) echo "SCOPE must be all, python, native or vcan" >&2; exit 2 ;; \
	esac

check: ## Lint, type-check, strict and sanitizer builds, all tests with coverage gate
	scripts/check.sh

##@ Docs
figures: ## Regenerate the README figures in docs/
	uv run python scripts/figures.py

_build:
	@cmake -S cpp -B build -DCMAKE_BUILD_TYPE=Release >/dev/null && cmake --build build -j >/dev/null

_vcan:
	@ip link show $(VCAN) >/dev/null 2>&1 || scripts/vcan-up.sh $(VCAN)
