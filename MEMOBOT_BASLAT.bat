@echo off
setlocal EnableExtensions
rem ======================================================================
rem  MEMOBOT BASLATICI  -  cift tikla:
rem    1) Python ve klasor kontrolu   2) zaten calisiyor mu
rem    3) gereklilikler (requirements.txt degistiyse kurar)
rem    4) testler (basarisizsa sorar; 60 sn cevap yoksa BASLATMAZ)
rem    5) botu baslatir, tarayicida komuta merkezini acar;
rem       bot beklenmedik sekilde durursa 30 sn sonra yeniden baslatir.
rem  Hizli baslatma (testsiz):  MEMOBOT_BASLAT.bat hizli
rem  Durdurma: bu pencerede Ctrl+C  veya  MEMOBOT_DURDUR.bat (cift tikla)
rem  Bu dosya tradebot klasorunun icinde durmali.
rem ======================================================================
title Memobot
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PORT=8787"
set "ADRES=http://127.0.0.1:%PORT%/#/komuta"

echo ==========================================================
echo   MEMOBOT BASLATICI   (Binance Demo - LIVE kilitli)
echo ==========================================================

if not exist "data_agent\main.py" (
  echo [HATA] Bu dosya tradebot klasorunun icinde olmali.
  echo        Ornek: D:\memobot_tam_2026-11-28_portfoy\tradebot\MEMOBOT_BASLAT.bat
  pause
  exit /b 1
)
if not exist "config.yaml" (
  echo [HATA] config.yaml bulunamadi.
  pause
  exit /b 1
)
if not exist "data" mkdir "data"

rem ---------------------------------------------------------------- 1) Python
set "PY=python"
rem botun kendi ortami (.venv) varsa onu kullan
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not exist ".venv\Scripts\python.exe" %PY% --version >nul 2>&1 || set "PY=py -3"
%PY% --version >nul 2>&1
if errorlevel 1 (
  echo [HATA] Python bulunamadi. python.org adresinden kurup "Add to PATH" secenegini isaretle.
  pause
  exit /b 1
)
for /f "delims=" %%v in ('%PY% --version 2^>^&1') do echo [1/5] %%v bulundu.

rem ---------------------------------------------------------------- 2) zaten calisiyor mu
:portkontrol
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue) { exit 1 } else { exit 0 }"
if not errorlevel 1 goto portbos
echo [UYARI] %PORT% portu kullaniliyor: Memobot zaten calisiyor olabilir.
powershell -NoProfile -Command "$c=Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; $p=Get-CimInstance Win32_Process -Filter ('ProcessId='+$c.OwningProcess); Write-Host ('        Surec: PID '+$p.ProcessId+' ('+$p.Name+')')"
echo.
echo   D = calisan kopyayi DURDUR ve yeniden baslat
echo   A = sadece komuta merkezini AC (bot calismaya devam eder)
echo   I = IPTAL
choice /c DAI /t 60 /d A /m "Secimin (60 sn icinde cevap yoksa: A)"
if errorlevel 3 exit /b 0
if errorlevel 2 (
  start "" "%ADRES%"
  exit /b 0
)
powershell -NoProfile -ExecutionPolicy Bypass -File "tools\memobot_durdur.ps1" -Port %PORT%
if errorlevel 2 (
  echo [HATA] Calisan kopya durdurulamadi; ikinci kopya baslatilmadi.
  pause
  exit /b 1
)
powershell -NoProfile -Command "Start-Sleep -Seconds 3"
goto portkontrol
:portbos
echo [2/5] Calisan baska kopya yok.

rem ---------------------------------------------------------------- 3) gereklilikler
fc /b "requirements.txt" "data\.requirements_kurulu.txt" >nul 2>&1
if errorlevel 1 (
  echo [3/5] Gereklilikler kuruluyor / guncelleniyor...
  %PY% -m pip install --disable-pip-version-check -q -r requirements.txt
  if errorlevel 1 (
    echo [HATA] Gereklilikler kurulamadi. Internet baglantisini kontrol edip tekrar dene.
    pause
    exit /b 1
  )
  copy /y "requirements.txt" "data\.requirements_kurulu.txt" >nul
) else (
  echo [3/5] Gereklilikler guncel.
)

rem ---------------------------------------------------------------- 4) testler
if /i "%~1"=="hizli" (
  echo [4/5] Testler atlandi ^(hizli baslatma^).
  goto baslat
)
echo [4/5] Testler calisiyor ^(birkac dakika surebilir^)...
%PY% -m pytest -q -p no:cacheprovider > "data\son_test_sonucu.txt" 2>&1
set "TESTRC=%errorlevel%"
powershell -NoProfile -Command "Get-Content -Encoding UTF8 'data\son_test_sonucu.txt' -Tail 1"
if not "%TESTRC%"=="0" (
  echo.
  echo [UYARI] Testler BASARISIZ. Ayrinti: data\son_test_sonucu.txt
  echo         Bu dosyayi Claude'a gonderebilirsin.
  choice /c EH /t 60 /d H /m "Yine de baslatilsin mi (60 sn icinde cevap yoksa: Hayir)"
  if errorlevel 2 exit /b 1
)
>>"data\baslatici.log" echo %date% %time% testler: kod %TESTRC%

rem ---------------------------------------------------------------- 5) baslat (+ beklenmedik durmada yeniden)
:baslat
set "ILK=1"
:calistir
echo [5/5] Memobot baslatiliyor...  Komuta merkezi: %ADRES%
echo       Durdurmak icin bu pencerede Ctrl+C.
>>"data\baslatici.log" echo %date% %time% bot baslatildi
if "%ILK%"=="1" start "" /b powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 20; Start-Process '%ADRES%'"
set "ILK=0"
if exist "data\durdur.flag" del /q "data\durdur.flag"
%PY% -m data_agent.main --config config.yaml
set "BOTRC=%errorlevel%"
>>"data\baslatici.log" echo %date% %time% bot durdu: kod %BOTRC%
if exist "data\durdur.flag" (
  del /q "data\durdur.flag"
  echo Bot MEMOBOT_DURDUR ile durduruldu. Yeniden baslatilmayacak.
  pause
  exit /b 0
)
rem 0 = duzgun kapandi; -1073741510 / 3221225786 = Ctrl+C ile kapatildi  -> yeniden baslatma yok
if "%BOTRC%"=="0" goto durdu
if "%BOTRC%"=="-1073741510" goto durdu
if "%BOTRC%"=="3221225786" goto durdu
echo.
echo [UYARI] Bot beklenmedik sekilde durdu ^(kod %BOTRC%^).
choice /c YK /t 30 /d Y /m "Y = yeniden baslat, K = kapat (30 sn icinde cevap yoksa: Y)"
if errorlevel 2 exit /b 0
goto calistir
:durdu
echo Bot kapandi. Yeniden baslatilmayacak.
pause
exit /b 0
