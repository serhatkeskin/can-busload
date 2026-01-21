#!/usr/bin/env bash
# Quality gate. Every stage must pass:
#   1. ruff lint and format check, mypy --strict
#   2. strict C++ build (-Wall -Wextra -Wpedantic -Wconversion -Wshadow -Werror) and unit tests
#   3. AddressSanitizer/UBSan build of the monitor, differential tests against it
#   4. full Python suite with a line + branch coverage gate (90 %)
set -euo pipefail
cd "$(dirname "$0")/.."
run() {
    echo "[check] $*"
    "$@"
}

run uv run --frozen ruff check src tests scripts
run uv run --frozen ruff format --check src tests scripts
run uv run --frozen mypy

run cmake -S cpp -B build -DCMAKE_BUILD_TYPE=Release
run cmake --build build -j
run ctest --test-dir build --output-on-failure

run cmake -S cpp -B build-asan -DCMAKE_BUILD_TYPE=Debug -DBUSLOAD_SANITIZE=ON
run cmake --build build-asan -j
run ./build-asan/frame_bits_test
BUSLOAD_BUILD=build-asan BUSLOAD_REQUIRE_NATIVE=1 run uv run --frozen pytest -q tests/test_native.py

BUSLOAD_REQUIRE_NATIVE=1 run uv run --frozen pytest -q --cov=busload --cov-branch --cov-fail-under=90
echo "[check] passed"
