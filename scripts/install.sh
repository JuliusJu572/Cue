#!/usr/bin/env bash
set -euo pipefail
# Cue 一键启动与更新脚本（国内免代理直连 + 全新 Mac/Linux 免装 Docker/Git/Python 自动绿色引导）

FORCE_UPDATE="${CUE_UPDATE:-0}"
for arg in "$@"; do
  case "$arg" in
    --update|-u) FORCE_UPDATE="1" ;;
  esac
done

PORT="${CUE_PORT:-${CINEBRIDGE_PORT:-8766}}"
MIRROR_BASE="${CUE_MIRROR_BASE:-https://cue.mukicheung.com}"
MIRROR_BASE="${MIRROR_BASE%/}"
MIRROR_HOST="${MIRROR_BASE#https://}"
MIRROR_HOST="${MIRROR_HOST#http://}"
MIRROR_HOST="${MIRROR_HOST%/}"

fetch_latest_source() {
  local dest="$1"
  local repo="${2:-Mukicheung/Cue}"
  mkdir -p "$dest"
  local tmp_tgz
  tmp_tgz="$(mktemp -t cue-src.XXXXXX.tar.gz)"
  if curl -fsSL --connect-timeout 6 --max-time 45 "${MIRROR_BASE}/cue-latest.tar.gz" -o "$tmp_tgz" 2>/dev/null; then
    tar -xzf "$tmp_tgz" -C "$dest" --strip-components=1
    rm -f "$tmp_tgz"
    return 0
  elif command -v git >/dev/null 2>&1 && [[ ! -d "$dest/.git" ]] && git clone --depth 1 "https://github.com/$repo.git" "${dest}.tmp" 2>/dev/null; then
    rm -rf "$dest" && mv "${dest}.tmp" "$dest"
    rm -f "$tmp_tgz"
    return 0
  elif curl -fsSL --connect-timeout 8 --max-time 60 "https://codeload.github.com/$repo/tar.gz/refs/heads/main" -o "$tmp_tgz" 2>/dev/null; then
    tar -xzf "$tmp_tgz" -C "$dest" --strip-components=1
    rm -f "$tmp_tgz"
    return 0
  fi
  rm -f "$tmp_tgz"
  return 1
}

if [[ -f ./compose.yaml && -f ./pyproject.toml ]] && grep -q 'name = "cinebridge"' ./pyproject.toml; then
  install_dir="$PWD"
  if [[ "$FORCE_UPDATE" == "1" ]]; then
    echo "正在更新当前目录 Cue 至最新版本..."
    fetch_latest_source "$install_dir" || echo "提示：在线拉取更新未成功，将继续使用当前本地代码启动。"
  fi
