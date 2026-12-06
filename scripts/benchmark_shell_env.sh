# BASH_ENV, injected only in the native benchmark's local tool environment.
# Native approval sees the original unmodified command. The runner prepares a
# fresh slot at PreToolUse. Shells inside a measured command inherit no meter.
if [[ -n ${CSE506_BENCHMARK_USAGE-} && -f $CSE506_BENCHMARK_USAGE/active.json ]]; then
    if shopt -q login_shell; then
        benchmark_shell_kind=login
    else
        benchmark_shell_kind=ordinary
    fi
    exec /usr/bin/python3 -I "${BASH_SOURCE[0]%/*}/benchmark_metrics.py" \
        "$CSE506_BENCHMARK_USAGE" "$benchmark_shell_kind" "$BASH_EXECUTION_STRING" "$0" "$@"
fi
