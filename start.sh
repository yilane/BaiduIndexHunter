#!/usr/bin/env bash
# ============================================================================
# BaiduIndexHunter - 一键启动脚本 (Windows Git Bash / Linux / macOS 通用)
# 检查环境 → 安装依赖（如缺失）→ 启动后端 + 前端
# ============================================================================

set -e

# Windows 下强制 Python 使用 UTF-8，避免中文日志乱码
export PYTHONUTF8=1

# 获取项目根目录（脚本所在目录）
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$SCRIPT_DIR"
BACKEND_DIR="$PROJECT_ROOT/baidu-index-hunter-backend"
FRONTEND_DIR="$PROJECT_ROOT/baidu-index-hunter-frontend"
VENV_DIR="$BACKEND_DIR/venv"

# 服务端口（可用环境变量覆盖）
BACKEND_PORT="${FLASK_PORT:-5001}"
FRONTEND_PORT="${FRONTEND_PORT:-5174}"
REDIS_HOST="${REDIS_HOST:-127.0.0.1}"
REDIS_PORT="${REDIS_PORT:-6379}"
MYSQL_HOST="${MYSQL_HOST:-127.0.0.1}"
MYSQL_PORT="${MYSQL_PORT:-3306}"

# 颜色输出
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

log_info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }

# ----------------------------------------------------------------------------
# 工具函数
# ----------------------------------------------------------------------------

# TCP 端口探测（不依赖 redis-cli/mysql 等客户端命令）
port_in_use() {
    (exec 3<>"/dev/tcp/$1/$2") 2>/dev/null || return 1
    exec 3>&- 3<&- 2>/dev/null || true
    return 0
}

# 文件 MD5（macOS 用 md5 -q，其余用 md5sum）
hash_file() {
    if command -v md5sum &>/dev/null; then
        md5sum "$1" | cut -d' ' -f1
    else
        md5 -q "$1"
    fi
}

# ----------------------------------------------------------------------------
# 1. 环境检查
# ----------------------------------------------------------------------------
PYTHON_CMD=""

# 选择一个版本 >= 3.11 的 Python 命令
pick_python() {
    local cmd
    for cmd in python3 python py; do
        command -v "$cmd" &>/dev/null || continue
        if [[ "$("$cmd" -c 'import sys; print("ok" if sys.version_info >= (3, 11) else "fail")' 2>/dev/null || echo fail)" == "ok" ]]; then
            PYTHON_CMD="$cmd"
            return 0
        fi
    done
    return 1
}

# 解析 venv 中的 Python 可执行文件路径（Windows: Scripts/, Unix: bin/）
resolve_venv_python() {
    if [[ -f "$VENV_DIR/Scripts/python.exe" ]]; then
        VENV_PYTHON="$VENV_DIR/Scripts/python.exe"
    elif [[ -f "$VENV_DIR/Scripts/python" ]]; then
        VENV_PYTHON="$VENV_DIR/Scripts/python"
    elif [[ -f "$VENV_DIR/bin/python" ]]; then
        VENV_PYTHON="$VENV_DIR/bin/python"
    else
        VENV_PYTHON=""
    fi
}

check_env() {
    log_info "检查运行环境..."

    # Python 3.11+（已有可用 venv 时可跳过系统 Python 检查）
    resolve_venv_python
    if [[ -n "$VENV_PYTHON" ]]; then
        log_info "  ✓ Python $("$VENV_PYTHON" --version 2>&1) (使用 venv)"
    elif pick_python; then
        log_info "  ✓ Python $("$PYTHON_CMD" --version 2>&1)"
    else
        log_error "  ✗ 未找到 Python 3.11+，请安装后再试"
        exit 1
    fi

    # Node.js 18+
    if command -v node &>/dev/null; then
        NODE_VER=$(node -v 2>/dev/null | sed 's/v//' | cut -d. -f1)
        if [[ "$NODE_VER" -ge 18 ]] 2>/dev/null; then
            log_info "  ✓ Node.js $(node -v)"
        else
            log_error "  ✗ 需要 Node.js 18+，当前: $(node -v)"
            exit 1
        fi
    else
        log_error "  ✗ 未找到 Node.js，请安装 Node.js 18+"
        exit 1
    fi

    # Redis（TCP 探测，兼容 Docker 部署）
    if port_in_use "$REDIS_HOST" "$REDIS_PORT"; then
        log_info "  ✓ Redis 已运行 ($REDIS_HOST:$REDIS_PORT)"
    else
        log_warn "  ⚠ Redis 未运行 ($REDIS_HOST:$REDIS_PORT 无法连接)，调度任务将不可用"
        log_warn "    Docker 用户可执行: docker start fba_redis"
    fi

    # MySQL（TCP 探测，无需客户端命令）
    if port_in_use "$MYSQL_HOST" "$MYSQL_PORT"; then
        log_info "  ✓ MySQL 已运行 ($MYSQL_HOST:$MYSQL_PORT)"
    else
        log_warn "  ⚠ MySQL 未运行 ($MYSQL_HOST:$MYSQL_PORT 无法连接)，请先启动 MySQL 8.0+"
    fi

    # 后端 .env
    if [[ -f "$BACKEND_DIR/config/.env" ]]; then
        log_info "  ✓ 后端 .env 已配置"
    else
        log_error "  ✗ 未找到 $BACKEND_DIR/config/.env"
        log_error "    请复制 config/.env.example 为 config/.env 并填写 MYSQL_PASSWORD、API_SECRET_KEY"
        exit 1
    fi
}

