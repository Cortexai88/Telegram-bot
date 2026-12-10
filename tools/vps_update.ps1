# Run on the VPS through tools/vps.sh: downloads the latest AutoPips release and restarts the app with it.
# Usage (cloud): tools/vps.sh "$(cat tools/vps_update.ps1)" 300
$p = Get-Process | ? { $_.Path -like "*FxSignalBot*.exe" } | Select-Object -First 1
if (-not $p) { "AutoPips not running"; exit 1 }
$exe = $p.Path; $dir = Split-Path $exe
$url = 'https://github.com/Cortexai88/Telegram-bot/releases/latest/download/FxSignalBot.exe'
[Net.ServicePointManager]::SecurityProtocol = 'Tls12'
Invoke-WebRequest $url -OutFile "$exe.new" -UseBasicParsing
$size = (Get-Item "$exe.new").Length
if ($size -lt 5MB) { "download too small ($size)"; Remove-Item "$exe.new"; exit 1 }
$bat = Join-Path $dir 'remote_update.bat'
@"
@echo off
ping -n 4 127.0.0.1 >nul
taskkill /F /T /IM "$(Split-Path $exe -Leaf)" >nul 2>&1
ping -n 4 127.0.0.1 >nul
taskkill /F /T /IM "$(Split-Path $exe -Leaf)" >nul 2>&1
ping -n 3 127.0.0.1 >nul
move /y "$exe.new" "$exe" >> "$dir\update.log" 2>&1
set PYINSTALLER_RESET_ENVIRONMENT=1
start "" "$exe"
del "%~f0"
"@ | Set-Content -Encoding ASCII $bat
Start-Process cmd -ArgumentList '/c', "`"$bat`"" -WindowStyle Hidden
"downloaded $size bytes, app restarting in ~10s"
