# Re-fetches every valid-but-unranked company (Task Scheduler, monthly, first
# Sunday 1am).
#
# The twice-daily pull only refreshes ranked companies, and the weekly
# onboard job only fetches newly-discovered ones -- so a company that was
# unranked at onboarding (no engineering-titled postings yet) was never
# looked at again. 2026-11-03: GenMD started posting engineering roles but
# hadn't been refreshed since 2026-09-07, and ~7,200 other unranked
# companies were in the same 30-60-day-stale state. This job closes that
# gap: fetch them all, then re-rank so newly-qualifying companies join the
# watchlist without waiting for the next pull-new-jobs run.
#
# Same lock / keep-awake conventions as scheduled_pull_new_jobs.ps1 and
# scheduled_onboard_companies.ps1 -- see those for the history behind each.
$ProjectDir = $PSScriptRoot
$LogDir = Join-Path $ProjectDir "logs"
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }

$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$LogFile = Join-Path $LogDir ("refresh_unranked_{0}.log" -f $Stamp)
$IdsFile = Join-Path $LogDir ("refresh_unranked_ids_{0}.txt" -f $Stamp)

function Write-Log {
    param([string]$Message)
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $Message" | Add-Content $LogFile
}

# Hold the system awake for the run's duration (wake-to-run only covers the
# trigger, not the run).
Add-Type -Namespace Win32 -Name PowerState -MemberDefinition @'
[DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
public static extern uint SetThreadExecutionState(uint esFlags);
'@ -ErrorAction SilentlyContinue
$ES_CONTINUOUS = [Convert]::ToUInt32("80000000", 16)
$ES_SYSTEM_REQUIRED = [uint32]1
[Win32.PowerState]::SetThreadExecutionState($ES_CONTINUOUS -bor $ES_SYSTEM_REQUIRED) | Out-Null

# Shared lock with the other two pipeline scripts -- all three write to the
# same sqlite DB.
# A live lock means wait (up to 3h), not skip -- see scheduled_pull_new_jobs.ps1.
$LockFile = Join-Path $LogDir "pipeline.lock"
$LockWaitMinutes = 180
$LockWaitStart = Get-Date
$LoggedWait = $false
while (Test-Path $LockFile) {
    $LockPid = (Get-Content $LockFile -Raw).Trim()
    $OwnerAlive = $false
    if ($LockPid -match '^\d+$') {
        $OwnerAlive = [bool](Get-Process -Id ([int]$LockPid) -ErrorAction SilentlyContinue)
    }
    if (-not $OwnerAlive) {
        Write-Log "found a stale lock (pid $LockPid not running) -- reclaiming it"
        break
    }
    if (((Get-Date) - $LockWaitStart).TotalMinutes -ge $LockWaitMinutes) {
        Write-Log "another pipeline run (pid $LockPid) still holds the lock after $LockWaitMinutes min -- giving up"
        exit 0
    }
    if (-not $LoggedWait) {
        Write-Log "another pipeline run (pid $LockPid) is in progress -- waiting up to $LockWaitMinutes min for it"
        $LoggedWait = $true
    }
    Start-Sleep -Seconds 60
}
if ($LoggedWait) { Write-Log "lock free after $([int]((Get-Date) - $LockWaitStart).TotalMinutes) min -- starting" }
$PID.ToString() | Set-Content $LockFile

try {
    Set-Location $ProjectDir

    Write-Log "--- step 1: collect unranked, valid company ids ---"
    $IdsScript = @"
from tracker.models import Company
ids = list(Company.objects.filter(preference_rank__isnull=True, is_invalid=False).values_list('id', flat=True))
print(len(ids), 'unranked companies to refresh')
with open(r'$IdsFile', 'w') as f:
    f.write(chr(10).join(str(i) for i in ids))
"@
    & python manage.py shell -c $IdsScript *>> $LogFile

    if ((Test-Path $IdsFile) -and (Get-Item $IdsFile).Length -gt 0) {
        Write-Log "--- step 2: fetch postings for unranked companies ---"
        & python manage.py fetch_postings --company-ids-file $IdsFile *>> $LogFile
        $FetchExitCode = $LASTEXITCODE
        Write-Log "fetch_postings (unranked) exited $FetchExitCode"

        Write-Log "--- step 3: rank newly-qualifying companies (never overwrites an existing rank) ---"
        & python manage.py rank_preferred_companies *>> $LogFile
        Write-Log "rank_preferred_companies exited $LASTEXITCODE"
    } else {
        Write-Log "no unranked companies to refresh -- skipping"
    }

    if (Test-Path $IdsFile) { Remove-Item $IdsFile -Force }
} finally {
    Remove-Item $LockFile -Force -ErrorAction SilentlyContinue
}

# Keep only the 12 most recent logs (a year of monthly runs)
Get-ChildItem $LogDir -Filter "refresh_unranked_*.log" | Sort-Object LastWriteTime -Descending | Select-Object -Skip 12 | Remove-Item -Force
