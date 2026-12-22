# Serves one file on 127.0.0.1:Port, as GitHub Pages serves install.ps1 (V30: no type for .ps1, so
# application/octet-stream), until it is stopped. A plain socket, so it needs no rights and runs in
# Windows PowerShell 5.1 and PowerShell 7 on any OS. Used by portability.yml's smoke.
param(
  [Parameter(Mandatory = $true)] [int]$Port,
  [Parameter(Mandatory = $true)] [string]$File,
  [string]$ContentType = 'application/octet-stream'
)
$ErrorActionPreference = 'Stop'
$bytes = [System.IO.File]::ReadAllBytes((Resolve-Path -LiteralPath $File).Path)
$listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
$listener.Start()
try {
  while ($true) {
    $client = $listener.AcceptTcpClient()
    try {
      $stream = $client.GetStream()
      $reader = [System.IO.StreamReader]::new($stream, [System.Text.Encoding]::ASCII, $false, 1024, $true)
      if (-not $reader.ReadLine()) { continue }  # a readiness probe that connected and left
      while ($reader.ReadLine()) { }  # the headers, up to the blank line
      $head = "HTTP/1.1 200 OK`r`nContent-Type: $ContentType`r`nContent-Length: $($bytes.Length)`r`nConnection: close`r`n`r`n"
      $headBytes = [System.Text.Encoding]::ASCII.GetBytes($head)
      $stream.Write($headBytes, 0, $headBytes.Length)
      $stream.Write($bytes, 0, $bytes.Length)
      $stream.Flush()
    } catch {
      Write-Warning "A request failed: $($_.Exception.Message)"  # one client's broken connection never stops the server
    } finally {
      $client.Close()
    }
  }
} finally {
  $listener.Stop()
}
