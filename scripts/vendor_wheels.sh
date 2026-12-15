#!/bin/sh
# Run on a machine WITH internet: saves Linux x86_64 wheels for Python 3.12 into vendor/wheels, so the test tools can be
# installed on the offline desktop with:
#   .venv/bin/python -m pip install --no-index --only-binary=:all: --find-links vendor/wheels pytest hypothesis
set -eu
# Uses the repo's .venv; set PYTHON to use another interpreter on the machine with internet.
cd "$(dirname "$0")/.."
mkdir -p vendor/wheels
"${PYTHON:-.venv/bin/python}" -m pip download \
  --platform manylinux2014_x86_64 --python-version 3.12 --only-binary=:all: \
  -d vendor/wheels pytest hypothesis
echo "wheels saved to vendor/wheels"
