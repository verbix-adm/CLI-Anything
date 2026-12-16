@echo off
REM Inicia o Gestão à Vista (Windows). Na primeira vez instala tudo sozinho.
cd /d "%~dp0"
if not exist .venv (
  echo Primeira execucao: instalando, leva 1-2 minutos...
  py -3 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install -q --upgrade pip
  .venv\Scripts\pip install -q -r requirements.txt
  .venv\Scripts\pip install -q -e "..\simpllis\agent-harness[browser]"
  .venv\Scripts\python -m playwright install chromium
)
if not exist config.json copy config.example.json config.json
.venv\Scripts\python -m app
pause
