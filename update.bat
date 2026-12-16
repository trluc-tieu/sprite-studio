@echo off
rem Sprite Studio - lay ban moi nhat tu GitHub. Dong cua so run.bat (neu dang chay) truoc khi chay file nay.
cd /d "%~dp0"
where git >nul 2>nul || (echo Can cai Git: https://git-scm.com/download/win & pause & exit /b 1)
echo [Sprite Studio] Dang lay ban moi tu GitHub...
git pull --ff-only
if errorlevel 1 (
  echo Khong cap nhat duoc. Neu ban da sua file trong thu muc nay, hay sao luu roi chay: git stash
  pause
  exit /b 1
)
if exist ".venv\Scripts\python.exe" ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
echo Xong. Bam dup run.bat de mo Sprite Studio.
pause
