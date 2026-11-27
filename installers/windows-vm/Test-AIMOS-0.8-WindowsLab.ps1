[CmdletBinding()]
param([string]$TargetWindowsDirectory=".",[string]$AdminKey="AIM-WINDOWS-VM-LAB")
$ErrorActionPreference="Stop";$TargetWindowsDirectory=(Resolve-Path -LiteralPath $TargetWindowsDirectory).Path;$ScriptDir=Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $TargetWindowsDirectory
try {
  & vagrant status
  Write-Host "`n=== Coordinator / AIM Mesh ===" -ForegroundColor Cyan
  & vagrant ssh coordinator -c "/opt/aim-mesh/.venv/bin/python -c 'import aim_mesh;print(aim_mesh.__version__)'; systemctl is-active aim-mesh-coordinator.service; sudo /usr/local/sbin/aim-os-node-helper-v05 unit status"
  Write-Host "`n=== Worker / secure fabric ===" -ForegroundColor Cyan
  & vagrant ssh worker -c "/opt/aim-mesh/.venv/bin/python -c 'import aim_mesh;print(aim_mesh.__version__)'; systemctl is-active aim-mesh-agent.service; sudo /usr/local/sbin/aim-os-node-helper-v05 unit status"
  $vf=Join-Path $ScriptDir "verify-aim-os-v08.sh";if(-not(Test-Path $vf)){$vf=Join-Path $TargetWindowsDirectory "verify-aim-os-v08.sh"};$t=Get-Content $vf -Raw;$b=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($t));& vagrant ssh coordinator -c "printf '%s' '$b' | base64 -d | bash";if($LASTEXITCODE -ne 0){throw "Coordinator validation failed"}
  $wv=Join-Path $ScriptDir "verify-worker-v08.sh";if(-not(Test-Path $wv)){$wv=Join-Path $TargetWindowsDirectory "verify-worker-v08.sh"};$t=Get-Content $wv -Raw;$b=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($t));& vagrant ssh worker -c "printf '%s' '$b' | base64 -d | sudo -n bash";if($LASTEXITCODE -ne 0){throw "Worker validation failed"}
}
finally{Pop-Location}
