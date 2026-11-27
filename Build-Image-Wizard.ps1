#requires -version 5.1
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$ErrorActionPreference='Stop'
$form=New-Object Windows.Forms.Form
$form.Text='AIM OS Image Builder - HF26';$form.Size=New-Object Drawing.Size(690,530);$form.StartPosition='CenterScreen'
$fields=@{}
function Add-Field($Name,$Label,$Y,$Default='',$Secret=$false){
 $labelControl=New-Object Windows.Forms.Label;$labelControl.Text=$Label;$labelControl.Location=New-Object Drawing.Point(20,$Y);$labelControl.Size=New-Object Drawing.Size(205,22);$form.Controls.Add($labelControl)
 $textControl=New-Object Windows.Forms.TextBox;$textControl.Text=$Default;$textControl.Location=New-Object Drawing.Point(225,$Y);$textControl.Size=New-Object Drawing.Size(400,24);$textControl.UseSystemPasswordChar=$Secret;$form.Controls.Add($textControl);$fields[$Name]=$textControl
}
Add-Field 'iso' 'Debian amd64 minimal ISO' 25
Add-Field 'output' 'Output ISO' 65
Add-Field 'timezone' 'Timezone' 105 'America/New_York'
Add-Field 'compute' 'Offline compute package cache' 145 'vulkan'
$computeHelp=New-Object Windows.Forms.Label
$computeHelp.Text='cpu = CPU cache; vulkan = CPU + Vulkan; cuda = CPU + Vulkan + CUDA. All nodes independently detect and qualify their GPUs.'
$computeHelp.Location=New-Object Drawing.Point(225,172);$computeHelp.Size=New-Object Drawing.Size(425,40);$form.Controls.Add($computeHelp)
Add-Field 'disk' 'Install disk or auto-single' 220 'auto-single'
Add-Field 'password' 'Unique root password' 260 '' $true
Add-Field 'repeat' 'Repeat password' 300 '' $true
$browse=New-Object Windows.Forms.Button;$browse.Text='Browse ISO';$browse.Location=New-Object Drawing.Point(20,340)
$browse.Add_Click({$d=New-Object Windows.Forms.OpenFileDialog;$d.Filter='Debian ISO|*.iso';if($d.ShowDialog() -eq 'OK'){$fields['iso'].Text=$d.FileName;$fields['output'].Text=Join-Path ([IO.Path]::GetDirectoryName($d.FileName)) 'AIM-OS-v65-amd64.iso'}});$form.Controls.Add($browse)
$notice=New-Object Windows.Forms.Label;$notice.Text='The installer erases the target disk. auto-single stops on ambiguous disks.';$notice.Location=New-Object Drawing.Point(20,386);$notice.Size=New-Object Drawing.Size(620,35);$form.Controls.Add($notice)
$build=New-Object Windows.Forms.Button;$build.Text='Build image';$build.Location=New-Object Drawing.Point(460,434);$build.Size=New-Object Drawing.Size(150,30);$form.Controls.Add($build)
$script:ready=$false
$build.Add_Click({
 if(!(Test-Path -LiteralPath $fields['iso'].Text -PathType Leaf)){[Windows.Forms.MessageBox]::Show('Choose the Debian ISO.');return}
 if($fields['compute'].Text -notin @('cpu','vulkan','cuda')){[Windows.Forms.MessageBox]::Show('Compute bundle must be cpu, vulkan or cuda.');return}
 if($fields['password'].Text.Length -lt 12 -or $fields['password'].Text -cne $fields['repeat'].Text){[Windows.Forms.MessageBox]::Show('Use a matching password of at least 12 characters.');return}
 if([string]::IsNullOrWhiteSpace($fields['output'].Text)){return}
 $script:ready=$true;$form.Close()
})
[void]$form.ShowDialog()
if(!$script:ready){exit 0}
try{
 $env:AIM_ROOT_PASSWORD=$fields['password'].Text
 $settings=@{DebianIso=$fields['iso'].Text;OutputIso=$fields['output'].Text;Timezone=$fields['timezone'].Text;ComputeBundle=$fields['compute'].Text;InstallDisk=$fields['disk'].Text}
 & (Join-Path $PSScriptRoot 'Build-AIMOS-ISO-Windows.ps1') @settings
 if($LASTEXITCODE -ne 0){throw 'Image build did not complete.'}
}catch{Write-Error $_;exit 1}finally{$env:AIM_ROOT_PASSWORD=$null;$fields['password'].Clear();$fields['repeat'].Clear()}
