param(
    [string]$Subject = "CN=SeavoExplorer Development",
    [string]$OutputDir = ".signing",
    [string]$PfxPassword = "",
    [switch]$PromptPfxPassword,
    [switch]$TrustLocal
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not [System.IO.Path]::IsPathRooted($OutputDir)) {
    $OutputDir = Join-Path $root $OutputDir
}
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

$cerPath = Join-Path $OutputDir "SeavoExplorer-dev.cer"
$pfxPath = Join-Path $OutputDir "SeavoExplorer-dev.pfx"
$createPfx = [bool]($PfxPassword -or $PromptPfxPassword)
if (Test-Path -LiteralPath $cerPath) {
    throw "证书文件已存在，拒绝覆盖: $cerPath"
}
if ($createPfx -and (Test-Path -LiteralPath $pfxPath)) {
    throw "PFX 文件已存在，拒绝覆盖: $pfxPath"
}

if ($PfxPassword -and $PromptPfxPassword) {
    throw "不能同时指定 -PfxPassword 和 -PromptPfxPassword"
}
$secure = $null
if ($PromptPfxPassword) {
    # 先收集密码再创建证书；交互输入不会进入 PowerShell 命令历史
    $secure = Read-Host -AsSecureString "输入 PFX 密码（不显示）"
    if (-not $secure) {
        throw "未输入 PFX 密码，未创建证书"
    }
}
elseif ($PfxPassword) {
    $secure = ConvertTo-SecureString -String $PfxPassword -AsPlainText -Force
}

$cert = New-SelfSignedCertificate `
    -Type CodeSigningCert `
    -Subject $Subject `
    -KeyUsage DigitalSignature `
    -FriendlyName "SeavoExplorer Development" `
    -CertStoreLocation "Cert:\CurrentUser\My" `
    -NotAfter (Get-Date).AddYears(3)

Export-Certificate -Cert $cert -FilePath $cerPath | Out-Null

if ($secure) {
    Export-PfxCertificate -Cert $cert -FilePath $pfxPath -Password $secure | Out-Null
}

if ($TrustLocal) {
    Import-Certificate -FilePath $cerPath -CertStoreLocation "Cert:\CurrentUser\TrustedPublisher" | Out-Null
    Import-Certificate -FilePath $cerPath -CertStoreLocation "Cert:\CurrentUser\Root" | Out-Null
}

Write-Host "Subject: $($cert.Subject)"
Write-Host "Thumbprint: $($cert.Thumbprint)"
Write-Host "Certificate: $cerPath"
if ($createPfx) {
    Write-Host "PFX: $pfxPath"
}
Write-Host ""
Write-Host "Set these environment variables before build_onefile.py:"
Write-Host "  `$env:SEAVO_SIGN_MODE='store'"
Write-Host "  `$env:SEAVO_SIGN_CERT_SHA1='$($cert.Thumbprint)'"
Write-Host "  `$env:SEAVO_SIGN_TIMESTAMP_URL='http://timestamp.digicert.com'"
Write-Host "  `$env:SEAVO_SIGN_ALLOW_UNTRUSTED='1'"
