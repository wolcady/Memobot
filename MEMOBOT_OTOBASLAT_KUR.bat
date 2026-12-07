@echo off
rem Windows'a giris yapildiginda Memobot bekcisi kendiliginden (kucultulmus pencerede) baslar.
rem Yonetici yetkisi GEREKMEZ: kullanicinin Baslangic klasorune bir kisayol eklenir.
rem Kaldirmak icin: MEMOBOT_OTOBASLAT_KALDIR.bat
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Startup')+'\Memobot.lnk');" ^
  "$s.TargetPath='%~dp0MEMOBOT_BEKCI.bat'; $s.Arguments='gizli'; $s.WorkingDirectory='%~dp0'; $s.WindowStyle=7;" ^
  "$s.Description='Memobot bekci (otomatik baslatma)'; $s.Save(); Write-Host ('Kuruldu: '+$s.FullName)"
echo.
echo Bilgisayar acilip Windows'a giris yapildiginda Memobot kendiliginden baslayacak.
pause
