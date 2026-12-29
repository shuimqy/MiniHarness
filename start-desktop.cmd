@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
if not defined DEEPSEEK_API_KEY (
    echo 请先设置用户环境变量 DEEPSEEK_API_KEY，再重新打开启动脚本。
    goto failed
)
if not exist ".venv\Scripts\python.exe" (
    echo 正在初始化 Python 环境...
    uv sync --locked || goto failed
)
cd /d "frontend\desktop" || goto failed
if not exist "node_modules\electron\dist\electron.exe" (
    echo 正在安装桌面端依赖...
    call npm.cmd ci || goto failed
)
if not exist "dist\index.html" (
    echo 正在构建桌面端...
    call npm.cmd run build || goto failed
)
set "ELECTRON_RUN_AS_NODE="
start "" "node_modules\electron\dist\electron.exe" . %* || goto failed
popd
exit /b 0

:failed
popd
echo 启动失败，请检查上方提示。
pause
exit /b 1
