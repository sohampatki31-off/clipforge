#!/usr/bin/env bash
# Starts Shorts Uploader on Mac/Linux:  ./run.sh   then open http://localhost:8900
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/python -m pip install -q -r requirements.txt
exec .venv/bin/python server.py
