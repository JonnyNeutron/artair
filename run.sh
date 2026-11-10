#!/bin/sh
# Artair. Pass a source if auto-detect picks the wrong device, for example:
#   ./run.sh --source /dev/ttyUSB0
exec python3 "$(dirname "$0")/artair.py" "$@"
