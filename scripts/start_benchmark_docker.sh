#!/usr/bin/env bash
# Start the previously installed Follow-up 07 grader and print its client settings.
set -euo pipefail

if (( EUID == 0 )); then
    echo 'Start the grader as the login user.' >&2
    exit 1
fi

engine="${XDG_DATA_HOME:-$HOME/.local/share}/cse506-followup07/docker"
bin="$engine/distribution/usr/bin"
sbin="$engine/distribution/usr/sbin"
wrapper="$engine/distribution/usr/share/docker.io/contrib/dockerd-rootless.sh"
runtime="${XDG_RUNTIME_DIR:?A systemd user session is required}/cse506-followup07"
endpoint="unix://$runtime/docker.sock"
unit=cse506-followup07-docker.service

if [[ ! -x "$wrapper" || ! -x "$bin/docker" || ! -x "$bin/containerd" || ! -x "$sbin/runc" ]]; then
    echo "Missing privately extracted Ubuntu engine packages in $engine/distribution." >&2
    exit 1
fi

if ! systemctl --user is-active --quiet "$unit"; then
    install -d -m 0700 "$engine" "$runtime" "$engine/data"
    systemd-run --user --collect --unit="$unit" --service-type=notify \
        --property=Delegate=yes --property=KillMode=mixed --property=NotifyAccess=all \
        --setenv="PATH=$bin:$sbin:/usr/sbin:/usr/bin:/sbin:/bin" \
        --setenv="DOCKERD_ROOTLESS_ROOTLESSKIT_STATE_DIR=$runtime/rootlesskit" \
        "$wrapper" --host="$endpoint" --pidfile="$runtime/dockerd.pid" \
        --data-root="$engine/data" --exec-root="$runtime/exec" \
        --init-path="$bin/docker-init" --userland-proxy-path="$bin/docker-proxy"
fi

security_options=$("$bin/docker" --host="$endpoint" info --format '{{json .SecurityOptions}}')
if [[ "$security_options" != *'"name=rootless"'* ]]; then
    echo 'The private grading endpoint did not report rootless operation.' >&2
    exit 1
fi
printf 'export DOCKER_HOST=%q\nexport PATH=%q:"$PATH"\n' "$endpoint" "$bin"
