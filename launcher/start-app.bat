@echo off
rem ===================================================================
rem  XiaoXing launcher - called hidden by the .vbs entry point
rem  1) locate Electron      2) locate a ready Python (fastapi+uvicorn)
rem  3) start Electron as a GUI app (no console window)
rem ===================================================================
setlocal EnableExtensions

set "ROOT=%~dp0.."
pushd "%ROOT%"
if errorlevel 1 exit /b 2
set "ROOT=%CD%"
set "FRONTEND=%ROOT%\frontend"
set "BACKEND=%ROOT%\backend"
set "LOGDIR=%ROOT%\logs"
if not exist "%LOGDIR%" mkdir "%LOGDIR%" >nul 2>&1
set "LOG=%LOGDIR%\launcher.log"

call :log "---------- launch ----------"
call :log "root: %ROOT%"

rem ---------- Electron ----------
set "ELECTRON=%FRONTEND%\node_modules\electron\dist\electron.exe"
if not exist "%ELECTRON%" (
  call :log "electron.exe not found, running npm install ..."
  where npm.cmd >nul 2>&1
  if errorlevel 1 (
    call :log "ERROR: npm not found in PATH"
    exit /b 3
  )
  pushd "%FRONTEND%"
  call npm.cmd install --no-audit --no-fund >> "%LOG%" 2>&1
  popd
  if not exist "%ELECTRON%" (
    call :log "ERROR: npm install did not produce electron.exe"
    exit /b 3
  )
)

rem ---------- Python with fastapi + uvicorn ----------
set "PYTHON="
for %%C in (
  "%BACKEND%\.venv\Scripts\python.exe"
  "%BACKEND%\venv\Scripts\python.exe"
  "D:\Anaconda3\envs\ai-chatbot\python.exe"
  "D:\anaconda3\envs\ai-chatbot\python.exe"
  "%USERPROFILE%\anaconda3\envs\ai-chatbot\python.exe"
  "%USERPROFILE%\miniconda3\envs\ai-chatbot\python.exe"
  "C:\ProgramData\anaconda3\envs\ai-chatbot\python.exe"
) do (
  if not defined PYTHON if exist "%%~C" (
    "%%~C" -c "import fastapi, uvicorn" >nul 2>&1
    if not errorlevel 1 set "PYTHON=%%~C"
  )
)

if not defined PYTHON (
  for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PYTHON (
      "%%~P" -c "import fastapi, uvicorn" >nul 2>&1
      if not errorlevel 1 set "PYTHON=%%~P"
    )
  )
)

if not defined PYTHON (
  call :log "ERROR: no Python found that can import fastapi + uvicorn"
  exit /b 4
)
call :log "python: %PYTHON%"

set "XIAOXING_PYTHON=%PYTHON%"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
rem  clear vars inherited from Electron/Node integrated terminals
rem  so that Electron really starts as a GUI app, not as plain Node
set "ELECTRON_RUN_AS_NODE="

rem ---------- start Electron ----------
cd /d "%FRONTEND%"
start "" /b "%ELECTRON%" . >> "%LOG%" 2>&1
call :log "electron start requested"
endlocal & exit /b 0

:log
>>"%LOG%" echo [%DATE% %TIME%] %~1
exit /b 0
