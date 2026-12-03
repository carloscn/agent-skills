#!/usr/bin/env bash
# Compatibility wrapper: the implementation is broker.py (standard-library Python, also runs on
# Windows). Same arguments, output and exit codes; see `broker.py --help`.
exec python3 "$(dirname "$0")/broker.py" "$@"
