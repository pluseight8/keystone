# SPDX-License-Identifier: Apache-2.0 OR MIT
param([Parameter(Mandatory)][string]$Executable)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$key = [guid]::NewGuid().ToString()
function Wait-Filter([int]$Expected) {
    $deadline = (Get-Date).AddSeconds(15)
    do {
        & $Executable lookup $key
        if ($LASTEXITCODE -eq $Expected) { return }
        if ($LASTEXITCODE -notin @(0, 3)) { throw "BFE lookup failed" }
        Start-Sleep -Milliseconds 150
    } while ((Get-Date) -lt $deadline)
    throw "Filter did not reach expected lookup state $Expected"
}
Wait-Filter 3
$owner = Start-Process -FilePath $Executable -ArgumentList @('hold', $key) -PassThru
try {
    Wait-Filter 0
} finally {
    if (!$owner.HasExited) { $owner.Kill() }
    $owner.WaitForExit()
}
Wait-Filter 3
Write-Output 'BFE filter appeared and was removed after its owning process terminated.'
exit 0
