#!/bin/zsh -f
# Offline copy of the keys and a transactionally consistent SQLite snapshot.
# This command never starts the VM and never sends anything off the Mac.
set -euo pipefail
unsetopt MULTIOS
umask 077
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
unset DOCKER_CONTEXT DOCKER_TLS_VERIFY DOCKER_CERT_PATH
export DOCKER_HOST="unix://$HOME/.colima/cue/docker.sock"
owner=$(docker inspect --type container --format '{{index .Config.Labels "io.cue.local.mac"}}' cue-quark 2>/dev/null || :)
if [[ "$owner" != on-demand-v1 ]]; then
    echo '请先打开「应用程序」中的 Cue。片库出现后再进行备份。'
    exit 1
fi
dir="$HOME/Library/Application Support/Cue/Backups"
mkdir -p "$dir"
target="$dir/Cue-$(date '+%Y%m%d-%H%M%S').tar.gz"
test ! -e "$target"
temp="$(mktemp "$dir/.snapshot.XXXXXX")"
trap 'rm -f -- "$temp"' EXIT
trap 'exit 130' INT TERM HUP
echo '正在备份片库与登录密钥。请等备份完成后再退出 Cue。'
docker exec -i cue-quark python - <<'PY' | gzip -1 -n >"$temp"
import contextlib
import os
import pathlib
import sqlite3
import sys
import tarfile
import tempfile

os.umask(0o077)
root = pathlib.Path("/data")
with tempfile.TemporaryDirectory(dir=root, prefix=".snapshot-") as temp:
    database = pathlib.Path(temp) / "cinebridge.db"
    with contextlib.closing(sqlite3.connect("file:/data/cinebridge.db?mode=ro", uri=True)) as src:
        with contextlib.closing(sqlite3.connect(database)) as dest:
            src.backup(dest, pages=2048)
            if dest.execute("pragma quick_check").fetchone() != ("ok",):
                raise SystemExit("备份校验失败。")
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as out:
        for file in (database, root / "master.key", root / "admin.token"):
            if file.is_symlink() or not file.is_file() or not file.stat().st_size:
                raise SystemExit("数据目录不完整，未生成备份。")
            out.add(file, arcname=file.name, recursive=False)
PY
gzip -t "$temp"
[[ "$(tar -tzf "$temp")" == $'cinebridge.db\nmaster.key\nadmin.token' ]] || exit 1
mv -n "$temp" "$target"
echo "已验证并保存至 $target"
echo '备份含登录密钥，请留在本机，切勿分享。'
