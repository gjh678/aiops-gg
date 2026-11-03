@echo off
REM ============================================================
REM  AIOps 项目环境自愈脚本（Windows）
REM  作用：无论项目拷到哪台电脑、哪个路径，跑这个脚本就能用。
REM  幂等：已经能用就直接跳过，坏了就自动重建。
REM  用法：双击，或在命令行执行 setup.bat
REM ============================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo [1/4] 检查 Python...
where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] 没找到 python 命令。
    echo         请先装 Python 3.10+ 并勾选 "Add python.exe to PATH"。
    pause
    exit /b 1
)
for /f "tokens=*" %%v in ('python -c "import sys;print(sys.version.split()[0])"') do set PYVER=%%v
echo        当前 python 版本: %PYVER%

echo [2/4] 检查虚拟环境...
set VENV_OK=0
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys" >nul 2>nul
    if not errorlevel 1 set VENV_OK=1
)

if "%VENV_OK%"=="1" (
    echo        .venv 可用，跳过重建
) else (
    if exist ".venv" (
        echo        .venv 已损坏（很可能是从别的电脑拷来的），重命名备份...
        if exist ".venv.broken" rmdir /s /q ".venv.broken"
        move ".venv" ".venv.broken" >nul 2>nul
    )
    echo        正在创建 .venv（用当前机器的 Python）...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] 创建虚拟环境失败。
        pause
        exit /b 1
    )
)

echo [3/4] 安装依赖（有缓存，第二次会很快）...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo [WARN] 首次安装失败，可能是网络问题。重试一次...
    ".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
)

echo [4/4] 自检...
".venv\Scripts\python.exe" -c "import fastapi, httpx, pydantic, pydantic_settings; print('        依赖 OK   fastapi', fastapi.__version__)"
if errorlevel 1 (
    echo [ERROR] 依赖不完整，请检查上面的报错。
    pause
    exit /b 1
)
if exist "tests" (
    ".venv\Scripts\python.exe" -m pytest tests -q 2>nul | findstr /C:"passed" >nul
    if not errorlevel 1 (
        ".venv\Scripts\python.exe" -m pytest tests -q 2>nul | findstr /C:"passed"
    )
)

echo.
echo ============================================================
echo  完成。常用命令：
echo    .venv\Scripts\python.exe -m uvicorn app.main:app --reload
echo    .venv\Scripts\python.exe -m pytest -q
echo ============================================================
pause
