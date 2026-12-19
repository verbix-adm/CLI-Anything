#!/usr/bin/env bash
# Inicia o Gestão à Vista (macOS / Linux). Na primeira vez instala tudo sozinho.
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "Primeira execução: instalando (leva 1–2 minutos)…"
  python3 -m venv .venv
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt
  .venv/bin/pip install -q -e "../simpllis/agent-harness[browser]"
  .venv/bin/python -m playwright install chromium
fi
[ -f config.json ] || cp config.example.json config.json
exec .venv/bin/python -m app
