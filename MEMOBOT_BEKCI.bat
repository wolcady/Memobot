@echo off
setlocal EnableExtensions
rem ======================================================================
rem  MEMOBOT BEKCI  -  botu baslatir ve gozetir (MEMOBOT_BASLAT.bat yerine):
rem    * bot cokerse yeniden baslatir (5 sn ... 5 dk artan bekleme)
rem    * Pano'daki "Guncelle ve yeniden baslat" (veya otomatik guncelleme) gelince
rem      GitHub'dan ceker (yalnizca ileri sarma), gerekirse pip, yeniden baslatir
rem    * yeni surum saglikli acilmazsa bir onceki surume geri doner
rem  Durdurma: MEMOBOT_DURDUR.bat (bekci de kapanir) veya bu pencerede Ctrl+C.
rem  Windows acilisinda otomatik baslatma: MEMOBOT_OTOBASLAT_KUR.bat
rem ======================================================================
title Memobot (bekci)
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
if not exist "data" mkdir "data"
set "PY=python"
rem botun kendi ortami (.venv) varsa onu kullan
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not exist ".venv\Scripts\python.exe" %PY% --version >nul 2>&1 || set "PY=py -3"
%PY% --version >nul 2>&1
if errorlevel 1 (
  echo [HATA] Python bulunamadi.
  pause
  exit /b 1
)
git --version >nul 2>&1
if errorlevel 1 echo [UYARI] git bulunamadi: bot calisir ama uzaktan guncelleme yapilamaz.
if /i not "%~1"=="gizli" start "" /b powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 40; Start-Process 'http://127.0.0.1:8787/#/komuta'"
%PY% -m tools.bekci
set "RC=%errorlevel%"
if /i "%~1"=="gizli" exit /b %RC%
echo.
echo Bekci kapandi (kod %RC%). Ayrinti: data\bekci.log
pause
