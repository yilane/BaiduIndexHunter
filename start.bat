@echo off
setlocal EnableDelayedExpansion
rem ============================================================================
rem BaiduIndexHunter - 一键启动脚本 (Windows cmd / 双击运行)
rem 检查环境 → 安装依赖（如缺失）→ 启动后端 + 前端
rem 等价的 bash 版本见 start.sh（Git Bash / Linux / macOS）
rem ============================================================================

rem 注：GBK 控制台不设 PYTHONUTF8，Python 按系统代码页输出中文日志
set "PYTHONIOENCODING=gbk:replace"

rem 路径（脚本所在目录）
set "PROJECT_ROOT=%~dp0"
if "%PROJECT_ROOT:~-1%"=="\" set "PROJECT_ROOT=%PROJECT_ROOT:~0,-1%"
set "BACKEND_DIR=%PROJECT_ROOT%\baidu-index-hunter-backend"
set "FRONTEND_DIR=%PROJECT_ROOT%\baidu-index-hunter-frontend"
set "VENV_DIR=%BACKEND_DIR%\venv"
set "VENV_PYTHON=%VENV_DIR%\Scripts\python.exe"

rem 服务端口（可用环境变量覆盖）
if defined FLASK_PORT (set "BACKEND_PORT=%FLASK_PORT%") else set "BACKEND_PORT=5001"
if defined FRONTEND_PORT (set "FRONTEND_PORT=%FRONTEND_PORT%") else set "FRONTEND_PORT=5174"
if defined REDIS_HOST (set "REDIS_HOST=%REDIS_HOST%") else set "REDIS_HOST=127.0.0.1"
if defined REDIS_PORT (set "REDIS_PORT=%REDIS_PORT%") else set "REDIS_PORT=6379"
if defined MYSQL_HOST (set "MYSQL_HOST=%MYSQL_HOST%") else set "MYSQL_HOST=127.0.0.1"
if defined MYSQL_PORT (set "MYSQL_PORT=%MYSQL_PORT%") else set "MYSQL_PORT=3306"

goto :main

rem ---------------------------------------------------------------------------
rem 工具子程序
rem ---------------------------------------------------------------------------

rem 用法: call :log_info "消息"   （颜色标签 + 消息）
:log_info
echo [INFO] %~1
exit /b 0

:log_warn
echo [WARN] %~1
exit /b 0

:log_error
echo [ERROR] %~1
exit /b 1

rem 用法: call :port_in_use host port    （errorlevel 0 = 端口在监听/可连接）
rem 本机 127.0.0.1 用 netstat（快）；远程主机用 PowerShell TcpClient 探测
:port_in_use
if "%~1"=="127.0.0.1" (
    netstat -ano | findstr /C:":%~2 " | findstr /C:"LISTENING" >nul 2>&1
    exit /b !errorlevel!
)
powershell -NoProfile -Command "$c=New-Object Net.Sockets.TcpClient;try{$c.Connect('%~1',%~2);exit 0}catch{exit 1}finally{$c.Close()}" >nul 2>&1
exit /b !errorlevel!

rem 用法: call :pick_python    （找到系统 Python 3.11+ 时设置 SYSTEM_PYTHON）
:pick_python
set "SYSTEM_PYTHON="
for %%c in (python py) do (
    if not defined SYSTEM_PYTHON (
        set "PYV="
        for /f "usebackq delims=" %%v in (`%%c -c "import sys; print(sys.version_info[0]*100+sys.version_info[1])" 2^>nul`) do set "PYV=%%v"
        if not "!PYV!"=="" if !PYV! GEQ 311 set "SYSTEM_PYTHON=%%c"
    )
)
exit /b 0

rem ---------------------------------------------------------------------------
rem 1. 环境检查
rem ---------------------------------------------------------------------------
:check_env
call :log_info "检查运行环境..."

