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
  "%TEMP%\sprite_studio_update.bat" --tmp "%~dp0"
)
set "DIR=%~2"
cd /d "%DIR%"

rem Sprite Studio dang chay thi cap nhat xong van chay code cu: nhac dong run.bat truoc
:checkport
netstat -ano | findstr /r /c:":7860 .*LISTENING" >nul 2>nul
if not errorlevel 1 (
  echo [Sprite Studio] Sprite Studio dang chay ^(cong 7860^).
  echo Hay DONG cua so den cua run.bat truoc, roi bam phim bat ky de tiep tuc.
  pause >nul
  goto checkport
)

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
git init -q
:update
echo [Sprite Studio] Dang lay ban moi tu GitHub...
rem Dat lai dia chi repo cho dung (thu muc co the duoc chep tu may khac)
git remote remove origin >nul 2>nul
git remote add origin "%REPO%"
git fetch origin main
if errorlevel 1 goto fail

rem Neu co file da sua tay: cat vao git stash, khong mat
git rev-parse -q --verify HEAD >nul 2>nul
if errorlevel 1 goto checkout
git branch -f sao-luu-truoc-cap-nhat HEAD >nul 2>nul
git diff --quiet HEAD >nul 2>nul
if errorlevel 1 (
  echo Co file da sua trong thu muc nay: da cat vao git stash, ban cu o nhanh sao-luu-truoc-cap-nhat.
  git stash push -q -m "sprite-studio truoc cap nhat"
)

:checkout
rem Dua thu muc ve dung ban moi nhat tren GitHub (du dang o nhanh nao, du upstream hong)
git checkout -q -f -B main origin/main
if errorlevel 1 goto fail
git branch -q --set-upstream-to=origin/main main
git log -1 --format="Ban hien tai: %%h %%s"

:deps
if exist ".venv\Scripts\python.exe" ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
echo.
echo Xong. Bam dup run.bat de mo Sprite Studio, roi bam Ctrl+F5 tren trang web.
pause
exit /b 0

:fail
echo.
echo Khong tai duoc tu GitHub. Kiem tra:
echo  - Mang co vao duoc github.com
echo  - Chay lai file nay sau khi co mang.
pause
exit /b 1
