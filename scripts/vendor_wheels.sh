#!/bin/sh
# Run on a machine WITH internet: saves Linux x86_64 wheels for Python 3.12 into vendor/wheels, so the test tools can be
# installed on the offline desktop with:
#   pip install --no-index --find-links vendor/wheels pytest hypothesis
set -eu
cd "$(dirname "$0")/.."
mkdir -p vendor/wheels
python3 -m pip download \
  --platform manylinux2014_x86_64 --python-version 3.12 --only-binary=:all: \
  -d vendor/wheels pytest hypothesis
echo "wheels saved to vendor/wheels"