rem Python 3.11+（已有可用 venv 时可跳过系统 Python 检查）
if exist "%VENV_PYTHON%" (
    for /f "usebackq delims=" %%v in (`"%VENV_PYTHON%" --version 2^>^&1`) do set "PYVER=%%v"
    call :log_info "  √ !PYVER! (使用 venv)"
) else (
    call :pick_python
    if defined SYSTEM_PYTHON (
        for /f "usebackq delims=" %%v in (`!SYSTEM_PYTHON! --version 2^>^&1`) do set "PYVER=%%v"
        call :log_info "  √ !PYVER!"
    ) else (
        call :log_error "  × 未找到 Python 3.11+，请安装后再试"
        exit /b 1
    )
)

rem Node.js 18+
where node >nul 2>&1
if errorlevel 1 (
    call :log_error "  × 未找到 Node.js，请安装 Node.js 18+"
    exit /b 1
)
set "NODEV="
for /f "usebackq delims=" %%v in (`node -v 2^>nul`) do set "NODEV=%%v"
set "NODEMAJOR=%NODEV:~1%"
for /f "delims=." %%a in ("%NODEMAJOR%") do set "NODEMAJOR=%%a"
if !NODEMAJOR! LSS 18 (
    call :log_error "  × 需要 Node.js 18+，当前: %NODEV%"
    exit /b 1
)
call :log_info "  √ Node.js %NODEV%"

rem Redis（本机端口探测，兼容 Docker 部署）
call :port_in_use %REDIS_HOST% %REDIS_PORT%
if not errorlevel 1 (
    call :log_info "  √ Redis 已运行 (%REDIS_HOST%:%REDIS_PORT%)"
) else (
    call :log_warn "  Redis 未运行 (%REDIS_HOST%:%REDIS_PORT% 无法连接)，调度任务将不可用"
    call :log_warn "    Docker 用户可执行: docker start fba_redis"
)

rem MySQL（本机端口探测）
call :port_in_use %MYSQL_HOST% %MYSQL_PORT%
if not errorlevel 1 (
    call :log_info "  √ MySQL 已运行 (%MYSQL_HOST%:%MYSQL_PORT%)"
) else (
    call :log_warn "  MySQL 未运行 (%MYSQL_HOST%:%MYSQL_PORT% 无法连接)，请先启动 MySQL"
)

rem 后端 .env
if exist "%BACKEND_DIR%\config\.env" (
    call :log_info "  √ 后端 .env 已配置"
) else (
    call :log_error "  × 未找到 %BACKEND_DIR%\config\.env"
    call :log_error "    请复制 config\.env.example 为 config\.env 并填写 MYSQL_PASSWORD、API_SECRET_KEY"
    exit /b 1
)
exit /b 0

rem ---------------------------------------------------------------------------
rem 2. 安装/检查依赖
rem ---------------------------------------------------------------------------
:setup_deps
call :log_info "检查并安装依赖..."

rem 后端：虚拟环境（不存在则创建）
if not exist "%VENV_PYTHON%" (
    call :pick_python
    if not defined SYSTEM_PYTHON (
        call :log_error "  创建虚拟环境需要 Python 3.11+"
        exit /b 1
    )
    call :log_info "  创建 Python 虚拟环境..."
    !SYSTEM_PYTHON! -m venv "%VENV_DIR%"
    if errorlevel 1 (
        call :log_error "  虚拟环境创建失败"
        exit /b 1
    )
)

rem 后端：仅当 requirements.txt 变化或首次运行时才安装依赖
set "REQ_FILE=%BACKEND_DIR%\requirements.txt"
set "MARKER=%VENV_DIR%\.requirements.hash"
set "REQ_HASH="
for /f "usebackq delims=" %%h in (`certutil -hashfile "%REQ_FILE%" MD5 ^| findstr /R /C:"^[0-9a-f]*$"`) do if not defined REQ_HASH set "REQ_HASH=%%h"
set "OLD_HASH="
if exist "%MARKER%" set /p OLD_HASH=<"%MARKER%"
if "%OLD_HASH%"=="%REQ_HASH%" (
    call :log_info "  √ 后端依赖已安装 (requirements.txt 未变化)"
) else (
    call :log_info "  安装后端依赖（首次或依赖有变化，可能需要几分钟）..."
    "%VENV_PYTHON%" -m pip install -q -r "%REQ_FILE%"
    if errorlevel 1 (
        call :log_warn "  官方源安装失败，改用国内镜像..."
        "%VENV_PYTHON%" -m pip install -q -r "%REQ_FILE%" -i https://pypi.tuna.tsinghua.edu.cn/simple
        if errorlevel 1 (
            call :log_error "  后端依赖安装失败，请检查网络后重试"
            exit /b 1
        )
    )
    > "%MARKER%" echo %REQ_HASH%
    call :log_info "  √ 后端依赖安装完成"
)

