@echo off
setlocal
rem ============================================================
rem  Sprite Studio - cai moi hoac cap nhat tu GitHub
rem  - Thu muc chua co ma nguon (chi co file nay): tai ve tu dau
rem  - Thu muc da co: lay ban moi nhat
rem  Dong cua so run.bat (neu dang chay) truoc khi chay file nay.
rem ============================================================
set "REPO=https://github.com/trluc-tieu/sprite-studio.git"

rem Chay ban sao trong %TEMP% de file nay co the bi ghi de an toan khi cap nhat
if /i not "%~1"=="--tmp" (
  copy /y "%~f0" "%TEMP%\sprite_studio_update.bat" >nul
  call "%TEMP%\sprite_studio_update.bat" --tmp "%~dp0"
  exit /b
)
set "DIR=%~2"
cd /d "%DIR%"

where git >nul 2>nul
if errorlevel 1 (
  echo [Sprite Studio] May chua co Git. Dang thu cai bang winget...
  winget install --id Git.Git -e --source winget --accept-package-agreements --accept-source-agreements
  echo.
  echo Neu cai xong, dong cua so nay va chay lai update.bat.
  echo Neu khong cai duoc, tai Git tai https://git-scm.com/download/win
  pause
  exit /b 1
)

if exist ".git" goto update

echo [Sprite Studio] Tai ma nguon lan dau vao: %DIR%
echo Repo la private: neu hien cua so dang nhap GitHub, hay dang nhap tai khoan co quyen xem repo.
git init -q
git remote add origin "%REPO%" 2>nul
git fetch origin main
if errorlevel 1 goto fail
git checkout -q -f -B main origin/main
if errorlevel 1 goto fail
git branch -q --set-upstream-to=origin/main main
goto deps

:update
echo [Sprite Studio] Dang lay ban moi tu GitHub...
git pull --ff-only
if errorlevel 1 (
  echo Khong cap nhat duoc. Neu ban da sua file trong thu muc nay, sao luu roi chay: git stash
  pause
  exit /b 1
)

:deps
if exist ".venv\Scripts\python.exe" ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
echo.
echo Xong. Bam dup run.bat de mo Sprite Studio (lan dau se tu cai Python packages).
pause
exit /b 0

:fail
echo.
echo Khong tai duoc tu GitHub. Kiem tra:
echo  - Da dang nhap GitHub dung tai khoan co quyen xem repo trluc-tieu/sprite-studio
echo  - Mang co vao duoc github.com
echo Xoa thu muc .git vua tao roi chay lai neu can.
pause
exit /b 1
