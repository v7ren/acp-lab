# Lab only: opens a separate test copy of the workspace app with Aider available.
$bin = $PSScriptRoot
$exe = "D:\cargo-tgt-import\debug\puppet_master_app.exe"
if (-not (Test-Path $exe)) { Write-Host "Test app not found: $exe"; exit 1 }
$keyFile = Join-Path $bin "local-key.txt"
$secure = Read-Host "OpenRouter key" -AsSecureString
$key = [Net.NetworkCredential]::new("", $secure).Password
[IO.File]::WriteAllText($keyFile, $key)
$key = $null
$env:PATH = "$bin;$env:PATH"
$env:PUPPET_MASTER_PROFILE = "aider-test"
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-port=9444"
try {
  Write-Host "Test app is open. Close it to delete the saved key."
  Start-Process -FilePath $exe -Wait
} finally {
  Remove-Item $keyFile -ErrorAction SilentlyContinue
  Write-Host "Key file deleted."
}
