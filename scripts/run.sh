#!/bin/zsh
# Wrapper launchd calls. Keeps a rolling log.
set -e
HERE="${0:A:h}/.."
cd "$HERE"
mkdir -p logs
exec ".venv/bin/python" run.py "$@" >> "logs/run.log" 2>&1
