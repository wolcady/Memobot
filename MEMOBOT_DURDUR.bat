@echo off
rem MEMOBOT DURDUR - cift tikla. Once temiz kapatma ister (Ctrl+C ile ayni), 45 sn icinde
rem kapanmazsa yalnizca 8787 portundaki Python surecini zorla kapatir.
rem Acik pozisyonlar ve Binance'teki stop / hedef emirleri kapatilmaz, iptal edilmez.
title Memobot durdur
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "tools\memobot_durdur.ps1" -Port 8787
pause
