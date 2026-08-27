param(
    [Parameter(Mandatory = $true)]
    [string]$ProjectPath,
    [string]$DailyAt = "07:30",
    [string]$TaskName = "Zotero Radar Daily"
)

$resolvedProject = (Resolve-Path -LiteralPath $ProjectPath).Path
$configPath = Join-Path $resolvedProject "config.yaml"
if (-not (Test-Path -LiteralPath $configPath)) {
    throw "config.yaml does not exist in $resolvedProject"
}

$uvCommand = (Get-Command uv -ErrorAction Stop).Source
$arguments = "run zotero-radar --config `"$configPath`" run"
$action = New-ScheduledTaskAction -Execute $uvCommand -Argument $arguments -WorkingDirectory $resolvedProject
$trigger = New-ScheduledTaskTrigger -Daily -At $DailyAt
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Write-Host "Created task '$TaskName'. It runs daily at $DailyAt when the current user is signed in."
