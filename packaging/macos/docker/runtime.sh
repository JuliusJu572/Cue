#!/bin/zsh -f
# A single, foreground lifetime owned by Cue.app. EOF on fd 3 means the
# window closed (or the parent went away), including during startup.
set -euo pipefail
unsetopt MULTIOS
zmodload zsh/zselect
umask 077
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
unset DOCKER_CONTEXT DOCKER_TLS_VERIFY DOCKER_CERT_PATH COLIMA_HOME LIMA_HOME
profile=cue
name=cue-quark
volume=cue-quark-data
project=io.cue.local.mac
owner=on-demand-v1
engine="$HOME/.colima/$profile"
export DOCKER_HOST="unix://$engine/docker.sock"
export NO_PROXY="127.0.0.1,localhost,::1"
resources="$(cd "$(dirname "$0")" && pwd)"
logdir="$HOME/Library/Logs/Cue"
mkdir -p "$logdir"
log="$logdir/runtime.log"
if [[ -f "$log" ]] && (( $(stat -f %z "$log") > 524288 )); then mv -f "$log" "$log.1"; fi
exec 2>>"$log" 3<&0 </dev/null
cd /
owned=0
container_id=
log_event() { printf '%s %s\n' "$(date '+%F %T')" "$1" >&2; }
event() { log_event "$1"; printf '%s\n' "$1" || :; }
fail() { event "$1"; exit 1; }
# The Mac app is the sole writer. An EOF also cancels a pending launch.
cancelled() {
    if zselect -r 3 -t 0; then exit 0; fi
}
has_listener() { lsof -nP -iTCP:8766 -sTCP:LISTEN >/dev/null 2>&1; }
check_owner() {
    [[ -d "$engine" && -f "$engine/.cue-owner" && "$(cat "$engine/.cue-owner")" == "$owner" ]]
}
docker_ready() {
    [[ -S "$engine/docker.sock" ]] && docker info --format '{{.ID}}' >/dev/null 2>&1
}
owned_container() {
    [[ "$(docker inspect --type container --format '{{index .Config.Labels "io.cue.local.mac"}}' "$name" 2>/dev/null || :)" == "$owner" ]]
}
stop_session() {
    trap - EXIT HUP INT TERM
    trap '' PIPE
    set +e
    if [[ "$owned" != 1 ]] || ! check_owner; then return; fi
    event STOPPING
    if docker_ready; then
        if [[ -n "$container_id" ]] && owned_container; then
            docker stop -t 12 "$container_id" >&2
        fi
        # An unrelated project may have deliberately joined the isolated VM.
        # It never gets stopped by this launcher.
        running=$(docker ps -q)
        if [[ -n "$running" ]]; then
            if owned_container; then event STOP_FAILED; exit 2; fi
            event SHARED
            return
        fi
    fi
    event RELEASING
    if ! colima stop --profile "$profile" >&2; then
        if colima status --profile "$profile" >/dev/null 2>&1; then
            event STOP_FAILED
            exit 2
        fi
    fi
    if docker_ready; then event STOP_FAILED; exit 2; fi
    event STOPPED
}
trap stop_session EXIT
trap 'exit 0' HUP TERM INT
trap '' PIPE
command -v docker >/dev/null && command -v colima >/dev/null || fail NO_DOCKER
check_owner || fail NO_PROFILE
[[ -s "$resources/image.id" ]] || fail NO_IMAGE
image="$(cat "$resources/image.id")"
[[ "$image" =~ ^sha256:[a-f0-9]{64}$ ]] || fail NO_IMAGE
if has_listener; then
    if ! docker_ready || ! owned_container; then fail BUSY; fi
fi
cancelled
event ENGINE
owned=1
if ! docker_ready; then
    colima start --profile "$profile" --activate=false --ssh-config=false --mount none \
        --binfmt=false --save-config=false >&2 || fail ENGINE_FAILED
fi
cancelled
event CONTAINER
docker_ready || fail ENGINE_FAILED
if owned_container; then
    # A previous hard VM interruption may have left a container record.
    docker stop -t 12 "$name" >&2 || fail CONTAINER_FAILED
    if owned_container; then docker rm "$name" >&2 || fail CONTAINER_FAILED; fi
fi
[[ "$(docker volume inspect --format '{{index .Labels "io.cue.local.mac"}}' "$volume" 2>/dev/null || :)" == "$owner" ]] || fail NO_DATA
docker image inspect "$image" >/dev/null 2>&1 || fail NO_IMAGE
if has_listener; then fail BUSY; fi

# Mirror the user's current local HTTP tunnel for public Telegram pages only.
# No credentials, addresses from other networks or environment proxies are forwarded.
port="$(scutil --proxy | awk '
    $1=="HTTPSEnable" {enabled=$3}
    $1=="HTTPSProxy" {host=$3}
    $1=="HTTPSPort" {port=$3}
    END {if (enabled==1 && (host=="127.0.0.1" || host=="localhost") && port~/^[0-9]+$/ && port>0 && port<65536) print port}
')"
proxy=""
if [[ -n "$port" ]]; then proxy="http://192.168.5.2:$port"; fi
cancelled
container_id="$(docker run --detach --rm --pull=never --init --name "$name" --label "$project=$owner" \
    --network host --dns 192.168.5.2 --user 10001:10001 --cap-drop ALL --security-opt=no-new-privileges \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,noexec,size=48m --pids-limit 192 \
    --mount "type=volume,src=$volume,dst=/data" --log-driver local --log-opt max-size=1m --log-opt max-file=2 \
    --env "CUE_TELEGRAM_HTTPS_PROXY=$proxy" --env "TZ=${TZ:-UTC}" "$image" /bin/sh -ec '
        for file in cinebridge.db master.key admin.token; do test -s /data/"$file" || exit 1; done
        exec python -m cinebridge serve --host 127.0.0.1 --port 8766
    ')" || fail CONTAINER_FAILED
event LIBRARY
http() { curl -q -sf --noproxy '*' --max-time 1 -H 'X-Cue-Request: 1' "http://127.0.0.1:8766/$1"; }
for ((n=0;n<140;n++)); do
    cancelled
    if http healthz | grep -Eq '"app"[[:space:]]*:[[:space:]]*"Cue"' && \
       http api/quark/status | grep -q '"connected"'; then
        event READY
        IFS= read -r _ <&3 || :
        exit 0
    fi
    if (( n%10 == 9 )); then
        [[ "$(docker inspect --format '{{.State.Running}}' "$container_id" 2>/dev/null || :)" == true ]] || fail CONTAINER_FAILED
    fi
    sleep 0.15
done
fail NOT_READY
