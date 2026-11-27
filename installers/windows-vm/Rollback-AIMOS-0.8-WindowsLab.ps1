[CmdletBinding()]
param([string]$TargetWindowsDirectory=".")
$ErrorActionPreference="Stop"

function Find-CoherentBackupSet([string[]]$OriginalPaths){
    if(-not $OriginalPaths -or $OriginalPaths.Count -lt 1){return $null}
    $Probe=$OriginalPaths[1]
    $Directory=Split-Path -Parent $Probe
    $Leaf=Split-Path -Leaf $Probe
    if(-not(Test-Path -LiteralPath $Directory -PathType Container)){return $null}
    $Stamps=@()
    Get-ChildItem -LiteralPath $Directory -Filter "$Leaf.*.bak" -ErrorAction SilentlyContinue | ForEach-Object {
        $Prefix=$Leaf+'.'
        if($_.Name.StartsWith($Prefix) -and $_.Name.EndsWith('.bak')){
            $Stamp=$_.Name.Substring($Prefix.Length,$_.Name.Length-$Prefix.Length-4)
            if($Stamp -match '^\d{8}-\d{6}$'){$Stamps += $Stamp}
        }
    }
    foreach($Stamp in ($Stamps | Sort-Object -Descending -Unique)){
        $Items=@()
        $Complete=$true
        foreach($Original in $OriginalPaths){
            $Candidate="$Original.$Stamp.bak"
            if(-not(Test-Path -LiteralPath $Candidate)){$Complete=$false; break}
            $Items += Get-Item -LiteralPath $Candidate
        }
        if($Complete){return [pscustomobject]@{Timestamp=$Stamp;Items=$Items}}
    }
    return $null
}
function Get-ShellSha256Constant([string]$ScriptPath,[string]$Name){
    $Text=Get-Content -LiteralPath $ScriptPath -Raw
    $Pattern='(?m)^\s*'+[Regex]::Escape($Name)+'="([0-9a-fA-F]{64})"\s*$'
    $Match=[Regex]::Match($Text,$Pattern)
    if(-not $Match.Success){return $null}
    $Match.Groups[1].Value.ToLowerInvariant()
}
function Get-ShellStringConstant([string]$ScriptPath,[string]$Name){
    $Text=Get-Content -LiteralPath $ScriptPath -Raw
    $Pattern='(?m)^\s*'+[Regex]::Escape($Name)+'="([^"]+)"\s*$'
    $Match=[Regex]::Match($Text,$Pattern)
    if(-not $Match.Success){return $null}
    return $Match.Groups[1].Value
}
function Assert-FileSha256([string]$Path,[string]$Expected,[string]$Label){
    if(-not(Test-Path -LiteralPath $Path -PathType Leaf)){throw "Rollback input missing for ${Label}: $Path"}
    $Actual=(Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
    if($Expected -and $Actual -ne $Expected){throw "Rollback integrity mismatch for ${Label}: expected=$Expected actual=$Actual path=$Path"}
    Write-Host "Verified rollback ${Label}: $Actual" -ForegroundColor DarkGray
}

if(-not(Test-Path -LiteralPath $TargetWindowsDirectory -PathType Container)){throw "AIM OS target directory does not exist: $TargetWindowsDirectory"}
$TargetWindowsDirectory=(Resolve-Path -LiteralPath $TargetWindowsDirectory).Path
if(-not(Test-Path -LiteralPath (Join-Path $TargetWindowsDirectory "Vagrantfile") -PathType Leaf)){throw "Vagrantfile not found in AIM OS target: $TargetWindowsDirectory"}
if(-not(Get-Command vagrant -ErrorAction SilentlyContinue)){throw "vagrant is required for AIM OS Windows lab rollback."}

$Extension=Join-Path $TargetWindowsDirectory "aim-os-v05"
$Provisioner=Join-Path $TargetWindowsDirectory "provision-windows-vm.sh"
$CompatPayloadDir=Join-Path $TargetWindowsDirectory "aim-os\payload"
$Mesh=Join-Path $CompatPayloadDir "AIM-Mesh-v0.15.2-fabric-identity-recovery.zip"
$Shared=Join-Path $CompatPayloadDir "aim-os-shared-core-v08.zip"
$ReleasePayloadDir=Join-Path $TargetWindowsDirectory ".aim-os-release\0.8.1\payload"
$ReleaseMesh=Join-Path $ReleasePayloadDir "AIM-Mesh-v0.15.2-fabric-identity-recovery.zip"
$ReleaseShared=Join-Path $ReleasePayloadDir "aim-os-shared-core-v08.zip"

$BackupSet=Find-CoherentBackupSet @($Extension,$Provisioner,$Mesh,$Shared)
if(-not $BackupSet){throw "No coherent preceding AIM OS staging backup set exists (extension + provisioner + Mesh payload + sealed shared core with one installer timestamp). Refusing a destructive partial rollback."}
$ExtensionBackup=$BackupSet.Items[0]
$ProvisionerBackup=$BackupSet.Items[1]
$MeshBackup=$BackupSet.Items[2]
$SharedBackup=$BackupSet.Items[3]
Write-Host "Selected coherent rollback staging set: $($BackupSet.Timestamp)" -ForegroundColor DarkGray

Write-Host "AIM OS 0.8.1 rollback will restore the immediately preceding host-staged extension, provisioner, Mesh payload, and sealed shared core." -ForegroundColor Yellow
Write-Host "AIM Mesh major-version downgrade is intentionally not performed by this command." -ForegroundColor Yellow

# When the prior provisioner has release-integrity constants, prove that the payload
# backups being restored are the artifacts that provisioner expects before mutating
# the target project.
$ExpectedMesh=Get-ShellSha256Constant $ProvisionerBackup.FullName "EXPECTED_MESH_PAYLOAD_SHA256"
$ExpectedShared=Get-ShellSha256Constant $ProvisionerBackup.FullName "EXPECTED_SHARED_CORE_SHA256"
$PriorRevision=Get-ShellStringConstant $ProvisionerBackup.FullName "PACKAGING_REVISION"
if($PriorRevision -and $PriorRevision -notmatch '^v[0-9]+$'){throw "Rollback provisioner contains an invalid PACKAGING_REVISION: $PriorRevision"}
Assert-FileSha256 $MeshBackup.FullName $ExpectedMesh "AIM Mesh payload"
Assert-FileSha256 $SharedBackup.FullName $ExpectedShared "sealed shared core"

$Timestamp=Get-Date -Format "yyyyMMdd-HHmmss"
$Recovery=Join-Path $TargetWindowsDirectory ".aim-os-rollback-recovery\$Timestamp"
New-Item -ItemType Directory -Path $Recovery -Force|Out-Null
if(Test-Path -LiteralPath $Extension -PathType Container){Copy-Item -LiteralPath $Extension -Destination (Join-Path $Recovery "aim-os-v05") -Recurse -Force}
if(Test-Path -LiteralPath $Provisioner -PathType Leaf){Copy-Item -LiteralPath $Provisioner -Destination (Join-Path $Recovery "provision-windows-vm.sh") -Force}
if(Test-Path -LiteralPath $Mesh -PathType Leaf){Copy-Item -LiteralPath $Mesh -Destination (Join-Path $Recovery "AIM-Mesh-v0.15.2-fabric-identity-recovery.zip") -Force}
if(Test-Path -LiteralPath $Shared -PathType Leaf){Copy-Item -LiteralPath $Shared -Destination (Join-Path $Recovery "aim-os-shared-core-v08.zip") -Force}

if(Test-Path -LiteralPath $Extension){Remove-Item -LiteralPath $Extension -Recurse -Force}
Copy-Item -LiteralPath $ExtensionBackup.FullName -Destination $Extension -Recurse -Force
Copy-Item -LiteralPath $ProvisionerBackup.FullName -Destination $Provisioner -Force
New-Item -ItemType Directory -Path $CompatPayloadDir -Force|Out-Null
Copy-Item -LiteralPath $MeshBackup.FullName -Destination $Mesh -Force
Copy-Item -LiteralPath $SharedBackup.FullName -Destination $Shared -Force

# Keep both the generic compatibility transport and the restored provisioner's
# revision-scoped transport coherent. v35+ provisioners prefer their own revision
# directory so a stale payload from another packaging revision cannot shadow them.
New-Item -ItemType Directory -Path $ReleasePayloadDir -Force|Out-Null
Copy-Item -LiteralPath $Mesh -Destination $ReleaseMesh -Force
Copy-Item -LiteralPath $Shared -Destination $ReleaseShared -Force
Assert-FileSha256 $ReleaseMesh $ExpectedMesh "restored generic release-transport AIM Mesh payload"
Assert-FileSha256 $ReleaseShared $ExpectedShared "restored generic release-transport sealed shared core"
if($PriorRevision){
    $RevisionPayloadDir=Join-Path $TargetWindowsDirectory (".aim-os-release\0.8.1\{0}\payload" -f $PriorRevision)
    $RevisionMesh=Join-Path $RevisionPayloadDir "AIM-Mesh-v0.15.2-fabric-identity-recovery.zip"
    $RevisionShared=Join-Path $RevisionPayloadDir "aim-os-shared-core-v08.zip"
    New-Item -ItemType Directory -Path $RevisionPayloadDir -Force|Out-Null
    Copy-Item -LiteralPath $Mesh -Destination $RevisionMesh -Force
    Copy-Item -LiteralPath $Shared -Destination $RevisionShared -Force
    Assert-FileSha256 $RevisionMesh $ExpectedMesh "restored $PriorRevision AIM Mesh payload"
    Assert-FileSha256 $RevisionShared $ExpectedShared "restored $PriorRevision sealed shared core"
}

Push-Location $TargetWindowsDirectory
try{
    & vagrant validate
    if($LASTEXITCODE -ne 0){throw "Vagrant project validation failed before rollback provisioning."}
    if($PriorRevision -and [int]$PriorRevision.Substring(1) -lt 57){
        $ProfileCleanup='sudo systemctl disable --now aim-os-mcp-gateway.service >/dev/null 2>&1 || true; for unit in aim-os-openclaw aim-os-hermes aim-os-hermes-dashboard aim-os-mcp-gateway aim-os-llama aim-os-execution-llama aim-os-compute-rpc aim-mesh-agent ollama; do sudo rm -f "/etc/systemd/system/${unit}.service.d/90-aim-full-access.conf"; done; sudo rm -f /etc/aim-os/access-policy.json; sudo systemctl daemon-reload'
        foreach($Node in @('coordinator','worker')){
            & vagrant ssh $Node -c $ProfileCleanup
            if($LASTEXITCODE -ne 0){throw "Failed to retire v57 execution policy on $Node before rollback."}
        }
    }
    & vagrant provision coordinator
    if($LASTEXITCODE -ne 0){throw "Coordinator rollback provision failed. Current pre-rollback host staging is preserved at $Recovery"}
    & vagrant provision worker
    if($LASTEXITCODE -ne 0){throw "Worker rollback provision failed. Current pre-rollback host staging is preserved at $Recovery"}
    $HardwareCleanup="sudo systemctl disable --now aim-os-hardware-converger.timer aim-os-hardware-converger.service >/dev/null 2>&1 || true; sudo rm -f /etc/systemd/system/aim-os-hardware-converger.timer /etc/systemd/system/aim-os-hardware-converger.service /etc/udev/rules.d/99-aim-os-hardware-converger.rules /usr/local/lib/aim-os/hardware_converger_v41.py /usr/local/share/aim-os/hardware-enablement-catalog-v01.json; sudo systemctl daemon-reload; if command -v udevadm >/dev/null 2>&1; then sudo udevadm control --reload-rules || true; fi"
    foreach($Node in @('coordinator','worker')){
        & vagrant ssh $Node -c $HardwareCleanup
        if($LASTEXITCODE -ne 0){throw "Rollback restored the prior release but failed to retire the v41 hardware maintenance units on $Node. Recovery snapshot: $Recovery"}
    }
}
finally{Pop-Location}
Write-Host "Rollback reprovision completed. Installed models/data/identities/certificates were not deleted." -ForegroundColor Green
Write-Host "Pre-rollback current host staging snapshot: $Recovery" -ForegroundColor DarkGray
