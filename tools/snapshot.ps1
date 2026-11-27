# Before the AI changes an Altium project: copy the whole project folder to
# %USERPROFILE%\altium-backups\<folder name>\<time>.
# Keeps the newest -Keep backups, plus the first backup of each of the last
# -KeepDays days; older ones are deleted.
# -MinMinutes: when the newest backup of this project is younger than that
# and no file in the project was saved after it, copy nothing and print
# "skipped: <that backup>" (the Altium MCP passes 10, so a run of edits makes
# one backup, not one per call; by hand it is 0). The MCP also caps the whole
# backup folder (collab.prune_backups, 500 MB by default).
# The copy holds the files on disk: edits not yet saved in Altium are not in it.
# Usage: powershell -File snapshot.ps1 <project folder> [-MinMinutes 10] [-Keep 30] [-KeepDays 14]
# Prints "saved: <backup folder>" or "skipped: <recent backup folder>".
param(
    [Parameter(Mandatory=$true)][string]$Project,
    [int]$MinMinutes = 0,
    [int]$Keep = 30,
    [int]$KeepDays = 14
)
$src = (Resolve-Path $Project).Path
$name = Split-Path $src -Leaf
$root = Join-Path $env:USERPROFILE "altium-backups\$name"
$stamp = 'yyyyMMdd-HHmmss'

function Get-Backups {
    if (-not (Test-Path $root)) { return @() }
    # Only folders this script made (named by their time), newest first
    @(Get-ChildItem $root -Directory | Where-Object { $_.Name -match '^\d{8}-\d{6}$' } |
      Sort-Object Name -Descending)
}

if ($MinMinutes -gt 0) {
    $newest = Get-Backups | Select-Object -First 1
    if ($newest) {
        $made = [datetime]::ParseExact($newest.Name, $stamp, $null)
        # A file saved since that backup is a version no backup holds yet:
        # copy it now, however recent the last backup is
        $changed = Get-ChildItem $src -Recurse -File -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -notmatch '\\(History|__Previews|Project Logs for [^\\]*)\\' -and
                           $_.LastWriteTime -gt $made } | Select-Object -First 1
        if (-not $changed -and ((Get-Date) - $made).TotalMinutes -lt $MinMinutes) {
            "skipped: $($newest.FullName)"
            exit 0
        }
    }
}

$dst = Join-Path $root (Get-Date -Format $stamp)
New-Item -ItemType Directory -Force $dst | Out-Null
Copy-Item -Path (Join-Path $src '*') -Destination $dst -Recurse -Force -Exclude '__Previews','History','Project Logs for *'

# Keep the newest $Keep, and the oldest backup of each day in the last $KeepDays days
$all = Get-Backups
$keepNames = @{}
$all | Select-Object -First $Keep | ForEach-Object { $keepNames[$_.Name] = $true }
$since = (Get-Date).Date.AddDays(-($KeepDays - 1)).ToString('yyyyMMdd')
$all | Where-Object { $_.Name.Substring(0, 8) -ge $since } |
    Group-Object { $_.Name.Substring(0, 8) } |
    ForEach-Object { $keepNames[($_.Group | Sort-Object Name | Select-Object -First 1).Name] = $true }
$all | Where-Object { -not $keepNames.ContainsKey($_.Name) } | Remove-Item -Recurse -Force
"saved: $dst"
