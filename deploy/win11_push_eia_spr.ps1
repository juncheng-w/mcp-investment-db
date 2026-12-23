# Windows 11 single-direction push script: fetch EIA SPR (WCSSTUS1) locally and push via SSH stdin.
# Setup (run once in PowerShell):
#   [Environment]::SetEnvironmentVariable("EIA_API_KEY", "<YOUR_FREE_EIA_KEY>", "User")
# Replace <SERVER_USER>, <SERVER_HOST>, and <SSH_PORT> below, or pass them as parameters.

param(
    [string]$ServerUser = "<SERVER_USER>",
    [string]$ServerHost = "<SERVER_HOST>",
    [int]$SshPort = 22,
    [string]$RemoteDir = "/opt/harness",
    [string]$StartDate = "2016-01-01"
)

$ErrorActionPreference = "Stop"

$EiaKey = $env:EIA_API_KEY
if ([string]::IsNullOrWhiteSpace($EiaKey)) {
    throw "EIA_API_KEY is not set in environment variables."
}

$TmpFile = Join-Path $env:TEMP ("eia_spr_" + (Get-Date -Format "yyyyMMdd_HHmmss") + ".json")
try {
    $Url = "https://api.eia.gov/v2/petroleum/sum/sndw/data/?api_key=$EiaKey&frequency=weekly&data%5B0%5D=value&facets%5Bseries%5D%5B%5D=WCSSTUS1&sort%5B0%5D%5Bcolumn%5D=period&sort%5B0%5D%5Bdirection%5D=asc&length=5000&start=$StartDate"

    & curl.exe -sS -L --fail --max-time 30 -H "Accept: application/json" -o $TmpFile $Url
    if ($LASTEXITCODE -ne 0) {
        throw "curl.exe failed with exit code $LASTEXITCODE"
    }

    # Quick local sanity check before pushing (ensures response.data exists)
    $Parsed = Get-Content -Raw -Encoding UTF8 $TmpFile | ConvertFrom-Json
    if (-not $Parsed.response -or -not $Parsed.response.data -or $Parsed.response.data.Count -eq 0) {
        throw "EIA response missing response.data observations"
    }

    $RemoteCmd = "cd $RemoteDir && python3 -m modules.macro_ingestor import energy.us_spr_stocks --provider eia_v2 --stdin"
    Get-Content -Raw -Encoding UTF8 $TmpFile | & ssh.exe -p $SshPort -o BatchMode=yes "$ServerUser@$ServerHost" $RemoteCmd
    if ($LASTEXITCODE -ne 0) {
        throw "ssh.exe import failed with exit code $LASTEXITCODE"
    }

    Write-Host "OK: pushed $($Parsed.response.data.Count) SPR observations to server."
}
finally {
    if (Test-Path $TmpFile) {
        Remove-Item -Force $TmpFile
    }
}
