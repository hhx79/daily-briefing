$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security

Write-Host '=== Daily Briefing v5.0 — 安全保存大模型 API Key (Windows DPAPI CurrentUser) ==='
$secure = Read-Host -Prompt '请粘贴 OpenAI 兼容 API Key（输入隐藏）' -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr).Trim()
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
if ([string]::IsNullOrWhiteSpace($plain)) {
    throw 'API Key 不能为空'
}

$entropy = [Text.Encoding]::UTF8.GetBytes('DailyBriefing.LLM.v1')
$bytes = [Text.Encoding]::UTF8.GetBytes($plain)
$protected = [Security.Cryptography.ProtectedData]::Protect(
    $bytes,
    $entropy,
    [Security.Cryptography.DataProtectionScope]::CurrentUser
)
$plain = $null
[Array]::Clear($bytes, 0, $bytes.Length)

$dir = Join-Path $env:LOCALAPPDATA 'DailyBriefingData'
New-Item -ItemType Directory -Path $dir -Force | Out-Null
$dest = Join-Path $dir 'llm_api_key.dpapi'
[IO.File]::WriteAllText($dest, ([Convert]::ToBase64String($protected) + "`n"), [Text.Encoding]::ASCII)
Write-Host ("已加密保存到: " + $dest)