else
  CUE_REPO="${CUE_REPO:-Mukicheung/Cue}"
  [[ "$CUE_REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || { echo '无效仓库名称' >&2; exit 1; }
  install_dir="${CUE_INSTALL_DIR:-$HOME/cue}"
  if [[ ! -f "$install_dir/pyproject.toml" || "$FORCE_UPDATE" == "1" ]]; then
    echo "正在获取 Cue 最新正式版..."
    if ! fetch_latest_source "$install_dir" "$CUE_REPO"; then
      echo "下载 Cue 源码失败，请检查网络连接后重试。" >&2
      exit 1
    fi
  fi
fi

cd "$install_dir"
url="http://127.0.0.1:${PORT}"

local_health_ok() {
  curl --noproxy '*' -fsS "${url}/healthz" >/dev/null 2>&1
}

if [[ "$FORCE_UPDATE" != "1" ]] && local_health_ok; then
  echo "Cue 已在运行：${url}（如需升级最新版可加 --update 参数）"
  command -v open >/dev/null 2>&1 && open "$url" >/dev/null 2>&1 || true
  exit 0
fi

wait_and_open_browser() {
  local target_url="$1"
  for _ in $(seq 1 80); do
    if curl --noproxy '*' -fsS "${target_url}/healthz" >/dev/null 2>&1; then
      echo "Cue 服务已就绪：${target_url}"
      if command -v open >/dev/null 2>&1; then
        open "$target_url" >/dev/null 2>&1 || true
      elif command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$target_url" >/dev/null 2>&1 || true
      fi
      return 0
    fi
    sleep 0.5
  done
  return 1
}

if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  echo "检测到运行中的 Docker，正在拉取最新镜像并启动 Cue..."
  if docker pull "${MIRROR_HOST}/mukicheung/cue:latest" >/dev/null 2>&1; then
    docker tag "${MIRROR_HOST}/mukicheung/cue:latest" cinebridge:local >/dev/null 2>&1 || true
    if CUE_PORT="$PORT" docker compose up -d --no-build --force-recreate --wait --wait-timeout 120; then
      wait_and_open_browser "$url" || true
      printf '\nCue 已在后台常驻启动：%s\n局域网其他设备访问：http://<本机局域网IP>:%s\n' "$url" "$PORT"
      exit 0
    fi
  fi
  echo "预编译容器未命中，切换本机 Python 极速模式..."
elif [[ -d "$HOME/.docker" || -d "/Applications/Docker.app" || -d "/Applications/OrbStack.app" ]]; then
  echo "提示：检测到本机安装了 Docker 但当前未运行，将使用本机独立 Python 数据目录启动（若之前在 Docker 内绑定过账号，启动 Docker 后重跑即可恢复）。"
fi

export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.cargo/bin:$HOME/.local/share/cue/bin:$HOME/.local/share/mise/shims:$PATH"

find_python311() {
  for cand in python3.13 python3.12 python3.11 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if command -v "$cand" >/dev/null 2>&1; then
      if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
        echo "$cand"
        return 0
      fi
    fi
  done
  if [[ "$(uname -s)" != "Darwin" ]] || xcode-select -p >/dev/null 2>&1; then
    if command -v python3 >/dev/null 2>&1 && python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      echo "python3"
      return 0
    fi
  fi
  return 1
}

VENV_DIR="$install_dir/.venv-cue"

bootstrap_with_uv() {
  local uv_dir="$HOME/.local/share/cue/bin"
  local uv_bin=""
  if command -v uv >/dev/null 2>&1; then
    uv_bin="$(command -v uv)"
  elif [[ -x "$uv_dir/uv" ]]; then
    uv_bin="$uv_dir/uv"
  else
    echo "本机未检测到 Python 3.11+，正在自动下载轻量独立运行引擎（免装 Xcode 与 Homebrew）..."
    mkdir -p "$uv_dir"
    if ! (curl -LsSf --connect-timeout 6 "${MIRROR_BASE}/uv-install.sh" | env UV_UNMANAGED_INSTALL="$uv_dir" sh >/dev/null 2>&1 \
      || curl -LsSf --connect-timeout 10 "https://astral.sh/uv/install.sh" | env UV_UNMANAGED_INSTALL="$uv_dir" sh >/dev/null 2>&1); then
      return 1
    fi
    uv_bin="$uv_dir/uv"
  fi
  echo "[1/2] 正在通过高速镜像自动准备独立 Python 3.12 环境..."
  if ! env UV_PYTHON_INSTALL_MIRROR="https://mirror.nju.edu.cn/github-release/indygreg/python-build-standalone" "$uv_bin" venv --python 3.12 "$VENV_DIR" 2>/dev/null; then
    "$uv_bin" venv --python 3.12 "$VENV_DIR"
  fi
  echo "[2/2] 正在通过国内高速镜像安装 Cue 组件..."
  "$uv_bin" pip install --python "$VENV_DIR/bin/python" \
    --index-url https://pypi.tuna.tsinghua.edu.cn/simple \
    --extra-index-url https://mirrors.aliyun.com/pypi/simple/ \
    -e "$install_dir"
}

pip_fast_install() {
  local pip_bin="$1"
  shift
  local mirrors=(
    "https://pypi.tuna.tsinghua.edu.cn/simple"
    "https://mirrors.aliyun.com/pypi/simple/"
    "https://pypi.org/simple"
  )
  for mirror in "${mirrors[@]}"; do
    echo "  -> 正在连接软件源 (${mirror})..."
    if "$pip_bin" install --disable-pip-version-check --progress-bar on -i "$mirror" "$@"; then
      return 0
    fi
    echo "  -> 当前镜像响应异常，正在自动切换备用源..."
  done
  return 1
}

if [[ ! -x "$VENV_DIR/bin/cinebridge" || "$FORCE_UPDATE" == "1" ]]; then
  if PYTHON_BIN="$(find_python311)"; then
    if [[ ! -x "$VENV_DIR/bin/python" ]]; then
      echo "[1/3] 首次运行：正在创建本地独立运行环境..."
      "$PYTHON_BIN" -m venv "$VENV_DIR"
    fi
    echo "[2/3] 正在通过高速镜像安装依赖组件（约 15~30 秒）..."
    pip_fast_install "$VENV_DIR/bin/pip" -e "$install_dir"
    echo "[3/3] 依赖安装完成！"
  else
    if ! bootstrap_with_uv; then
      echo "自动准备 Python 3.12 失败，请先安装 Python 3.11+（https://www.python.org/downloads/）后重试。" >&2
      exit 1
    fi
  fi
fi

printf '\n正在启动 Cue 服务：%s（就绪后将自动打开浏览器）\n关闭此窗口将停止服务。\n\n' "$url"
(wait_and_open_browser "$url" || true) &
exec "$VENV_DIR/bin/cinebridge" serve --host 0.0.0.0 --port "$PORT"
