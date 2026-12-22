param(
    [switch]$EnableProduction
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = (Get-Command python.exe -ErrorAction Stop).Source
$pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonw)) { $pythonw = $python }

$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$folder = '\DailyBriefingV2\'

if ($EnableProduction) {
    $proof = Join-Path $root 'state\acceptance.json'
    if (-not (Test-Path -LiteralPath $proof)) { throw 'real_acceptance_evidence_required' }
    $a = Get-Content -LiteralPath $proof -Raw -Encoding utf8 | ConvertFrom-Json
    if (-not ($a.full_issue_generated -and $a.all_inboxes_verified)) {
        throw 'full_issue_and_all_inboxes_must_pass_first'
    }
}

$action = New-ScheduledTaskAction `
    -Execute $pythonw `
    -Argument ('"' + (Join-Path $root 'run.py') + '" tick') `
    -WorkingDirectory $root

$trigger = New-ScheduledTaskTrigger -Daily -At '06:40'
$trigger.Repetition = (
    New-ScheduledTaskTrigger -Once -At '06:40' `
        -RepetitionInterval (New-TimeSpan -Minutes 5) `
        -RepetitionDuration (New-TimeSpan -Minutes 200)
).Repetition

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15)

Register-ScheduledTask `
    -TaskPath $folder `
    -TaskName 'DailyBriefing-Pipeline' `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description 'Daily Briefing v5.0 low-cost pipeline (06:40 production, 07:30 delivery, retry until 10:00).' `
    -Force | Out-Null



Get-ScheduledTask -TaskPath $folder |
    Select-Object TaskName, State, @{n='RunLevel';e={$_.Principal.RunLevel}}, @{n='User';e={$_.Principal.UserId}} |
    Format-Table -AutoSize
