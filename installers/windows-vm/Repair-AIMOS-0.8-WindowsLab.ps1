[CmdletBinding()]
param([string]$TargetWindowsDirectory=".",[string]$AdminKey="AIM-WINDOWS-VM-LAB")
$ErrorActionPreference="Stop"
function Step([string]$Text){Write-Host "";Write-Host "==> $Text" -ForegroundColor Cyan}
function NativeLine($Item){
  if($Item -is [System.Management.Automation.ErrorRecord]){if($Item.Exception -and $Item.Exception.Message){return [string]$Item.Exception.Message}}
  return [string]$Item
}
function CaptureVagrant([string[]]$CommandArgs){
  $saved=$ErrorActionPreference
  try {
    $ErrorActionPreference="Continue"
    $lines=@(& vagrant @CommandArgs 2>&1 | ForEach-Object { NativeLine $_ })
    $rc=$LASTEXITCODE
  } finally { $ErrorActionPreference=$saved }
  return @{ rc=$rc; lines=$lines; text=($lines -join [Environment]::NewLine) }
}
function State([string]$Name){
  $r=CaptureVagrant -CommandArgs @("status",$Name,"--machine-readable")
  if($r.rc -ne 0){throw "Cannot determine Vagrant state for $Name.`n$($r.text)"}
  $s=@();foreach($l in ($r.text -split "`r?`n")){if($l -match '^[^,]+,[^,]+,state,([^,\r\n]+)'){$s+=$Matches[1].Trim()}};if($s.Count){return $s[-1]};return "unknown"
}
function EnsureRunning([string]$Name){$s=State $Name;Write-Host "$Name state: $s";if($s -ne "running"){& vagrant up $Name --provider=virtualbox --no-provision --no-destroy-on-error;if($LASTEXITCODE -ne 0){throw "Could not start $Name"};if((State $Name)-ne "running"){throw "$Name did not reach running state"}}}
function IsTransientSshTransportFailure([string]$Text){
  if([string]::IsNullOrWhiteSpace($Text)){return $false}
  return [bool]($Text -match '(?im)(timeout during server version negotiating|an error occurred in the underlying ssh library|net::ssh::connectiontimeout|net::ssh::disconnect|ssh connection was unexpectedly closed|ssh connection terminated|connection reset by peer|connection timed out|connection refused|ssh protocol banner|server version)')
}
function IsGuestProvisionFailure([string]$Text){
  if([string]::IsNullOrWhiteSpace($Text)){return $false}
  return [bool]($Text -match '(?im)(AIM OS 0\.8\.1 WINDOWS VM PROVISIONING FAILURE|The SSH command responded with a non-zero exit status)')
}
function GetVagrantSshEndpoint([string]$Name){
  $r=CaptureVagrant -CommandArgs @("ssh-config",$Name)
  if($r.rc -ne 0){return $null}
  $hostName=$null;$port=$null
  foreach($line in ($r.text -split "`r?`n")){
    if($line -match '^\s*HostName\s+(.+?)\s*$'){$hostName=$Matches[1].Trim().Trim('"')}
    elseif($line -match '^\s*Port\s+(\d+)\s*$'){$port=[int]$Matches[1]}
  }
  if([string]::IsNullOrWhiteSpace($hostName) -or -not $port){return $null}
  return @{ host=$hostName; port=$port }
}
function TestSshBanner([string]$HostName,[int]$Port,[int]$TimeoutMs=4000){
  $client=New-Object System.Net.Sockets.TcpClient
  $async=$null
  try {
    $async=$client.BeginConnect($HostName,$Port,$null,$null)
    if(-not $async.AsyncWaitHandle.WaitOne($TimeoutMs,$false)){
      return @{ ok=$false; connected=$false; banner=""; error="TCP connect timeout to ${HostName}:$Port" }
    }
    $client.EndConnect($async)
    $stream=$client.GetStream();$stream.ReadTimeout=$TimeoutMs
    $buf=New-Object byte[] 2048
    $n=$stream.Read($buf,0,$buf.Length)
    if($n -le 0){return @{ ok=$false; connected=$true; banner=""; error="TCP connected but SSH server sent no version banner" }}
    $text=[Text.Encoding]::ASCII.GetString($buf,0,$n)
    $ok=[bool]($text -match '(?m)^SSH-\d+\.\d+-')
    return @{ ok=$ok; connected=$true; banner=$text.Trim(); error=$(if($ok){""}else{"TCP connected but SSH protocol banner was not received"}) }
  } catch {
    return @{ ok=$false; connected=$client.Connected; banner=""; error=$_.Exception.Message }
  } finally {
    if($async -and $async.AsyncWaitHandle){$async.AsyncWaitHandle.Close()}
    $client.Close()
  }
}
function ProbeVagrantSsh([string]$Name){
  $ep=GetVagrantSshEndpoint $Name
  if($ep){
    $banner=TestSshBanner -HostName $ep.host -Port $ep.port -TimeoutMs 4000
    if(-not $banner.ok){
      return @{ ready=$false; transport=$true; endpoint=("{0}:{1}" -f $ep.host,$ep.port); banner=$banner.banner; text=$banner.error }
    }
  }
  $r=CaptureVagrant -CommandArgs @("ssh",$Name,"-c","printf AIM_VAGRANT_SSH_READY")
  $ready=($r.rc -eq 0 -and $r.text -match 'AIM_VAGRANT_SSH_READY')
  $transport=if($ready){$false}else{IsTransientSshTransportFailure $r.text}
  return @{ ready=$ready; transport=$transport; endpoint=$(if($ep){("{0}:{1}" -f $ep.host,$ep.port)}else{"unknown"}); banner=$(if($ep){"present"}else{"unknown"}); text=$r.text }
}
function WaitForVagrantSsh([string]$Name,[int]$Attempts=4){
  for($i=1;$i -le $Attempts;$i++){
    $p=ProbeVagrantSsh $Name
    $script:LastSshProbe=$p
    if($p.ready){
      if($i -gt 1){Write-Host "$Name SSH transport recovered on readiness attempt $i." -ForegroundColor Green}
      return $true
    }
    if($i -lt $Attempts){
      $delay=[Math]::Min(4*$i,12)
      $why=if([string]::IsNullOrWhiteSpace([string]$p.text)){"not ready"}else{[string]$p.text}
      if($why.Length -gt 160){$why=$why.Substring(0,160)}
      Write-Host "$Name SSH is not ready at $($p.endpoint) (attempt $i/$Attempts): $why; retrying in $delay seconds..." -ForegroundColor Yellow
      Start-Sleep -Seconds $delay
    }
  }
  return $false
}
function WriteVagrantResultToLog([string]$Title,$Result,[string]$Log){
  if([string]::IsNullOrWhiteSpace($Log)){return}
  Add-Content -LiteralPath $Log -Value ""
  Add-Content -LiteralPath $Log -Value ("===== {0} =====" -f $Title)
  if(-not [string]::IsNullOrWhiteSpace($Result.text)){Add-Content -LiteralPath $Log -Value $Result.text}
  Add-Content -LiteralPath $Log -Value ("exit=" + $Result.rc)
}
function RecoverWorkerSshTransport([string]$Name,[string]$Log){
  if($Name -ne "worker"){return $false}
  Write-Host "Persistent worker SSH banner/communicator failure detected. Restarting the compute-only worker VM without provisioning..." -ForegroundColor Yellow
  if(-not [string]::IsNullOrWhiteSpace($Log)){Add-Content -LiteralPath $Log -Value "";Add-Content -LiteralPath $Log -Value "===== WORKER SSH LIFECYCLE RECOVERY ====="}

  # First use Vagrant's normal reload lifecycle. --no-provision is mandatory so
  # recovery cannot recursively run AIM OS provisioners while the communicator is unhealthy.
  $reload=CaptureVagrant -CommandArgs @("reload",$Name,"--no-provision")
  if(-not [string]::IsNullOrWhiteSpace($reload.text)){Write-Host $reload.text}
  WriteVagrantResultToLog "vagrant reload $Name --no-provision" $reload $Log
  if(WaitForVagrantSsh $Name 10){Write-Host "$Name SSH recovered after Vagrant reload." -ForegroundColor Green;return $true}

  # Worker nodes contain no authoritative coordinator state. If normal reload cannot
  # recover a wedged SSH server, perform one provider-level power cycle. Never do this
  # automatically to the coordinator.
  Write-Host "Normal worker reload did not restore SSH. Performing one worker-only forced power cycle; no VM is destroyed and no provisioning runs during restart." -ForegroundColor Yellow
  $halt=CaptureVagrant -CommandArgs @("halt",$Name,"--force")
  if(-not [string]::IsNullOrWhiteSpace($halt.text)){Write-Host $halt.text}
  WriteVagrantResultToLog "vagrant halt $Name --force" $halt $Log
  if($halt.rc -ne 0 -and (State $Name) -eq "running"){return $false}

  $up=CaptureVagrant -CommandArgs @("up",$Name,"--provider=virtualbox","--no-provision","--no-destroy-on-error")
  if(-not [string]::IsNullOrWhiteSpace($up.text)){Write-Host $up.text}
  WriteVagrantResultToLog "vagrant up $Name --provider=virtualbox --no-provision --no-destroy-on-error" $up $Log
  if($up.rc -ne 0){return $false}
  if(WaitForVagrantSsh $Name 12){Write-Host "$Name SSH recovered after worker-only power cycle." -ForegroundColor Green;return $true}
  return $false
}
function AppendTransportDiagnostics([string]$Name,[string]$Log){
  Add-Content -LiteralPath $Log -Value ""
  Add-Content -LiteralPath $Log -Value "===== HOST-SIDE VAGRANT TRANSPORT DIAGNOSTICS: $Name ====="
  $r=CaptureVagrant -CommandArgs @("status",$Name)
  Add-Content -LiteralPath $Log -Value "> vagrant status $Name"
  if(-not [string]::IsNullOrWhiteSpace($r.text)){Add-Content -LiteralPath $Log -Value $r.text}
  Add-Content -LiteralPath $Log -Value ("exit=" + $r.rc)
  $r=CaptureVagrant -CommandArgs @("ssh-config",$Name)
  Add-Content -LiteralPath $Log -Value "> vagrant ssh-config $Name"
  if(-not [string]::IsNullOrWhiteSpace($r.text)){Add-Content -LiteralPath $Log -Value $r.text}
  Add-Content -LiteralPath $Log -Value ("exit=" + $r.rc)
  $r=CaptureVagrant -CommandArgs @("port",$Name,"--guest","22")
  Add-Content -LiteralPath $Log -Value "> vagrant port $Name --guest 22"
  if(-not [string]::IsNullOrWhiteSpace($r.text)){Add-Content -LiteralPath $Log -Value $r.text}
  Add-Content -LiteralPath $Log -Value ("exit=" + $r.rc)
  $p=ProbeVagrantSsh $Name
  Add-Content -LiteralPath $Log -Value ("direct_ssh_endpoint=" + $p.endpoint)
  Add-Content -LiteralPath $Log -Value ("direct_ssh_ready=" + $p.ready)
  if(-not [string]::IsNullOrWhiteSpace([string]$p.text)){Add-Content -LiteralPath $Log -Value ("direct_ssh_probe=" + [string]$p.text)}
}
function InvokeVagrantSshCommand([string]$Name,[string]$Command,[string]$Label,[int]$Attempts=3,[bool]$RetryNonZero=$false){
  for($attempt=1;$attempt -le $Attempts;$attempt++){
    if(-not(WaitForVagrantSsh $Name 4)){
      if($attempt -lt $Attempts){Write-Host "${Label}: $Name SSH readiness failed; retrying command attempt $($attempt+1)/$Attempts." -ForegroundColor Yellow;continue}
      $script:LastVagrantSshCommandResult=@{rc=255;text=([string]$script:LastSshProbe.text);lines=@()}
      return $false
    }
    $r=CaptureVagrant -CommandArgs @("ssh",$Name,"-c",$Command)
    $script:LastVagrantSshCommandResult=$r
    if(-not [string]::IsNullOrWhiteSpace($r.text)){Write-Host $r.text}
    if($r.rc -eq 0){return $true}
    if((IsTransientSshTransportFailure $r.text) -and $attempt -lt $Attempts){
      $delay=[Math]::Min(10*$attempt,20)
      Write-Host "${Label}: transient $Name SSH transport failure on attempt $attempt/$Attempts; retrying in $delay seconds." -ForegroundColor Yellow
      Start-Sleep -Seconds $delay
      continue
    }
    if($RetryNonZero -and $attempt -lt $Attempts){
      $delay=[Math]::Min(5*$attempt,10)
      Write-Host "${Label}: guest validation has not converged (attempt $attempt/$Attempts); retrying in $delay seconds." -ForegroundColor Yellow
      Start-Sleep -Seconds $delay
      continue
    }
    return $false
  }
  return $false
}
function GuestDiagnostics([string]$Name,[string]$Log){
  Write-Host ""; Write-Host "==> Collecting $Name diagnostics" -ForegroundColor Yellow
  $p=ProbeVagrantSsh $Name
  if($p.ready){
    $cmd="sudo -n sh -c 'echo --- systemd ---; systemctl --no-pager --full status aim-mesh-coordinator.service aim-mesh-agent.service aim-os-ha-supervisor.service 2>&1 || true; echo --- journal ---; journalctl -u aim-mesh-coordinator.service -u aim-mesh-agent.service -n 180 --no-pager 2>&1 || true; echo --- resources ---; df -h 2>&1 || true; free -m 2>&1 || true; echo --- network ---; ip -brief address 2>&1 || true; ip route 2>&1 || true; echo --- ssh ---; systemctl --no-pager --full status ssh.service sshd.service 2>&1 || true; journalctl -u ssh.service -u sshd.service -n 80 --no-pager 2>&1 || true'"
    $r=CaptureVagrant -CommandArgs @("ssh",$Name,"-c",$cmd)
    if(-not [string]::IsNullOrWhiteSpace($r.text)){Write-Host $r.text; Add-Content -LiteralPath $Log -Value ""; Add-Content -LiteralPath $Log -Value "===== GUEST DIAGNOSTICS: $Name ====="; Add-Content -LiteralPath $Log -Value $r.text}
  } else {
    Add-Content -LiteralPath $Log -Value "Guest diagnostics skipped because SSH protocol/authentication is unavailable."
  }
  AppendTransportDiagnostics $Name $Log
}
function GetGuestProvisionFailureSummary([string]$Text){
  if([string]::IsNullOrWhiteSpace($Text)){return @()}
  $items=New-Object System.Collections.ArrayList
  foreach($line in ($Text -split "`r?`n")){
    $clean=$line.Trim()
    # Vagrant prefixes guest stdout/stderr with the machine name (for example
    # "worker: Exit code : 1"). Normalize that transport decoration before
    # matching the provisioner's structured failure fields.
    if($clean -match '(?i)^(?:==>\s*)?(worker|coordinator):\s*(.*)$'){$clean=$Matches[2].Trim()}
    if($clean -match '(?i)^(AIM OS 0\.8\.1 WINDOWS VM PROVISIONING FAILURE|\s*(Exit code|Role|Line|Command)\s*:|ERROR:\s+|CMake Error|FAILED:|fatal error:|ninja:.*(?:failed|stopped)|gmake(?:\[[0-9]+\])?:.*Error|Killed(?:\s|$)|Out of memory|No space left on device|Could NOT find|Could not resolve host|SSL certificate problem|Network is unreachable|Stale or corrupt .+ payload|.*fingerprint mismatch)'){
      if(-not [string]::IsNullOrWhiteSpace($clean) -and -not $items.Contains($clean)){[void]$items.Add($clean)}
    }
  }
  return @($items | Select-Object -Last 16)
}

