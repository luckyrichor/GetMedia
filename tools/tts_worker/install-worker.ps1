param(
    [string]$Root = 'E:\TTS',
    [switch]$Remove,
    [switch]$Replace
)

$ErrorActionPreference = 'Stop'
$Name = 'GetMedia-TTS-Worker'
$Root = [IO.Path]::GetFullPath($Root)
$Base = Join-Path $Root 'worker'
$Python = Join-Path $Root 'applio\env\python.exe'
$Config = Join-Path $Base 'worker.env'

function Stop-InstalledWorker {
    $scheduled = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if ($scheduled -and $scheduled.State -eq 'Running') {
        Stop-ScheduledTask -TaskName $Name
    }
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        $active = Get-CimInstance Win32_Process | Where-Object {
            $_.ExecutablePath -ieq $Python -and $_.CommandLine -like '*-m tts_worker.daemon*'
        }
        if (-not $active) { return }
        if ($attempt -eq 10) {
            $active | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        }
        Start-Sleep -Milliseconds 250
    }
    throw 'GetMedia TTS Worker did not stop'
}

if ($Remove) {
    Stop-InstalledWorker
    if (Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $Name -Confirm:$false
    }
    return
}

if ($Replace) { Stop-InstalledWorker }
$Action = New-ScheduledTaskAction -Execute $Python -WorkingDirectory $Base `
    -Argument ('-B -u -X utf8 -m tts_worker.daemon --env-file "{0}"' -f $Config)
$Principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType S4U -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $Name -Action $Action -Trigger (New-ScheduledTaskTrigger -AtStartup) `
    -Principal $Principal -Settings $Settings -Force:$Replace | Out-Null
Start-ScheduledTask -TaskName $Name
