#!/usr/bin/env bash
# Source launcher. pip install . also provides an `xq` console command.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "${XQ_ENGINE:-$HERE/xq.py}" "$@"