rem 前端：node_modules
if exist "%FRONTEND_DIR%\node_modules" (
    call :log_info "  √ 前端 node_modules 已存在"
) else (
    call :log_info "  安装前端依赖..."
    pushd "%FRONTEND_DIR%"
    call npm install
    set "NPM_RC=!errorlevel!"
    popd
    if not "!NPM_RC!"=="0" (
        call :log_error "  前端依赖安装失败"
        exit /b 1
    )
)
exit /b 0

rem ---------------------------------------------------------------------------
rem 3. 启动服务
rem ---------------------------------------------------------------------------
:print_urls
call :log_info "----------------------------------------"
call :log_info "后端: http://localhost:%BACKEND_PORT%"
call :log_info "API 文档: http://localhost:%BACKEND_PORT%/api/docs/"
call :log_info "前端: http://localhost:%FRONTEND_PORT%/"
call :log_info "按 Ctrl+C 停止本脚本启动的服务（如未完全退出，关闭本窗口）"
call :log_info "----------------------------------------"
exit /b 0

:start_services
rem ---- 后端 ----
call :port_in_use 127.0.0.1 %BACKEND_PORT%
if not errorlevel 1 (
    call :log_warn "端口 %BACKEND_PORT% 已被占用，后端可能已在运行，跳过启动"
    call :log_warn "如需重启后端，请在 netstat -ano 输出中按端口 %BACKEND_PORT% 找到进程号，再执行 taskkill /F /PID 进程号"
) else (
    call :log_info "启动后端服务..."
    pushd "%BACKEND_DIR%"
    start "" /B "%VENV_PYTHON%" app.py
    popd

    call :log_info "等待后端就绪..."
    set "BACKEND_READY=0"
    for /l %%i in (1,1,30) do (
        if "!BACKEND_READY!"=="0" (
            call :port_in_use 127.0.0.1 %BACKEND_PORT%
            if not errorlevel 1 (
                set "BACKEND_READY=1"
                call :log_info "  √ 后端已启动: http://localhost:%BACKEND_PORT%"
            ) else (
                ping -n 2 127.0.0.1 >nul
            )
        )
    )
    if "!BACKEND_READY!"=="0" call :log_warn "后端健康检查超时（30 秒），可能仍在启动中，请查看 logs\ 目录"
)

rem ---- 前端 ----
call :port_in_use 127.0.0.1 %FRONTEND_PORT%
set "FRONTEND_RUNNING=!errorlevel!"

call :print_urls

if "!FRONTEND_RUNNING!"=="0" (
    call :log_info "前端已在运行，直接访问 http://localhost:%FRONTEND_PORT%/"
    call :log_info "本脚本将继续托管后端服务，按 Ctrl+C 或关闭本窗口停止后端"
    pause >nul
) else (
    call :log_info "启动前端服务..."
    pushd "%FRONTEND_DIR%"
    call npm run dev
    popd
)
exit /b 0

rem ---------------------------------------------------------------------------
rem 主流程
rem ---------------------------------------------------------------------------
:main
cd /d "%PROJECT_ROOT%"
call :log_info "BaiduIndexHunter 2.0 启动脚本 (Windows)"
call :log_info "项目根目录: %PROJECT_ROOT%"
echo.

call :check_env
if errorlevel 1 goto :fail
echo.
call :setup_deps
if errorlevel 1 goto :fail
echo.
call :start_services
exit /b 0

:fail
echo.
pause
exit /b 1
