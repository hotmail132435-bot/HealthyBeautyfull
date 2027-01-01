#!/bin/sh
set -eu

cmd="${1:-cron}"

if [ "$cmd" = "cron" ]; then
  cron_expr="${ORCH_SCHEDULE_CRON:-0 20 * * 1}"
  if ! printf '%s' "$cron_expr" | awk '
    NR > 1 { exit 1 }
    NF != 5 { exit 1 }
    {
      for (i = 1; i <= NF; i++) {
        if ($i !~ /^[0-9*\/,-]+$/) exit 1
      }
    }
    END {
      if (NR != 1) exit 1
    }
  '; then
    echo "Configuration error: ORCH_SCHEDULE_CRON must have 5 fields using only [0-9*/,-]" >&2
    exit 2
  fi

  cron_file="/tmp/orchestrator.cron"
  printf '%s %s\n' "$cron_expr" "python -m src.interfaces.orchestrator run-once" > "$cron_file"
  if ! supercronic -test "$cron_file" >/dev/null 2>&1; then
    rm -f "$cron_file"
    echo "Configuration error: ORCH_SCHEDULE_CRON failed supercronic validation" >&2
    exit 2
  fi

  exec supercronic "$cron_file"
fi

if [ "$cmd" = "run-once" ]; then
  exec python -m src.interfaces.orchestrator "$@"
fi

echo "Configuration error: unsupported entrypoint command '$cmd' (expected cron or run-once)" >&2
exit 2
