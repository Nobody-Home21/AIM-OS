[CmdletBinding()]
param(
    [Parameter(Mandatory=$true, HelpMessage="Path to the existing AIM OS Windows VM project directory containing Vagrantfile.")]
    [ValidateNotNullOrEmpty()]
    [string]$TargetWindowsDirectory,
    [switch]$RepairNow
)
$ErrorActionPreference = "Stop"
function Step([string]$Text){ Write-Host ""; Write-Host "==> $Text" -ForegroundColor Cyan }
function Write-Utf8Lf([string]$Path,[string]$Text){ $Text=$Text -replace "`r`n","`n"; [IO.File]::WriteAllText($Path,$Text,[Text.UTF8Encoding]::new($false)) }
function Get-ShellSha256Constant([string]$ScriptPath,[string]$Name){
    $Text=Get-Content -LiteralPath $ScriptPath -Raw
    $Pattern='(?m)^\s*'+[Regex]::Escape($Name)+'="([0-9a-fA-F]{64})"\s*$'
    $Match=[Regex]::Match($Text,$Pattern)
    if(-not $Match.Success){ throw "Release integrity constant $Name was not found in $ScriptPath" }
    return $Match.Groups[1].Value.ToLowerInvariant()
}
function Assert-ReleaseSha256([string]$Path,[string]$Expected,[string]$Label){
    if(-not(Test-Path -LiteralPath $Path -PathType Leaf)){ throw "Release integrity input missing for ${Label}: $Path" }
    $Actual=(Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
    if($Actual -ne $Expected){ throw "AIM OS release package integrity mismatch for ${Label}: expected=$Expected actual=$Actual path=$Path" }
    Write-Host "Verified ${Label}: $Actual" -ForegroundColor DarkGray
}
function Get-ShellStringConstant([string]$ScriptPath,[string]$Name){
    $Text=Get-Content -LiteralPath $ScriptPath -Raw
    $Pattern='(?m)^\s*'+[Regex]::Escape($Name)+'="([^"]+)"\s*$'
    $Match=[Regex]::Match($Text,$Pattern)
    if(-not $Match.Success){ throw "Release string constant $Name was not found in $ScriptPath" }
    return $Match.Groups[1].Value
}
function Copy-VerifiedAtomic([string]$Source,[string]$Destination,[string]$Expected,[string]$Label){
    $Dir=Split-Path -Parent $Destination
    if(-not(Test-Path -LiteralPath $Dir -PathType Container)){New-Item -ItemType Directory -Path $Dir -Force|Out-Null}
    $Leaf=Split-Path -Leaf $Destination
    $Tmp=Join-Path $Dir (".{0}.{1}.tmp" -f $Leaf,[guid]::NewGuid().ToString("N"))
    try{
        Copy-Item -LiteralPath $Source -Destination $Tmp -Force
        Assert-ReleaseSha256 $Tmp $Expected "$Label temporary staging copy"
        Move-Item -LiteralPath $Tmp -Destination $Destination -Force
        Assert-ReleaseSha256 $Destination $Expected $Label
    } finally {
        if(Test-Path -LiteralPath $Tmp -PathType Leaf){Remove-Item -LiteralPath $Tmp -Force -ErrorAction SilentlyContinue}
    }
}
$PackageWindows=Split-Path -Parent $MyInvocation.MyCommand.Path
$Root=[IO.Path]::GetFullPath((Join-Path $PackageWindows "..\.."))
if(-not (Test-Path -LiteralPath $TargetWindowsDirectory -PathType Container)){ throw "AIM OS Windows VM target directory does not exist: $TargetWindowsDirectory" }
$TargetWindowsDirectory=(Resolve-Path -LiteralPath $TargetWindowsDirectory).Path
if(-not (Test-Path -LiteralPath (Join-Path $TargetWindowsDirectory "Vagrantfile") -PathType Leaf)){ throw "Vagrantfile not found in AIM OS target: $TargetWindowsDirectory" }
$SourceExtension=Join-Path $Root "core\aim-os-v05"
$PatchRoot=Join-Path $Root "core\patches"
$ProvisionScript=Join-Path $PackageWindows "provision-windows-vm.sh"
$SharedCoreTransport=Join-Path $PackageWindows "payload\aim-os-shared-core-v08.zip"
if(-not(Test-Path -LiteralPath $ProvisionScript -PathType Leaf)){throw "Windows VM provisioner missing: $ProvisionScript"}
if(-not(Test-Path -LiteralPath $SharedCoreTransport -PathType Leaf)){throw "AIM OS 0.8.1 sealed shared-core payload missing: $SharedCoreTransport"}
$MeshPayload=Join-Path $Root "payload\AIM-Mesh-v0.15.2-fabric-identity-recovery.zip"
$Temp=$null
if(-not (Test-Path -LiteralPath $SourceExtension -PathType Container)){
    # A sealed-only package must prove archive integrity before Expand-Archive ever
    # processes attacker-controlled paths/content.  Loose-source Universal packages
    # still go through the complete release fingerprint gate below.
    $PreExpectedSharedHash=Get-ShellSha256Constant $ProvisionScript "EXPECTED_SHARED_CORE_SHA256"
    Assert-ReleaseSha256 $SharedCoreTransport $PreExpectedSharedHash "sealed shared-core payload before extraction"
    $Temp=Join-Path ([IO.Path]::GetTempPath()) ("aim-os-v080-"+[guid]::NewGuid().ToString("N")); New-Item -ItemType Directory -Path $Temp -Force|Out-Null
    Expand-Archive -LiteralPath $SharedCoreTransport -DestinationPath $Temp -Force
    $SourceExtension=Join-Path $Temp "aim-os-v05"; $PatchRoot=Join-Path $Temp "patches"
}
if(-not (Test-Path -LiteralPath $MeshPayload -PathType Leaf)){ $MeshPayload=Join-Path $PackageWindows "payload\AIM-Mesh-v0.15.2-fabric-identity-recovery.zip" }
if(-not (Test-Path -LiteralPath $MeshPayload -PathType Leaf)){ throw "AIM Mesh v0.15.2 payload missing from Universal package." }
$Timestamp=Get-Date -Format "yyyyMMdd-HHmmss"
try {
    Step "Validating AIM OS 0.8.1 release package integrity"
    $PackagingRevision=Get-ShellStringConstant $ProvisionScript "PACKAGING_REVISION"
    if($PackagingRevision -notmatch '^v[0-9]+$'){throw "Invalid AIM OS packaging revision in provisioner: $PackagingRevision"}
    $ExpectedMeshHash=Get-ShellSha256Constant $ProvisionScript "EXPECTED_MESH_PAYLOAD_SHA256"
    $ExpectedSharedHash=Get-ShellSha256Constant $ProvisionScript "EXPECTED_SHARED_CORE_SHA256"
    $ExpectedHelperHash=Get-ShellSha256Constant $ProvisionScript "EXPECTED_HELPER_SHA256"
    $ExpectedPatcherHash=Get-ShellSha256Constant $ProvisionScript "EXPECTED_PATCHER_SHA256"
    $ExpectedEnrollmentHash=Get-ShellSha256Constant $ProvisionScript "EXPECTED_ENROLLMENT_PATCHER_SHA256"
    Assert-ReleaseSha256 $MeshPayload $ExpectedMeshHash "AIM Mesh v0.15.2 payload"
    Assert-ReleaseSha256 $SharedCoreTransport $ExpectedSharedHash "sealed shared-core payload"
    Assert-ReleaseSha256 (Join-Path $SourceExtension "bin\aim-os-node-helper-v05") $ExpectedHelperHash "shared-core privileged helper"
    Assert-ReleaseSha256 (Join-Path $SourceExtension "patch-aim-mesh-v05.py") $ExpectedPatcherHash "shared-core extension patcher"
    Assert-ReleaseSha256 (Join-Path $PatchRoot "patch-enrollment-http-v8.py") $ExpectedEnrollmentHash "shared-core enrollment patcher"

    Step "Installing AIM OS 0.8.1 Commercial Symbiotic Fabric deployment"
    $files=[ordered]@{
      "provision-windows-vm.sh"=Join-Path $PackageWindows "provision-windows-vm.sh"
      "patch-enrollment-http-v8.py"=Join-Path $PatchRoot "patch-enrollment-http-v8.py"
      "verify-aim-os-v08.sh"=Join-Path $PackageWindows "verify-aim-os-v08.sh"
      "verify-worker-v08.sh"=Join-Path $PackageWindows "verify-worker-v08.sh"
    }
    foreach($Name in $files.Keys){ $src=$files[$Name]; if(-not(Test-Path -LiteralPath $src -PathType Leaf)){throw "Package file missing: $src"}; $dst=Join-Path $TargetWindowsDirectory $Name; if(Test-Path -LiteralPath $dst){Copy-Item -LiteralPath $dst -Destination "$dst.$Timestamp.bak" -Force}; Write-Utf8Lf $dst (Get-Content -LiteralPath $src -Raw); Write-Host "Installed: $dst" }
    $targetExt=Join-Path $TargetWindowsDirectory "aim-os-v05"
    if(Test-Path -LiteralPath $targetExt -PathType Container){ Copy-Item -LiteralPath $targetExt -Destination "$targetExt.$Timestamp.bak" -Recurse -Force; Remove-Item -LiteralPath $targetExt -Recurse -Force }
    Copy-Item -LiteralPath $SourceExtension -Destination $targetExt -Recurse -Force
    $targetPayloadDir=Join-Path $TargetWindowsDirectory "aim-os\payload"; New-Item -ItemType Directory -Path $targetPayloadDir -Force|Out-Null
    $targetMesh=Join-Path $targetPayloadDir "AIM-Mesh-v0.15.2-fabric-identity-recovery.zip"
    if(Test-Path -LiteralPath $targetMesh){Copy-Item -LiteralPath $targetMesh -Destination "$targetMesh.$Timestamp.bak" -Force}
    Copy-VerifiedAtomic $MeshPayload $targetMesh $ExpectedMeshHash "compatibility AIM Mesh payload"
    $targetSharedCore=Join-Path $targetPayloadDir "aim-os-shared-core-v08.zip"
    if(Test-Path -LiteralPath $targetSharedCore){Copy-Item -LiteralPath $targetSharedCore -Destination "$targetSharedCore.$Timestamp.bak" -Force}
    Copy-VerifiedAtomic $sharedCoreTransport $targetSharedCore $ExpectedSharedHash "compatibility sealed shared core"

    # /vagrant/aim-os can be shadowed by a nested Vagrant mount. More importantly,
    # historical 0.8.1 packaging revisions reused one transport directory. Current releases give
    # every package revision its own immutable transport and refreshes the generic
    # location only for older provisioners/rollback compatibility.
    $releaseTransportDir=Join-Path $TargetWindowsDirectory (".aim-os-release\0.8.1\{0}\payload" -f $PackagingRevision)
    $genericReleaseTransportDir=Join-Path $TargetWindowsDirectory ".aim-os-release\0.8.1\payload"
    foreach($transportDir in @($releaseTransportDir,$genericReleaseTransportDir)){
      New-Item -ItemType Directory -Path $transportDir -Force|Out-Null
      $releaseMesh=Join-Path $transportDir "AIM-Mesh-v0.15.2-fabric-identity-recovery.zip"
      $releaseSharedCore=Join-Path $transportDir "aim-os-shared-core-v08.zip"
      if(Test-Path -LiteralPath $releaseMesh -PathType Leaf){Copy-Item -LiteralPath $releaseMesh -Destination "$releaseMesh.$Timestamp.bak" -Force}
      if(Test-Path -LiteralPath $releaseSharedCore -PathType Leaf){Copy-Item -LiteralPath $releaseSharedCore -Destination "$releaseSharedCore.$Timestamp.bak" -Force}
      Copy-VerifiedAtomic $MeshPayload $releaseMesh $ExpectedMeshHash "${PackagingRevision} AIM Mesh release transport"
      Copy-VerifiedAtomic $sharedCoreTransport $releaseSharedCore $ExpectedSharedHash "${PackagingRevision} sealed-core release transport"
    }
    $dstMeshHash=(Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $releaseTransportDir "AIM-Mesh-v0.15.2-fabric-identity-recovery.zip")).Hash.ToLowerInvariant()
    $dstSharedHash=(Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $releaseTransportDir "aim-os-shared-core-v08.zip")).Hash.ToLowerInvariant()
    Write-Host "Installed authoritative release transport: $releaseTransportDir"
    Write-Host "  Packaging revision: $PackagingRevision"
    Write-Host "  AIM Mesh SHA256: $dstMeshHash"
    Write-Host "  Shared core SHA256: $dstSharedHash"
    foreach($Name in @("Install-AIMOS-0.8-WindowsVM.ps1","Repair-AIMOS-0.8-WindowsLab.ps1","Test-AIMOS-0.8-WindowsLab.ps1","Rollback-AIMOS-0.8-WindowsLab.ps1")){
      $src=Join-Path $PackageWindows $Name; $dst=Join-Path $TargetWindowsDirectory $Name; if(-not(Test-Path -LiteralPath $src -PathType Leaf)){throw "Package file missing: $src"}; if(Test-Path -LiteralPath $dst){Copy-Item -LiteralPath $dst -Destination "$dst.$Timestamp.bak" -Force}; Copy-Item -LiteralPath $src -Destination $dst -Force
    }
    Push-Location $TargetWindowsDirectory
    try { Step "Validating Vagrant project"; & vagrant validate; if($LASTEXITCODE -ne 0){throw "vagrant validate failed."}; & vagrant status }
    finally { Pop-Location }
    Write-Host ""; Write-Host "AIM OS 0.8 Windows VM deployment staged." -ForegroundColor Green
    if($RepairNow){ & (Join-Path $TargetWindowsDirectory "Repair-AIMOS-0.8-WindowsLab.ps1") -TargetWindowsDirectory $TargetWindowsDirectory }
    else { Write-Host "Next: .\Repair-AIMOS-0.8-WindowsLab.ps1 -TargetWindowsDirectory `"$TargetWindowsDirectory`"" }
}
finally { if($Temp -and (Test-Path -LiteralPath $Temp)){Remove-Item -LiteralPath $Temp -Recurse -Force -ErrorAction SilentlyContinue} }
