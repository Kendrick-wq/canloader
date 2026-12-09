#!/usr/bin/env sh
set -eu

CANLOADER_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
CANLOADER_DEPS="${CANLOADER_DEPS:-/opt/plcnext/canlog/deps}"
CANLOADER_PYTHON="${CANLOADER_PYTHON:-python3}"

export PYTHONPATH="${CANLOADER_DEPS}:${CANLOADER_ROOT}/python${PYTHONPATH:+:${PYTHONPATH}}"
exec "${CANLOADER_PYTHON}" -m canloader "$@"
