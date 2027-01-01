#!/bin/bash
# Short alias for scripts/loki-recover.sh - same flags, same behaviour.
# See scripts/loki-recover.sh --help or docs/recovery.md.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$HERE/../scripts/loki-recover.sh" "$@"
