<#
.SYNOPSIS
  Validate the customer onboarding Terraform module on Windows (fmt, init -backend=false,
  validate, tflint) in a throwaway copy, using the offline provider mirror when present.
#>
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot

function Resolve-Tool([string]$EnvName, [string]$Local, [string]$Name) {
  $override = [Environment]::GetEnvironmentVariable($EnvName)
  if ($override -and (Test-Path $override)) { return $override }
  if (Test-Path $Local) { return $Local }
  $cmd = Get-Command $Name -ErrorAction SilentlyContinue
  if ($null -ne $cmd) { return $cmd.Source }
  return $null
}

$terraform = Resolve-Tool 'SNIPOPS_TERRAFORM_BIN' (Join-Path $Root '.tools\terraform\terraform.exe') 'terraform'
if ($null -eq $terraform) { throw 'terraform not found' }
$tflint = Resolve-Tool 'SNIPOPS_TFLINT_BIN' (Join-Path $Root '.tools\tflint\tflint.exe') 'tflint'
$mirror = Join-Path $Root '.tools\tf-providers-mirror'

$work = Join-Path ([IO.Path]::GetTempPath()) ("snipops-tfvalidate-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory $work | Out-Null
try {
  Copy-Item (Join-Path $Root 'infra\customer-iam-module.tf') $work
  Push-Location $work
  try {
    $initArgs = @('init', '-backend=false', '-input=false', '-no-color')
    if (Test-Path $mirror) { $initArgs += "-plugin-dir=$mirror" }
    Write-Host '==> terraform fmt';      & $terraform fmt -check -diff;  if ($LASTEXITCODE -ne 0) { throw 'terraform fmt failed' }
    Write-Host '==> terraform init';     & $terraform @initArgs | Out-Null; if ($LASTEXITCODE -ne 0) { throw 'terraform init failed' }
    Write-Host '==> terraform validate'; & $terraform validate -no-color; if ($LASTEXITCODE -ne 0) { throw 'terraform validate failed' }
    if ($null -ne $tflint) {
      Write-Host '==> tflint'; & $tflint --no-color; if ($LASTEXITCODE -ne 0) { throw 'tflint failed' }
    } else { Write-Host '==> tflint not found; skipped' }
    Write-Host 'OK: infra/customer-iam-module.tf is valid'
  } finally { Pop-Location }
} finally {
  Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}
