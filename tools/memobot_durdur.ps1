# Memobot'u durdurur (MEMOBOT_DURDUR.bat ve MEMOBOT_BASLAT.bat kullanir).
# 1) Temiz kapatma: data\.durdur_token ile POST /api/control/shutdown (Ctrl+C ile ayni yol).
# 2) 45 sn icinde kapanmazsa yalnizca 8787 portunu dinleyen PYTHON surecini (ve alt sureclerini) zorla kapatir.
# Acik pozisyonlar ve Binance'teki stop / hedef emirleri KAPATILMAZ, iptal EDILMEZ.
# data\durdur.flag yazilir: baslatici penceresi botu yeniden baslatmaz.
param([int]$Port = 8787, [int]$Wait = 45)
$ErrorActionPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot
$data = Join-Path $root 'data'
New-Item -ItemType Directory -Force -Path $data | Out-Null

function Get-Owner {
    $c = Get-NetTCPConnection -LocalPort $Port -State Listen | Select-Object -First 1
    if ($null -eq $c) { return $null }
    return Get-CimInstance Win32_Process -Filter ("ProcessId=" + $c.OwningProcess)
}

$p = Get-Owner
if ($null -eq $p) {
    Write-Host "[BILGI] $Port portunda calisan Memobot yok."
    exit 0
}
Write-Host ("[BILGI] $Port portunu kullanan surec: PID " + $p.ProcessId + " (" + $p.Name + ")")
if ($p.Name -notmatch '^(python|pythonw|py)(\d|\.)*\.exe$') {
    Write-Host "[HATA] Bu surec Python degil; Memobot olmayabilir. Dokunulmadi."
    Write-Host ("       Komut satiri: " + $p.CommandLine)
    exit 2
}
Set-Content -Path (Join-Path $data 'durdur.flag') -Value (Get-Date -Format s) -Encoding ascii

$tokFile = Join-Path $data '.durdur_token'
$asked = $false
if (Test-Path $tokFile) {
    $tok = (Get-Content -Raw -Path $tokFile).Trim()
    try {
        $body = @{ token = $tok } | ConvertTo-Json -Compress
        Invoke-RestMethod -Method Post -Uri ("http://127.0.0.1:$Port/api/control/shutdown") -TimeoutSec 10 `
            -Headers @{ 'X-Memobot' = '1' } -ContentType 'application/json' -Body $body | Out-Null
        $asked = $true
        Write-Host "[1/2] Temiz kapatma istendi; Memobot kayitlarini kapatiyor..."
    } catch {
        Write-Host "[1/2] Temiz kapatma istegi kabul edilmedi (eski surum olabilir)."
    }
} else {
    Write-Host "[1/2] Durdurma anahtari yok (bu yamadan onceki surum calisiyor)."
}

if ($asked) {
    for ($i = 0; $i -lt $Wait; $i++) {
        Start-Sleep -Seconds 1
        if ($null -eq (Get-Process -Id $p.ProcessId)) { break }
    }
}
if ($null -eq (Get-Process -Id $p.ProcessId)) {
    Write-Host "[2/2] Memobot kapandi."
    exit 0
}
Write-Host ("[2/2] Kapanmadi; PID " + $p.ProcessId + " ve alt surecleri zorla kapatiliyor...")
& taskkill.exe /PID $p.ProcessId /T /F | Out-Null
Start-Sleep -Seconds 2
if ($null -eq (Get-Owner)) {
    Write-Host "      Memobot kapandi (zorla). Bir sonraki baslatmada kayitlar Binance ile yeniden eslenir."
    exit 0
}
Write-Host "[HATA] Port hala kullaniliyor. Gorev Yoneticisi > Ayrintilar > python.exe surecini kapat."
exit 3
