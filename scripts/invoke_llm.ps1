$ErrorActionPreference='Stop'
[Console]::InputEncoding=[Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12
try{
 $endpoint=[Environment]::GetEnvironmentVariable('BRIEFING_LLM_ENDPOINT')
 $token=[Environment]::GetEnvironmentVariable('BRIEFING_LLM_TOKEN')
 $timeoutSec=[int]([Environment]::GetEnvironmentVariable('BRIEFING_LLM_TIMEOUT') | ForEach-Object { if($_){$_}else{120} })
 [Environment]::SetEnvironmentVariable('BRIEFING_LLM_TOKEN',$null)
 if($endpoint -notmatch '^https?://'){throw 'invalid_llm_endpoint'}
 $body=[Console]::In.ReadToEnd()
 $resp=Invoke-WebRequest -UseBasicParsing -Uri $endpoint -Method Post -Headers @{Authorization=('Bearer '+$token);Accept='application/json'} -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec $timeoutSec
 # PowerShell 5.1 decodes application/json without charset as ISO-8859-1 in $resp.Content,
 # causing UTF-8 Chinese mojibake. Always decode RawContentStream explicitly as UTF-8.
 $stream=$resp.RawContentStream
 $stream.Position=0
 $mem=New-Object IO.MemoryStream
 $stream.CopyTo($mem)
 $bytes=$mem.ToArray()
 $mem.Dispose()
 $utf8=[Text.Encoding]::UTF8.GetString($bytes)
 [Console]::Out.Write($utf8)
}finally{
 $token=$null
}
