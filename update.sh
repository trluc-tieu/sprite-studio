#!/usr/bin/env bash
# Cai moi hoac cap nhat tu GitHub, chiu duoc thu muc chep tu may khac / upstream hong.
set -e
REPO=https://github.com/trluc-tieu/sprite-studio.git
cd "$(dirname "$0")"
[ -d .git ] || git init -q
git remote remove origin 2>/dev/null || true
git remote add origin "$REPO"
git fetch origin main
if git rev-parse -q --verify HEAD >/dev/null; then
  git branch -f sao-luu-truoc-cap-nhat HEAD
  git diff --quiet HEAD || { echo "Co file da sua: cat vao git stash"; git stash push -q -m "sprite-studio truoc cap nhat"; }
fi
git checkout -q -f -B main origin/main
git branch -q --set-upstream-to=origin/main main
git log -1 --format='Ban hien tai: %h %s'
if [ -x .venv/bin/python ]; then .venv/bin/python -m pip install -q -r requirements.txt; fi
echo "Xong. Chay ./run.sh"
