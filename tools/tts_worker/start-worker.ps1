param([string]$Root = 'E:\TTS')

$ErrorActionPreference = 'Stop'
$Root = [IO.Path]::GetFullPath($Root)
$Base = Join-Path $Root 'worker'
$env:GETMEDIA_TTS_ROOT = $Root
$env:TEMP = Join-Path $Root 'work\temp'
$env:TMP = $env:TEMP
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
Set-Location -LiteralPath $Base
$ErrorActionPreference = 'Continue'
& (Join-Path $Root 'applio\env\python.exe') -B -u -m tts_worker.daemon --env-file (Join-Path $Base 'worker.env') 2>&1 |
    Out-File -FilePath (Join-Path $Base 'worker.log') -Append -Encoding utf8
exit $LASTEXITCODE
