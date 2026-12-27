# Fixed COM calls only. No credentials are stored or requested.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$req = $env:GIOMETRY_REQUEST | ConvertFrom-Json
$service = New-Object -ComObject Schedule.Service
$service.Connect()
$folder = $service.GetFolder('\')
$name = $req.task
$user = [Security.Principal.WindowsIdentity]::GetCurrent()
$owner = $req.owner + ' ' + $user.User.Value
$task = $null
try {
    $task = $folder.GetTask($name)
} catch {
    if ($_.Exception.HResult -ne -2147024894) { throw }
}
if ($task -and $task.Definition.RegistrationInfo.Description -ne $owner) {
    @{error='task ownership mismatch'} | ConvertTo-Json -Compress
    return
}
if ($req.action -eq 'register') {
    if ($task) {
        @{error='task already exists'} | ConvertTo-Json -Compress
        return
    }
    $d = $service.NewTask(0)
    $d.RegistrationInfo.Description = $owner
    $d.Principal.UserId = $user.Name
    $d.Principal.LogonType = 3 # TASK_LOGON_INTERACTIVE_TOKEN
    $d.Principal.RunLevel = 0
    $d.Settings.StartWhenAvailable = $true
    $d.Settings.DisallowStartIfOnBatteries = $false
    $d.Settings.StopIfGoingOnBatteries = $false
    $d.Settings.MultipleInstances = 2 # Ignore overlapping starts
    $d.Settings.ExecutionTimeLimit = 'PT24H'
    $d.Settings.Hidden = $true
    if ($req.poll) {
        # Run on minute boundaries. The ledger decides when a new job may start.
        $trigger = $d.Triggers.Create(1)
        $trigger.StartBoundary = (Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:00')
        $trigger.Repetition.Interval = 'PT1M'
    } elseif ($req.day) {
        $trigger = $d.Triggers.Create(1)
        $trigger.StartBoundary = $req.day + 'T' + $req.at + ':00'
        $trigger.EndBoundary = $req.day + 'T23:59:59'
    } else {
        $trigger = $d.Triggers.Create(2)
        $trigger.DaysInterval = 1
        $trigger.StartBoundary = (Get-Date).ToString('yyyy-MM-dd') + 'T' + $req.at + ':00'
    }
    $action = $d.Actions.Create(0)
    $action.Path = $req.interpreter
    $action.Arguments = $req.arguments
    $action.WorkingDirectory = $req.cwd
    # TASK_CREATE is atomic and never overwrites another task.
    $task = $folder.RegisterTaskDefinition($name, $d, 2, $user.Name, $null, 3)
} elseif ($req.action -eq 'remove' -and $task) {
    $folder.DeleteTask($name, 0)
    $task = $null
}
$next = $null
if ($task -and $task.Enabled -and $task.NextRunTime.Year -gt 2000) {
    $next = $task.NextRunTime.ToString('s')
}
@{registered=($null -ne $task); task=$name; next=$next} | ConvertTo-Json -Compress
