# Collect the full logs of the latest GitHub Actions runs (every job, every step) into ONE zip.
# Needs the GitHub CLI, signed in once:  winget install GitHub.cli ; gh auth login
# Usage (from your repo folder):  powershell -ExecutionPolicy Bypass -File scripts\collect-logs.ps1 [-Count 3]
param([int]$Count = 3)
$ErrorActionPreference = "Continue"
$out = Join-Path $PWD "omni-ci-logs"
Remove-Item $out -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory $out | Out-Null
$runList = gh run list --limit $Count --json databaseId,workflowName,conclusion,headBranch | ConvertFrom-Json
if (-not $runList) { Write-Host "No runs found. Are you inside the repo folder and signed in (gh auth status)?"; exit 1 }
$summary = @()
foreach ($r in $runList) {
  $id = $r.databaseId
  Write-Host "Downloading run $id ($($r.workflowName), $($r.conclusion))..."
  $dir = Join-Path $out "run-$id"
  New-Item -ItemType Directory $dir | Out-Null
  # cmd redirection keeps the text exactly as GitHub sends it (PowerShell's > would re-encode it)
  cmd /c "gh run view $id --log > `"$dir\full.log`" 2>&1"
  cmd /c "gh run view $id --log-failed > `"$dir\failed-steps.log`" 2>&1"
  cmd /c "gh run view $id > `"$dir\overview.txt`" 2>&1"
  $summary += "run $id  $($r.workflowName)  $($r.conclusion)  ($($r.headBranch))"
}
$summary | Out-File (Join-Path $out "SUMMARY.txt") -Encoding utf8
$zip = Join-Path $PWD "omni-ci-logs.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
Compress-Archive -Path "$out\*" -DestinationPath $zip
Write-Host ""
Write-Host "Done. Upload this file to Claude: $zip"