# ----------------------------------------------------------------------------
# 2. 安装/检查依赖
# ----------------------------------------------------------------------------
setup_deps() {
    log_info "检查并安装依赖..."

    # 后端：虚拟环境（不存在则创建，并重新解析 venv python 路径）
    resolve_venv_python
    if [[ -z "$VENV_PYTHON" ]]; then
        pick_python || { log_error "  创建虚拟环境需要 Python 3.11+"; exit 1; }
        log_info "  创建 Python 虚拟环境..."
        "$PYTHON_CMD" -m venv "$VENV_DIR"
        resolve_venv_python
    fi

    # 后端：仅当 requirements.txt 变化或首次运行时才安装依赖
    local req_file="$BACKEND_DIR/requirements.txt"
    local marker="$VENV_DIR/.requirements.hash"
    local req_hash
    req_hash="$(hash_file "$req_file")"
    if [[ -f "$marker" && "$(cat "$marker" 2>/dev/null)" == "$req_hash" ]]; then
        log_info "  ✓ 后端依赖已安装 (requirements.txt 未变化)"
    else
        log_info "  安装后端依赖（首次或依赖有变化，可能需要几分钟）..."
        if ! "$VENV_PYTHON" -m pip install -q -r "$req_file" 2>/dev/null; then
            log_warn "  官方源安装失败，改用国内镜像..."
            "$VENV_PYTHON" -m pip install -q -r "$req_file" -i https://pypi.tuna.tsinghua.edu.cn/simple
        fi
        echo "$req_hash" > "$marker"
        log_info "  ✓ 后端依赖安装完成"
    fi

    # 前端：node_modules
    if [[ -d "$FRONTEND_DIR/node_modules" ]]; then
        log_info "  ✓ 前端 node_modules 已存在"
    else
        log_info "  安装前端依赖..."
        (cd "$FRONTEND_DIR" && npm install)
    fi
}

# ----------------------------------------------------------------------------
# 3. 启动服务
# ----------------------------------------------------------------------------
BACKEND_PID=""

cleanup() {
    trap - SIGINT SIGTERM EXIT
    if [[ -n "$BACKEND_PID" ]] && kill -0 "$BACKEND_PID" 2>/dev/null; then
        log_info "停止后端服务 (PID: $BACKEND_PID)..."
        kill "$BACKEND_PID" 2>/dev/null || true
        wait "$BACKEND_PID" 2>/dev/null || true
    fi
    exit 0
}

trap cleanup SIGINT SIGTERM EXIT

print_urls() {
    log_info "----------------------------------------"
    log_info "后端: http://localhost:$BACKEND_PORT"
    log_info "API 文档: http://localhost:$BACKEND_PORT/api/docs/"
    log_info "前端: http://localhost:$FRONTEND_PORT/"
    log_info "按 Ctrl+C 停止本脚本启动的服务"
    log_info "----------------------------------------"
}

start_services() {
    # ---- 后端 ----
    if port_in_use 127.0.0.1 "$BACKEND_PORT"; then
        log_warn "端口 $BACKEND_PORT 已被占用，后端可能已在运行，跳过启动"
        log_warn "如需重启后端，请先停止占用该端口的进程"
    else
        log_info "启动后端服务..."
        (cd "$BACKEND_DIR" && exec "$VENV_PYTHON" app.py) &
        BACKEND_PID=$!

        # 等待后端就绪（最多 30 次 x 1s）
        log_info "等待后端就绪..."
        local ready=0
        for i in $(seq 1 30); do
            if port_in_use 127.0.0.1 "$BACKEND_PORT"; then
                log_info "  ✓ 后端已启动: http://localhost:$BACKEND_PORT"
                ready=1
                break
            fi
            # 进程已退出则直接报错，避免傻等
            if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
                log_error "  ✗ 后端进程异常退出，请检查上方日志或 logs/ 目录"
                exit 1
            fi
            sleep 1
        done
        [[ "$ready" -eq 1 ]] || log_warn "后端健康检查超时，可能仍在启动中"
    fi

    # ---- 前端 ----
    if port_in_use 127.0.0.1 "$FRONTEND_PORT"; then
        log_warn "端口 $FRONTEND_PORT 已被占用，前端可能已在运行，跳过启动"
        log_warn "如需重启前端，Windows 可执行: taskkill //F //PID <占用进程ID>"
    fi

    print_urls

    if port_in_use 127.0.0.1 "$FRONTEND_PORT"; then
        log_info "前端已在运行，直接访问 http://localhost:$FRONTEND_PORT/"
        log_info "本脚本将继续在后台托管后端服务，按 Ctrl+C 可停止后端"
        wait
    else
        log_info "启动前端服务..."
        cd "$FRONTEND_DIR" && npm run dev
    fi
}

# ----------------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------------
main() {
    cd "$PROJECT_ROOT"
    log_info "BaiduIndexHunter 2.0 启动脚本"
    log_info "项目根目录: $PROJECT_ROOT"
    echo ""

    check_env
    echo ""
    setup_deps
    echo ""
    start_services
}

main "$@"
