@echo off
rem Sprite Studio - chay tren Windows. Lan dau se tu tao moi truong Python va cai thu vien.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [Sprite Studio] Tao moi truong Python lan dau...
  where py >nul 2>nul && (py -3 -m venv .venv) || (python -m venv .venv)
  if not exist ".venv\Scripts\python.exe" (
    echo Khong tim thay Python 3. Cai Python 3.11+ tu https://www.python.org/downloads/ roi chay lai.
    pause
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m pip install -q --upgrade pip
)
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
start "" http://127.0.0.1:7860
".venv\Scripts\python.exe" -m app.main %*
