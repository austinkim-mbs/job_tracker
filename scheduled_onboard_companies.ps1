# Runs the onboard-companies pipeline unattended (Task Scheduler, weekly Saturday 4am).
#
# Calls the underlying management commands directly instead of going through
# a headless `claude -p` session -- same rationale as scheduled_pull_new_jobs.ps1:
# the Wayback CDX crawl step routinely exceeds the Claude Code Bash tool's
# ~10min timeout, and a headless session isn't guaranteed to be able to wait
# it out (it worked once by luck on 2026-09-19, failed outright for the
# pull-new-jobs pipeline on 2026-09-18). This pipeline is a fully
# deterministic sequence for the routine case -- no judgment calls -- so it
# doesn't need an LLM in the loop.
$ProjectDir = $PSScriptRoot
$LogDir = Join-Path $ProjectDir "logs"
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }

$LogFile = Join-Path $LogDir ("onboard_companies_{0}.log" -f (Get-Date -Format "yyyyMMdd_HHmmss"))
$IdsFile = Join-Path $LogDir ("onboard_companies_new_ids_{0}.txt" -f (Get-Date -Format "yyyyMMdd_HHmmss"))

function Write-Log {
    param([string]$Message)
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $Message" | Add-Content $LogFile
}

# Prevent the system from re-sleeping mid-run. 2026-09-26: this exact task's
# Saturday 4am run launched fine but was killed ~33min in while still
# crawling (Task Scheduler result 267014 = SCHED_S_TASK_TERMINATED) --
# "wake the computer to run this task" only wakes it for the trigger, it
# doesn't hold the system awake for the run's duration, so an idle-sleep
# timer can still fire and kill an in-progress task, and this pipeline's
# Wayback crawl step alone can run 45-60min. This process explicitly
# requests ES_SYSTEM_REQUIRED so Windows won't idle-sleep while it's alive;
# released automatically when the process exits.
Add-Type -Namespace Win32 -Name PowerState -MemberDefinition @'
[DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
public static extern uint SetThreadExecutionState(uint esFlags);
'@ -ErrorAction SilentlyContinue
$ES_CONTINUOUS = [Convert]::ToUInt32("80000000", 16)
$ES_SYSTEM_REQUIRED = [uint32]1
[Win32.PowerState]::SetThreadExecutionState($ES_CONTINUOUS -bor $ES_SYSTEM_REQUIRED) | Out-Null

# Skip if a run already succeeded recently. 2026-09-25: this task's Saturday
# 4am trigger now retries every 5min for 30min (trigger repetition) to
# survive Windows waking the PC then re-sleeping ~2min later before the task
# can launch (recurring wake-race, seen on scheduled_pull_new_jobs.ps1's 7am
# trigger 2026-09-19/23/25) -- without this check, a retry firing after an
# earlier attempt already finished would kick off a whole redundant Wayback
# crawl (can take up to an hour) instead of a no-op.
$RecentCutoff = (Get-Date).AddHours(-2)
$RecentSuccess = Get-ChildItem $LogDir -Filter "onboard_companies_*.log" |
    Where-Object { $_.LastWriteTime -ge $RecentCutoff } |
    Where-Object { (Get-Content $_.FullName -Raw) -match 'next step reminder' } |
    Select-Object -First 1
if ($RecentSuccess) {
    Write-Log "a run already completed successfully within the last 2 hours ($($RecentSuccess.Name)) -- skipping this retry"
    exit 0
}

# Shared lock (with scheduled_pull_new_jobs.ps1 too -- both write to the
# same sqlite DB). 2026-09-23: Task Scheduler silently retried a missed
# wake-triggered pull-new-jobs run well after its scheduled slot, colliding
# with a manual catch-up run -- two concurrent writers hit a sqlite lock and
# one instance's fetch failed. A stale lock (owner process no longer
# running) is reclaimed automatically so a crashed run can't wedge future
# runs forever.
#
# 2026-11-29: a live lock now means wait (up to 3h), not skip -- see
# scheduled_pull_new_jobs.ps1.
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

    Write-Log "--- baseline: max Company id before this run ---"
    $BaselineFile = Join-Path $LogDir ("onboard_companies_baseline_{0}.txt" -f (Get-Date -Format "yyyyMMdd_HHmmss"))
    $BaselineScript = @"
from django.db.models import Max
from tracker.models import Company
with open(r'$BaselineFile', 'w') as f:
    f.write(str(Company.objects.aggregate(m=Max('id'))['m'] or 0))
"@
    & python manage.py shell -c $BaselineScript *>> $LogFile
    $BaselineId = (Get-Content $BaselineFile -Raw).Trim()
    Remove-Item $BaselineFile -Force
    Write-Log "baseline max id: $BaselineId"

    Write-Log "--- step 1: Wayback CDX crawl (job_crawler.py, all targets, default rate) ---"
    & python job_crawler.py *>> $LogFile
    Write-Log "job_crawler.py exited $LASTEXITCODE"

    Write-Log "--- step 2: import_companies ---"
    & python manage.py import_companies *>> $LogFile
    Write-Log "import_companies exited $LASTEXITCODE"

    Write-Log "--- step 3: discover_consider_board (Lightspeed default) ---"
    & python manage.py discover_consider_board *>> $LogFile
    $ConsiderExitCode = $LASTEXITCODE
    if ($ConsiderExitCode -ne 0) {
        # The command now retries transient DNS/connection failures itself for
        # ~8min (2026-11-09) -- this outer retry is a last resort, so wait longer.
        Write-Log "discover_consider_board exited $ConsiderExitCode -- retrying once after 5min (seen as a transient DNS failure before)"
        Start-Sleep -Seconds 300
        & python manage.py discover_consider_board *>> $LogFile
        $ConsiderExitCode = $LASTEXITCODE
    }
    Write-Log "discover_consider_board final exit code: $ConsiderExitCode"

    Write-Log "--- step 5: scoped fetch for newly-onboarded companies only (ids > $BaselineId) ---"
    $NewIdsScript = @"
from tracker.models import Company
ids = list(Company.objects.filter(id__gt=$BaselineId).values_list('id', flat=True))
print(len(ids), 'new companies since baseline')
with open(r'$IdsFile', 'w') as f:
    f.write(chr(10).join(str(i) for i in ids))
"@
    & python manage.py shell -c $NewIdsScript *>> $LogFile

    if ((Test-Path $IdsFile) -and (Get-Item $IdsFile).Length -gt 0) {
        & python manage.py fetch_postings --company-ids-file $IdsFile *>> $LogFile
        Write-Log "fetch_postings (scoped) exited $LASTEXITCODE"
    } else {
        Write-Log "no new companies to fetch -- skipping step 5"
    }

    Write-Log "--- next step reminder ---"
    Write-Log "New companies only enter the watchlist once ranked -- rank_preferred_companies runs automatically as part of the twice-daily pull-new-jobs job, so newly-qualifying companies will pick up a rank on the next 7am/2pm run."

    if (Test-Path $IdsFile) { Remove-Item $IdsFile -Force }
} finally {
    Remove-Item $LockFile -Force -ErrorAction SilentlyContinue
}

# Keep only the 20 most recent logs
Get-ChildItem $LogDir -Filter "onboard_companies_*.log" | Sort-Object LastWriteTime -Descending | Select-Object -Skip 20 | Remove-Item -Force
