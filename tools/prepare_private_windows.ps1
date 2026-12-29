<#
Run MANUALLY in an elevated PowerShell, AFTER closing the AI agent session.
Never run this from the agent. Does not create accounts, change global settings,
copy an archive, install models, modify existing directories, or start a server.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$PrivateRoot,
    [Parameter(Mandatory=$true)][string]$ProcessorAccount,
    [Parameter(Mandatory=$true)][string]$AgentAccount
)
$ErrorActionPreference = 'Stop'
$processorSid = ([System.Security.Principal.NTAccount]::new($ProcessorAccount)).Translate([System.Security.Principal.SecurityIdentifier])
$agentSid = ([System.Security.Principal.NTAccount]::new($AgentAccount)).Translate([System.Security.Principal.SecurityIdentifier])
if ($processorSid.Value -eq $agentSid.Value) { throw 'Separate accounts are required.' }
$targetRoot = [System.IO.Path]::GetFullPath($PrivateRoot)
if (-not [System.IO.Path]::IsPathRooted($PrivateRoot) -or $targetRoot -eq [System.IO.Path]::GetPathRoot($targetRoot)) {
    throw 'Choose a new absolute directory, not a drive root.'
}
if (Test-Path -LiteralPath $targetRoot) { throw 'Target already exists. Choose a NEW directory; nothing has been changed.' }
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run this one-time setup as Administrator.' }

# Prepare empty directories before any archive is copied.
New-Item -ItemType Directory -Path $targetRoot | Out-Null
foreach ($relative in @('data\raw\Chat Export','data\database','data\processed','data\synthetic','reports\private','reports\shareable')) {
    New-Item -ItemType Directory -Path (Join-Path $targetRoot $relative) -Force | Out-Null
}
$policy = @{ agent_sid = $agentSid.Value; processor_sid = $processorSid.Value; version = 1; requires_agent_session_ended = $true }
$policy | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $targetRoot '.rda-isolation.json') -Encoding UTF8
$configText = @'
data_dir: data
reports_dir: reports
model: qwen2.5-coder:7b
num_ctx: 8192
num_predict: 1200
temperature: 0.1
seed: 42
request_timeout: 300
session_minutes: 15
gap_hours: 6
overlap_messages: 2
max_episode_bytes: 1800
period: month
timezone: Europe/Kyiv
mode: private
'@
Set-Content -LiteralPath (Join-Path $targetRoot 'config.yaml') -Value $configText -Encoding UTF8

# Remove inherited permissions. Explicit agent DENY also applies if that account
# belongs to Administrators; an elevated administrator can still take ownership.
$acl = [System.Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true, $false)
$inherit = [System.Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit'
$propagate = [System.Security.AccessControl.PropagationFlags]::None
$full = [System.Security.AccessControl.FileSystemRights]::FullControl
$acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($agentSid, $full, $inherit, $propagate, 'Deny'))
$acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($processorSid, $full, $inherit, $propagate, 'Allow'))
$systemSid = [System.Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($systemSid, $full, $inherit, $propagate, 'Allow'))
$acl.SetOwner($processorSid)
# Set ownership on the known, still-empty layout before denying the setup account.
# No archive is enumerated: setup rejects pre-existing roots.
foreach ($relative in @('data','data\raw','data\raw\Chat Export','data\database','data\processed','data\synthetic','reports','reports\private','reports\shareable','config.yaml','.rda-isolation.json')) {
    $childPath = Join-Path $targetRoot $relative
    $childAcl = Get-Acl -LiteralPath $childPath
    $childAcl.SetOwner($processorSid)
    Set-Acl -LiteralPath $childPath -AclObject $childAcl
}
Set-Acl -LiteralPath $targetRoot -AclObject $acl
Write-Output 'Prepared empty private storage with separate-account ACLs. No archive was accessed.'
Write-Output 'Verify denied access using the agent account BEFORE copying any archive. Administrators can bypass ACLs by taking ownership.'
