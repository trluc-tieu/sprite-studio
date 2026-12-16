#!/usr/bin/env bash
cd "$(dirname "$0")"
git pull --ff-only && { [ -x .venv/bin/python ] && .venv/bin/python -m pip install -q -r requirements.txt; echo "Xong. Chạy ./run.sh"; }
