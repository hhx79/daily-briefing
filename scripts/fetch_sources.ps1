param([Parameter(Mandatory=$true)][string]$Requests)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$root=Split-Path -Parent $PSScriptRoot
[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12
$cache=[IO.Path]::GetFullPath((Join-Path $root 'cache'))+[IO.Path]::DirectorySeparatorChar
$inputPath=[IO.Path]::GetFullPath($Requests)
if(-not $inputPath.StartsWith($cache,[StringComparison]::OrdinalIgnoreCase)){throw 'request_path_outside_cache'}
$jobs=Get-Content -LiteralPath $Requests -Raw -Encoding utf8 | ConvertFrom-Json
$allow=(Get-Content -LiteralPath (Join-Path $root 'config/sources.json') -Raw -Encoding utf8 | ConvertFrom-Json).allowed_hosts
$result=foreach($j in $jobs){
 $started=Get-Date
 $record=[ordered]@{id=$j.id;url=$j.url;fetched_at=$started.ToString('o');status='error'}
 try{
  $u=[Uri]$j.url
  for($hop=0;$hop -le 5;$hop++){
   if($u.Scheme -ne 'https' -or $u.Port -ne 443 -or $u.UserInfo -or $u.DnsSafeHost -notin $allow){throw 'origin_not_authorized'}
   try{$resp=Invoke-WebRequest -Uri $u.AbsoluteUri -UseBasicParsing -TimeoutSec 20 -MaximumRedirection 0 -ErrorAction Stop}
   catch{
    $response=$_.Exception.Response
    if($null -ne $response -and [int]$response.StatusCode -in @(301,302,303,307,308)){
     $loc=$response.Headers.Location
     if(-not $loc){throw 'redirect_without_location'}
     $u=[Uri]::new($u,[string]$loc);continue
    }
    throw
   }
   if([int]$resp.StatusCode -in @(301,302,303,307,308)){
    $loc=$resp.Headers.Location
    if(-not $loc){throw 'redirect_without_location'}
    $u=[Uri]::new($u,[string]$loc);continue
   }
   if([int]$resp.StatusCode -ne 200){throw ('http_'+[int]$resp.StatusCode)}
   $dest=[IO.Path]::GetFullPath((Join-Path $root $j.output))
   if(-not $dest.StartsWith($cache,[StringComparison]::OrdinalIgnoreCase)){throw 'cache_path_outside_root'}
   [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dest)) | Out-Null
   $stream=$resp.RawContentStream
   $stream.Position=0;$memory=New-Object IO.MemoryStream;$stream.CopyTo($memory);$bytes=$memory.ToArray();$memory.Dispose()
   if($bytes.Length -gt 4000000){throw 'response_too_large'}
   $encodingName='utf-8'
   $head=[Text.Encoding]::ASCII.GetString($bytes,0,[Math]::Min(10000,$bytes.Length))
   if($head -match '(?i)charset\s*=\s*["'']?([A-Za-z0-9_-]+)'){$encodingName=$Matches[1]}
   elseif([string]$resp.Headers.'Content-Type' -match '(?i)charset=([A-Za-z0-9_-]+)'){$encodingName=$Matches[1]}
   try{$encoding=[Text.Encoding]::GetEncoding($encodingName)}catch{$encoding=[Text.Encoding]::UTF8}
   $body=$encoding.GetString($bytes)
   if($body.Length -gt 4000000){throw 'response_too_large'}
   $tmp=$dest+'.tmp';[IO.File]::WriteAllText($tmp,[string]$body,[Text.UTF8Encoding]::new($false));Move-Item -LiteralPath $tmp -Destination $dest -Force
   $record.status='ok';$record.final_url=$u.AbsoluteUri;$record.http_status=[int]$resp.StatusCode
   $record.content_type=[string]$resp.Headers.'Content-Type';$record.server_date=[string]$resp.Headers.Date
   $record.decoded_encoding=$encoding.WebName
   $sha=[Security.Cryptography.SHA256]::Create();try{$record.body_sha256=([BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($dest)))).Replace('-','').ToLower()}finally{$sha.Dispose()}
   break
  }
  if($record.status -ne 'ok'){throw 'redirect_limit'}
 }catch{
  $record.status='error'
  $record.error_type=$_.Exception.GetType().Name
  $record.error_detail=$_.Exception.Message
  $record.error_code=if($_.Exception.Message -match '^origin_not_authorized|^cache_path|^request_path|^redirect_|^response_too_large|^http_'){$_.Exception.Message}else{'https_request_failed'}
  if($_.Exception.Response){$record.http_status=[int]$_.Exception.Response.StatusCode}
 }
 $record.elapsed_seconds=[Math]::Round(((Get-Date)-$started).TotalSeconds,2)
 [pscustomobject]$record
}
ConvertTo-Json -InputObject @($result) -Depth 8 -Compress
