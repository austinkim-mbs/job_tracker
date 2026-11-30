# Runs the pull-new-jobs pipeline unattended (Task Scheduler, daily 7am/2pm).
#
# Calls the underlying management commands directly instead of going through
# a headless `claude -p` session. Two real failures showed that indirection
# doesn't survive unattended: an expired OAuth session silently no-opped the
# whole run (2026-09-17 7am), and fetch_preferred_companies's ~30min runtime
# blew past the Claude Code Bash tool's ~10min timeout, which backgrounded
# the fetch with no way for the headless session to wait on it
# (2026-09-18 2pm). This pipeline is fully deterministic for the routine
# case -- no judgment calls -- so it doesn't need an LLM in the loop at all.
$ProjectDir = $PSScriptRoot
$LogDir = Join-Path $ProjectDir "logs"
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }

$LogFile = Join-Path $LogDir ("pull_new_jobs_{0}.log" -f (Get-Date -Format "yyyyMMdd_HHmmss"))

function Write-Log {
    param([string]$Message)
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $Message" | Add-Content $LogFile
}

# Prevent the system from re-sleeping mid-run. 2026-09-26: scheduled_onboard_
# companies.ps1's Saturday 4am run launched fine but was killed ~33min in
# while still crawling (Task Scheduler result 267014 = SCHED_S_TASK_
# TERMINATED) -- "wake the computer to run this task" only wakes it for the
# trigger, it doesn't hold the system awake for the run's duration, so an
# idle-sleep timer can still fire and kill an in-progress task. This process
# explicitly requests ES_SYSTEM_REQUIRED so Windows won't idle-sleep while
# it's alive; released automatically when the process exits (no need to
# reset it in `finally` -- the flag doesn't outlive the process).
Add-Type -Namespace Win32 -Name PowerState -MemberDefinition @'
[DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
public static extern uint SetThreadExecutionState(uint esFlags);
'@ -ErrorAction SilentlyContinue
$ES_CONTINUOUS = [Convert]::ToUInt32("80000000", 16)
$ES_SYSTEM_REQUIRED = [uint32]1
[Win32.PowerState]::SetThreadExecutionState($ES_CONTINUOUS -bor $ES_SYSTEM_REQUIRED) | Out-Null

# Skip if a run already succeeded recently. 2026-09-25: the 7am trigger now
# retries every 5min for 30min (see the scheduled task's trigger repetition)
# to survive Windows waking the PC then re-sleeping ~2min later before the
# task can launch (recurring wake-race, seen 2026-09-19/23/25) -- without
# this check, a retry firing after an earlier attempt already finished would
# kick off a whole redundant ~25-30min pipeline run instead of a no-op. 2
# hours safely covers the 30min retry window without blocking the
# legitimate, separate 7am-vs-2pm runs (7 hours apart).
$RecentCutoff = (Get-Date).AddHours(-2)
$RecentSuccess = Get-ChildItem $LogDir -Filter "pull_new_jobs_*.log" |
    Where-Object { $_.LastWriteTime -ge $RecentCutoff } |
    Where-Object { (Get-Content $_.FullName -Raw) -match 'generate_swe_market_dashboard\.py exited 0' } |
    Select-Object -First 1
if ($RecentSuccess) {
    Write-Log "a run already completed successfully within the last 2 hours ($($RecentSuccess.Name)) -- skipping this retry"
    exit 0
}

# Shared lock (with scheduled_onboard_companies.ps1 too -- both write to the
# same sqlite DB). 2026-09-23: Task Scheduler silently retried a missed
# wake-triggered 7am run at 7:54am, well after the 7am slot, which collided
# with a manual catch-up run started at 7:57am -- two concurrent writers hit
# a sqlite lock and the Task Scheduler instance's fetch_preferred_companies
# failed with exit 1. A stale lock (owner process no longer running) is
# reclaimed automatically so a crashed run can't wedge future runs forever.
#
# 2026-11-29: a live lock now means wait, not skip. The 6am run found
# refresh-unranked (started 1am) still holding the lock and exited, so that
# day's morning pull never happened. Waiting is safe from duplicate
# instances: Task Scheduler ignores this task's own retry triggers while an
# instance is still running.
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

    Write-Log "--- ranking check (idempotent, never overwrites an existing rank) ---"
    & python manage.py rank_preferred_companies *>> $LogFile
    Write-Log "rank_preferred_companies exited $LASTEXITCODE"

    Write-Log "--- fetch/ingest: full watchlist, all platforms ---"
    & python manage.py fetch_preferred_companies *>> $LogFile
    $FetchExitCode = $LASTEXITCODE
    Write-Log "fetch_preferred_companies exited $FetchExitCode"

    if ($FetchExitCode -eq 0) {
        Write-Log "--- scoring ---"
        & python score_bay_area_postings.py *>> $LogFile
        $ScoreExitCode = $LASTEXITCODE
        Write-Log "score_bay_area_postings.py exited $ScoreExitCode"

        if ($ScoreExitCode -eq 0) {
            Write-Log "--- regenerating dashboard ---"
            & python generate_swe_market_dashboard.py *>> $LogFile
            $DashboardExitCode = $LASTEXITCODE
            Write-Log "generate_swe_market_dashboard.py exited $DashboardExitCode"

            # Email the fresh dashboard (both daily runs). Best-effort: a failed
            # send (e.g. send-only token missing -- run `python email_dashboard.py
            # --auth` once) is logged but never fails the pipeline.
            if ($DashboardExitCode -eq 0) {
                Write-Log "--- emailing dashboard ---"
                & python email_dashboard.py *>> $LogFile
                Write-Log "email_dashboard.py exited $LASTEXITCODE"
            }
        } else {
            Write-Log "--- skipped dashboard regen: scoring failed ---"
        }
    } else {
        Write-Log "--- skipped scoring and dashboard regen: fetch/ingest failed ---"
    }
} finally {
    Remove-Item $LockFile -Force -ErrorAction SilentlyContinue
}

# Keep only the 30 most recent logs
Get-ChildItem $LogDir -Filter "pull_new_jobs_*.log" | Sort-Object LastWriteTime -Descending | Select-Object -Skip 30 | Remove-Item -Force
