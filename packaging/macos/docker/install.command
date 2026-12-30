#!/bin/zsh -f
# Install from the offline application + image pair, or from this checkout.
set -euo pipefail
unsetopt MULTIOS
umask 077
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
unset DOCKER_CONTEXT DOCKER_TLS_VERIFY DOCKER_CERT_PATH COLIMA_HOME LIMA_HOME
here="${0:A:h}"
cd "$here"
target=/Applications/Cue.app
engine="$HOME/.colima/cue"
export DOCKER_HOST="unix://$engine/docker.sock"
volume=cue-quark-data
owner=on-demand-v1
image=cue-quark:mac-arm64
identity=io.cue.local.mac.ondemand
tmp="$(mktemp -d)"
started=0
fresh=0
cleanup() {
    trap - EXIT
    if [[ "$started" = 1 ]]; then
        colima stop --profile cue || echo '停止专用环境遇到问题。请运行 colima stop --profile cue。' >&2
    fi
    rm -rf -- "$tmp"
}
trap cleanup EXIT
trap 'exit 130' INT HUP TERM
fail() { echo "$1" >&2; exit 1; }
app_id() { plutil -extract CFBundleIdentifier raw "$1/Contents/Info.plist" 2>/dev/null || :; }
[[ "$(uname -m)" = arm64 && "$(sw_vers -productVersion | cut -d. -f1)" -ge 14 ]] || fail '需要 Apple 芯片 Mac 和 macOS 14 或更高版本。'
[[ -w /Applications ]] || fail '当前账号不能写入应用程序目录。'
[[ ! -e "$target" || "$(app_id "$target")" == "$identity" ]] || fail '已有同名应用，已保留原程序。请先处理重名再安装。'
if pgrep -f '^/Applications/Cue[.]app/Contents/MacOS/Cue($| )' >/dev/null; then fail '请先退出 Cue。'; fi
if [[ -e "$engine" ]]; then
    [[ -f "$engine/.cue-owner" && "$(cat "$engine/.cue-owner")" = "$owner" ]] || fail '已有其他程序使用名为 cue 的 Colima 环境，已停止安装。'
else
    fresh=1
fi
command -v docker >/dev/null && command -v colima >/dev/null || fail '需要 Homebrew 的 colima 和 docker。请先运行 brew install colima docker。'
if [[ -f Cue.app.zip || -f cue-quark-arm64.tar.gz ]]; then
    [[ -s SHA256SUMS ]] || fail '缺少离线包校验文件。'
    shasum -a 256 -c SHA256SUMS
    ditto -x -k Cue.app.zip "$tmp"
    codesign --verify --strict --deep "$tmp/Cue.app"
    [[ "$(app_id "$tmp/Cue.app")" = "$identity" ]] || fail '应用标识与安装包不符。'
else
    [[ -s Dockerfile && -x bundle.sh && -f ../../../requirements.lock ]] || fail '请在完整的安装包或源码目录内运行。'
    command -v docker-buildx >/dev/null || fail '从源码构建还需要 brew install docker-buildx。'
    xcrun --find swiftc >/dev/null
fi
echo '正在准备专用 Docker 环境。首次创建 Linux 虚拟机时需要联网。'
if ! colima status --profile cue >/dev/null 2>&1; then
    started=1
    if [[ "$fresh" = 1 ]]; then
        mkdir -p "$engine"
        echo "$owner" > "$engine/.cue-owner"
        colima start --profile cue --runtime docker --vm-type vz --cpus 2 --memory 1 --disk 12 \
            --mount none --binfmt=false --ssh-config=false --activate=false --port-forwarder ssh --template=false
    else
        colima start --profile cue --activate=false --ssh-config=false --mount none --binfmt=false --save-config=false
    fi
fi
docker info --format '{{.ServerVersion}}' >/dev/null
[[ -z "$(docker ps -q)" ]] || fail '专用环境内仍有程序在运行，请关闭后重试。'
if [[ -d "$tmp/Cue.app" ]]; then
    docker image load --input cue-quark-arm64.tar.gz
else
    # Respect a local system tunnel during this build without saving it in the image.
    port="$(scutil --proxy | awk '$1=="HTTPSEnable"{e=$3} $1=="HTTPSProxy"{h=$3} $1=="HTTPSPort"{p=$3}
        END{if(e==1 && (h=="127.0.0.1" || h=="localhost") && p~/^[0-9]+$/ && p>0 && p<65536) print p}')"
    args=()
    if [[ -n "$port" ]]; then args=(--build-arg "HTTPS_PROXY=http://192.168.5.2:$port"); fi
    docker-buildx build --load --provenance=false "${args[@]}" --file "$here/Dockerfile" --tag "$image" ../../..
    "$here/bundle.sh" "$tmp/Cue.app"
fi
[[ "$(docker image inspect --format '{{.Id}}' "$image")" == "$(cat "$tmp/Cue.app/Contents/Resources/image.id")" ]] || fail '镜像版本和应用版本不一致。'
if ! docker volume inspect "$volume" >/dev/null 2>&1; then
    [[ ! -e "$engine/.cue-library" ]] || fail '原有片库卷缺失。为保护数据，已停止安装。'
    docker volume create --label "io.cue.local.mac=$owner" "$volume" >/dev/null
fi
[[ "$(docker volume inspect --format '{{index .Labels "io.cue.local.mac"}}' "$volume")" = "$owner" ]] || fail '发现同名数据卷，已保留原有数据。'
# Never create a new key next to a pre-existing database.
docker run --rm -i --pull=never --network none --read-only --user 10001:10001 --cap-drop ALL \
    --security-opt no-new-privileges --mount "type=volume,src=$volume,dst=/data" "$image" python - <<'PY'
from pathlib import Path
from cinebridge.core import Store
root = Path("/data")
required = [root / name for name in ("cinebridge.db","master.key","admin.token")]
if any(root.iterdir()) and not all(f.is_file() and f.stat().st_size for f in required):
    raise SystemExit("片库文件不完整，已停止安装。请先从个人备份恢复。")
store = Store(root)
with store.db() as db:
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise SystemExit("片库校验失败，已停止安装。")
PY
echo "$owner" > "$engine/.cue-library"
# Use a same-filesystem staging directory. Keep the previous bundle until the
# replacement has been completely copied and checked.
stage="$(mktemp -d /Applications/.cue-install.XXXXXX)"
ditto "$tmp/Cue.app" "$stage/Cue.app"
codesign --verify --deep --strict "$stage/Cue.app"
if [[ -e "$target" ]]; then mv "$target" "$stage/previous.app"; fi
if ! mv "$stage/Cue.app" "$target"; then
    [[ ! -e "$stage/previous.app" ]] || mv "$stage/previous.app" "$target"
    fail '安装失败，原程序已保留。'
fi
if [[ -e "$stage/previous.app" ]]; then rm -rf -- "$stage/previous.app"; fi
rmdir "$stage"
echo '安装完成。请在「应用程序」中打开 Cue，点击「退出 Cue」时会一并关闭专用 Docker 环境。'