function GetGuestValidationFailureSummary([string]$Text){
  if([string]::IsNullOrWhiteSpace($Text)){return @()}
  $items=New-Object System.Collections.ArrayList
  foreach($line in ($Text -split "`r?`n")){
    $clean=$line.Trim()
    if($clean -match '(?i)^(?:==>\s*)?(worker|coordinator):\s*(.*)$'){$clean=$Matches[2].Trim()}
    if($clean -match '(?i)(AIM_OS_V081_CHECK_FAILED|cluster contract mismatch|coordinator runtime contract mismatch|AssertionError|Traceback|curl:\s|HTTP/|not found|inactive|permission denied|timed out|timeout|certificate|mTLS|NoNewPrivileges|runtime layout|unresolved dependencies|worker inventory|Approved \+ Online)'){
      if(-not [string]::IsNullOrWhiteSpace($clean) -and -not $items.Contains($clean)){[void]$items.Add($clean)}
    }
  }
  if($items.Count -eq 0){
    foreach($line in (($Text -split "`r?`n") | Select-Object -Last 12)){
      $clean=$line.Trim();if($clean -and -not $items.Contains($clean)){[void]$items.Add($clean)}
    }
  }
  return @($items | Select-Object -Last 16)
}
function LastValidationDetail(){
  $r=$script:LastVagrantSshCommandResult
  if($null -eq $r){return 'no guest validation output was captured'}
  $items=@(GetGuestValidationFailureSummary ([string]$r.text))
  if($items.Count -eq 0){return ("guest validation exited " + $r.rc + " without a structured failure marker")}
  return ($items -join ' | ')
}
function Get-ShellSha256Constant([string]$ScriptPath,[string]$Name){
  $Text=Get-Content -LiteralPath $ScriptPath -Raw
  $Match=[Regex]::Match($Text,'(?m)^\s*'+[Regex]::Escape($Name)+'="([0-9a-fA-F]{64})"\s*$')
  if(-not $Match.Success){throw "Release integrity constant $Name was not found in $ScriptPath"}
  return $Match.Groups[1].Value.ToLowerInvariant()
}
function Get-ShellStringConstant([string]$ScriptPath,[string]$Name){
  $Text=Get-Content -LiteralPath $ScriptPath -Raw
  $Match=[Regex]::Match($Text,'(?m)^\s*'+[Regex]::Escape($Name)+'="([^"]+)"\s*$')
  if(-not $Match.Success){throw "Release string constant $Name was not found in $ScriptPath"}
  return $Match.Groups[1].Value
}
function FileShaOrMissing([string]$Path){
  if(-not(Test-Path -LiteralPath $Path -PathType Leaf)){return 'missing'}
  return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
}
function Copy-VerifiedAtomic([string]$Source,[string]$Destination,[string]$Expected,[string]$Label){
  $Dir=Split-Path -Parent $Destination
  if(-not(Test-Path -LiteralPath $Dir -PathType Container)){New-Item -ItemType Directory -Path $Dir -Force|Out-Null}
  $Leaf=Split-Path -Leaf $Destination
  $Tmp=Join-Path $Dir (".{0}.{1}.tmp" -f $Leaf,[guid]::NewGuid().ToString('N'))
  try{
    Copy-Item -LiteralPath $Source -Destination $Tmp -Force
    $Hash=FileShaOrMissing $Tmp
    if($Hash -ne $Expected){throw "${Label} temporary copy integrity mismatch: expected=$Expected actual=$Hash"}
    Move-Item -LiteralPath $Tmp -Destination $Destination -Force
    $Hash=FileShaOrMissing $Destination
    if($Hash -ne $Expected){throw "${Label} staged integrity mismatch: expected=$Expected actual=$Hash path=$Destination"}
  } finally {if(Test-Path -LiteralPath $Tmp -PathType Leaf){Remove-Item -LiteralPath $Tmp -Force -ErrorAction SilentlyContinue}}
}
function EnsureReleaseTransport([string]$Target,[string]$Provisioner){
  $Revision=Get-ShellStringConstant $Provisioner 'PACKAGING_REVISION'
  if($Revision -notmatch '^v[0-9]+$'){throw "Invalid packaging revision in provisioner: $Revision"}
  $ExpectedMesh=Get-ShellSha256Constant $Provisioner 'EXPECTED_MESH_PAYLOAD_SHA256'
  $ExpectedShared=Get-ShellSha256Constant $Provisioner 'EXPECTED_SHARED_CORE_SHA256'
  $RevisionRoot=Join-Path $Target (".aim-os-release\0.8.1\{0}\payload" -f $Revision)
  $GenericRoot=Join-Path $Target '.aim-os-release\0.8.1\payload'
  $CompatRoot=Join-Path $Target 'aim-os\payload'
  $Roots=@($RevisionRoot,$GenericRoot,$CompatRoot)
  $SourceRoot=$null;$Details=New-Object System.Collections.ArrayList
  foreach($Root in $Roots){
    $Mesh=Join-Path $Root 'AIM-Mesh-v0.15.2-fabric-identity-recovery.zip'
    $Shared=Join-Path $Root 'aim-os-shared-core-v08.zip'
    $MeshHash=FileShaOrMissing $Mesh;$SharedHash=FileShaOrMissing $Shared
    [void]$Details.Add(("{0}[mesh={1},shared={2}]" -f $Root,$MeshHash,$SharedHash))
    if(-not $SourceRoot -and $MeshHash -eq $ExpectedMesh -and $SharedHash -eq $ExpectedShared){$SourceRoot=$Root}
  }
  if(-not $SourceRoot){
    throw ("No coherent AIM OS {0} payload pair matches the staged provisioner before Vagrant starts. Expected mesh={1} shared={2}. Candidates: {3}. Re-run Install-Windows.ps1 -RepairNow from the extracted {0} release." -f $Revision,$ExpectedMesh,$ExpectedShared,($Details -join '; '))
  }
  $SourceMesh=Join-Path $SourceRoot 'AIM-Mesh-v0.15.2-fabric-identity-recovery.zip'
  $SourceShared=Join-Path $SourceRoot 'aim-os-shared-core-v08.zip'
  $RevisionMesh=Join-Path $RevisionRoot 'AIM-Mesh-v0.15.2-fabric-identity-recovery.zip'
  $RevisionShared=Join-Path $RevisionRoot 'aim-os-shared-core-v08.zip'
  if($SourceRoot -ne $RevisionRoot -or (FileShaOrMissing $RevisionMesh) -ne $ExpectedMesh -or (FileShaOrMissing $RevisionShared) -ne $ExpectedShared){
    Write-Host "Revision-scoped release transport is missing/stale; self-healing it from exact-hash source: $SourceRoot" -ForegroundColor Yellow
    Copy-VerifiedAtomic $SourceMesh $RevisionMesh $ExpectedMesh "$Revision AIM Mesh transport"
    Copy-VerifiedAtomic $SourceShared $RevisionShared $ExpectedShared "$Revision shared-core transport"
  }
  Write-Host "Release transport preflight OK: $RevisionRoot" -ForegroundColor DarkGray
  Write-Host "  mesh=$ExpectedMesh" -ForegroundColor DarkGray
  Write-Host "  shared=$ExpectedShared" -ForegroundColor DarkGray
  return [pscustomobject]@{Revision=$Revision;Root=$RevisionRoot;ExpectedMesh=$ExpectedMesh;ExpectedShared=$ExpectedShared}
}
function GetGuestAdvertiseAddress([string]$Name,[int]$Attempts=3){
  # Keep the remote command deliberately free of nested sh -c quoting and pipelines.
  # Windows PowerShell -> vagrant -> ssh argv translation can otherwise turn an
  # otherwise valid guest read into an empty result even after provisioning succeeded.
  # Only the requested key is returned; all validation remains host-side and fail-closed.
  $cmd='sudo -n grep -m 1 ^AIM_ADVERTISE_HOST= /etc/aim-mesh/aim.env'
  $script:LastAdvertiseReadbackDetail='not attempted'
  for($attempt=1;$attempt -le $Attempts;$attempt++){
    $attemptDetail=$null
    $r=CaptureVagrant -CommandArgs @('ssh',$Name,'-c',$cmd)
    if($r.rc -eq 0){
      foreach($line in ($r.text -split "`r?`n")){
        # Vagrant may prefix guest output (for example "==> coordinator:"). Match
        # the keyed value anywhere on the line instead of depending on output position.
        if($line -notmatch 'AIM_ADVERTISE_HOST=([0-9]{1,3}(?:\.[0-9]{1,3}){3})(?:\s|$)'){continue}
        $value=$Matches[1]
        $ip=$null
        if([System.Net.IPAddress]::TryParse($value,[ref]$ip) -and $ip.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork -and -not [System.Net.IPAddress]::IsLoopback($ip)){
          $bytes=$ip.GetAddressBytes()
          $unsafe=($value -eq '0.0.0.0' -or $value -eq '10.0.2.15' -or ($bytes[0] -eq 169 -and $bytes[1] -eq 254) -or $bytes[0] -ge 224)
          if(-not $unsafe){
            $script:LastAdvertiseReadbackDetail="validated $Name AIM_ADVERTISE_HOST=$value on attempt $attempt/$Attempts"
            return $value
          }
          $attemptDetail="$Name returned unsafe AIM_ADVERTISE_HOST=$value on attempt $attempt/$Attempts"
        } else {
          $attemptDetail="$Name returned an invalid AIM_ADVERTISE_HOST candidate '$value' on attempt $attempt/$Attempts"
        }
      }
      if([string]::IsNullOrWhiteSpace($attemptDetail)){
        $preview=($r.text -replace "`r?`n",' | ').Trim()
        if($preview.Length -gt 240){$preview=$preview.Substring(0,240)+'...'}
        if([string]::IsNullOrWhiteSpace($preview)){$preview='<empty output>'}
        $attemptDetail="$Name readback returned no valid AIM_ADVERTISE_HOST record on attempt $attempt/$Attempts; output=$preview"
      }
      $script:LastAdvertiseReadbackDetail=$attemptDetail
    } else {
      $preview=($r.text -replace "`r?`n",' | ').Trim()
      if($preview.Length -gt 240){$preview=$preview.Substring(0,240)+'...'}
      if([string]::IsNullOrWhiteSpace($preview)){$preview='<empty output>'}
      $script:LastAdvertiseReadbackDetail="$Name AIM_ADVERTISE_HOST readback failed on attempt $attempt/$Attempts (vagrant ssh exit $($r.rc)); output=$preview"
    }
    if($attempt -lt $Attempts){Start-Sleep -Seconds ([Math]::Min(2*$attempt,4))}
  }
  return $null
}
function StageCoordinatorAddress([string]$Address,$TransportInfo){
  if([string]::IsNullOrWhiteSpace($Address)){throw 'Cannot stage an empty coordinator address for worker repair.'}
  $Path=Join-Path $TransportInfo.Root 'coordinator-host.txt'
  [IO.File]::WriteAllText($Path,$Address+"`n",[Text.UTF8Encoding]::new($false))
  Write-Host "Staged current coordinator address for worker convergence: $Address" -ForegroundColor DarkGray
}
function InvokeProvision([string]$Name,[string]$Label,[string]$LogDir,[string]$Secret){
  Step $Label
  if(-not(Test-Path -LiteralPath $LogDir -PathType Container)){New-Item -ItemType Directory -Path $LogDir -Force|Out-Null}
  $stamp=Get-Date -Format "yyyyMMdd-HHmmss"
  $log=Join-Path $LogDir ("vagrant-provision-{0}-{1}.log" -f $Name,$stamp)
  Set-Content -LiteralPath $log -Value "AIM OS 0.8.1 Vagrant provision log for $Name" -Encoding UTF8
  $maxAttempts=3
  $workerRecoveryUsed=$false
  for($attempt=1;$attempt -le $maxAttempts;$attempt++){
    Add-Content -LiteralPath $log -Value ""
    Add-Content -LiteralPath $log -Value ("===== PROVISION ATTEMPT {0}/{1} =====" -f $attempt,$maxAttempts)
    $ready=WaitForVagrantSsh $Name 4
    if(-not $ready -and $Name -eq "worker" -and $script:LastSshProbe.transport -and -not $workerRecoveryUsed){
      $workerRecoveryUsed=$true
      $ready=RecoverWorkerSshTransport $Name $log
    }
    if(-not $ready){
      $msg="$Name did not complete the SSH protocol handshake before provision attempt $attempt/$maxAttempts."
      Write-Host $msg -ForegroundColor Yellow
      Add-Content -LiteralPath $log -Value $msg
      if($attempt -lt $maxAttempts){Start-Sleep -Seconds ([Math]::Min(8*$attempt,16));continue}
      GuestDiagnostics $Name $log
      throw "AIM OS 0.8 $Name SSH transport did not become ready after $maxAttempts attempts. Full Vagrant log: $log"
    }
    $attemptLines=New-Object System.Collections.ArrayList
    $saved=$ErrorActionPreference
    try {
      # Do not let Windows PowerShell 5.1 convert Vagrant stderr into a terminating
      # NativeCommandError before we can read $LASTEXITCODE and classify transport faults.
      $ErrorActionPreference="Continue"
      & vagrant provision $Name 2>&1 | ForEach-Object {
        $line=NativeLine $_
        if(-not [string]::IsNullOrEmpty($Secret)){$line=$line.Replace($Secret,"<redacted>")}
        [void]$attemptLines.Add($line)
        $line
      } | Tee-Object -FilePath $log -Append
      $rc=$LASTEXITCODE
    } finally { $ErrorActionPreference=$saved }
    $text=($attemptLines -join [Environment]::NewLine)
    if($rc -eq 0){Write-Host "Provision log: $log" -ForegroundColor DarkGray;return}
    $failureSummary=@(GetGuestProvisionFailureSummary $text)
    if($failureSummary.Count -gt 0){
      Write-Host "Guest provision failure summary:" -ForegroundColor Red
      $failureSummary | ForEach-Object { Write-Host ("  " + $_) -ForegroundColor Red }
      Add-Content -LiteralPath $log -Value ""
      Add-Content -LiteralPath $log -Value "===== PROVISION FAILURE SUMMARY ====="
      $failureSummary | ForEach-Object { Add-Content -LiteralPath $log -Value $_ }
    }
    $transport=(IsTransientSshTransportFailure $text) -and -not(IsGuestProvisionFailure $text)
    if($transport -and $Name -eq "worker" -and -not $workerRecoveryUsed){
      $workerRecoveryUsed=$true
      if(RecoverWorkerSshTransport $Name $log){
        $notice="Recovered worker Vagrant SSH transport after provision transport failure; retrying provisioning."
        Write-Host $notice -ForegroundColor Green;Add-Content -LiteralPath $log -Value $notice
        continue
      }
    }
    if($transport -and $attempt -lt $maxAttempts){
      $delay=[Math]::Min(10*$attempt,20)
      $notice="Transient Vagrant SSH transport failure detected for $Name (attempt $attempt/$maxAttempts). Guest provisioning did not report a command failure; retrying after $delay seconds."
      Write-Host $notice -ForegroundColor Yellow
      Add-Content -LiteralPath $log -Value $notice
      Start-Sleep -Seconds $delay
      continue
    }
    GuestDiagnostics $Name $log
    if($transport){throw "AIM OS 0.8 $Name provisioning could not start because Vagrant SSH transport failed after $maxAttempts attempts. Full Vagrant log: $log"}
    $summaryText=if($failureSummary.Count -gt 0){$failureSummary -join ' | '}else{'guest command returned non-zero without a structured failure banner'}
    throw "AIM OS 0.8 $Name provisioning failed (exit $rc). Guest failure: $summaryText. Full Vagrant log: $log"
  }
}
$TargetWindowsDirectory=(Resolve-Path -LiteralPath $TargetWindowsDirectory).Path
if(-not(Test-Path -LiteralPath (Join-Path $TargetWindowsDirectory "Vagrantfile") -PathType Leaf)){throw "Vagrantfile not found in AIM OS target: $TargetWindowsDirectory"}
$PackageWindows=Split-Path -Parent $MyInvocation.MyCommand.Path
$ProvisionerPath=Join-Path $TargetWindowsDirectory "provision-windows-vm.sh"
if(-not(Test-Path -LiteralPath $ProvisionerPath -PathType Leaf)){throw "Staged Windows provisioner missing: $ProvisionerPath"}
Step "Preflighting revision-scoped AIM OS release transport"
$ReleaseTransportInfo=EnsureReleaseTransport $TargetWindowsDirectory $ProvisionerPath
Push-Location $TargetWindowsDirectory
try {
  Step "Starting AIM-Nano VM units as needed"; EnsureRunning "coordinator"; EnsureRunning "worker"
  $LogDir=Join-Path $TargetWindowsDirectory ".aim-os-repair-logs"
  InvokeProvision "coordinator" "Upgrading coordinator to AIM Mesh 0.15.2 + AIM OS 0.8.1" $LogDir $AdminKey
  $CoordinatorAdvertise=GetGuestAdvertiseAddress "coordinator"
  if(-not $CoordinatorAdvertise){throw ("Coordinator provisioning completed but AIM_ADVERTISE_HOST could not be read/validated. Refusing to reprovision the worker against a guessed coordinator address. Readback: " + $script:LastAdvertiseReadbackDetail)}
  StageCoordinatorAddress $CoordinatorAdvertise $ReleaseTransportInfo
  InvokeProvision "worker" "Upgrading worker to secure compute fabric" $LogDir $AdminKey
  Step "Validating coordinator-to-worker mTLS control path"
  if(-not(WaitForVagrantSsh "coordinator" 4)){throw "Coordinator SSH transport is not ready for mTLS validation."}
  $WorkerAdvertise=GetGuestAdvertiseAddress "worker"
  if(-not $WorkerAdvertise){throw ("Worker provisioning completed but AIM_ADVERTISE_HOST could not be read/validated for the mTLS self-test. Readback: " + $script:LastAdvertiseReadbackDetail)}
  # Validate the actual currently configured worker address instead of the historical
  # Developer Preview 192.168.56.11 default. This remains correct after DHCP/static
  # reconfiguration through the cluster-aware Network page.
  $WorkerFabricUrl="https://${WorkerAdvertise}:7811/aim/v05/node/status"
  $mtls="sudo -n -u aimmesh env AIM_MESH_STATE_DIR=/var/lib/aim-mesh /opt/aim-mesh/.venv/bin/python -m aim_mesh.fabric_selftest --url $WorkerFabricUrl --env-file /etc/aim-mesh/aim.env"
  if(-not(InvokeVagrantSshCommand "coordinator" $mtls "Coordinator mTLS validation" 3 $true)){throw ("Coordinator mTLS path to worker failed at $WorkerFabricUrl. Guest validation: " + (LastValidationDetail))}
  Step "Validating coordinator symbiotic fabric"
  $vf=Join-Path $PackageWindows "verify-aim-os-v08.sh";if(-not(Test-Path $vf)){$vf=Join-Path $TargetWindowsDirectory "verify-aim-os-v08.sh"}
  $txt=Get-Content -LiteralPath $vf -Raw;$b64=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($txt));$cmd="printf '%s' '$b64' | base64 -d | bash";if(-not(InvokeVagrantSshCommand "coordinator" $cmd "Coordinator contract validation" 3 $true)){throw ("AIM OS 0.8 coordinator validation failed. Guest validation: " + (LastValidationDetail))}
  Step "Validating worker compute-only mTLS plane"
  if(-not(WaitForVagrantSsh "worker" 4)){
    if(-not $script:LastSshProbe.transport){throw "Worker SSH reached the protocol layer but authentication/readiness failed; refusing VM lifecycle recovery because this is not a banner/transport fault."}
    if(-not(RecoverWorkerSshTransport "worker" (Join-Path $LogDir "worker-validation-ssh-recovery.log"))){throw "Worker SSH transport is not ready for validation."}
  }
  $wv=Join-Path $PackageWindows "verify-worker-v08.sh";if(-not(Test-Path $wv)){$wv=Join-Path $TargetWindowsDirectory "verify-worker-v08.sh"}
  $wt=Get-Content -LiteralPath $wv -Raw;$wb=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($wt));$wcmd="printf '%s' '$wb' | base64 -d | sudo -n bash";if(-not(InvokeVagrantSshCommand "worker" $wcmd "Worker contract validation" 3 $true)){throw ("AIM OS 0.8 worker validation failed. Guest validation: " + (LastValidationDetail))}
  Step "Final Vagrant state";& vagrant status
  Write-Host "";Write-Host "AIM OS 0.8.1 Commercial Symbiotic Fabric upgrade completed successfully." -ForegroundColor Green;Write-Host ("Control Center: http://{0}:7800/control" -f $CoordinatorAdvertise) -ForegroundColor Cyan
}
finally {Pop-Location}
