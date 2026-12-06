# Build TiaReader.exe with the .NET Framework C# compiler (no SDK needed). Output: tia_reader\bin\TiaReader.exe
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$api = 'C:\Program Files\Siemens\Automation\Portal V18\PublicAPI\V18'
$fw = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319'
New-Item -ItemType Directory -Force "$here\bin" | Out-Null
& "$fw\csc.exe" /nologo /platform:x64 /target:exe /out:"$here\bin\TiaReader.exe" `
    /reference:"$api\Siemens.Engineering.dll" /reference:"$fw\System.Web.Extensions.dll" `
    /reference:System.Core.dll "$here\TiaReader.cs"
if ($LASTEXITCODE -ne 0) { throw "csc failed ($LASTEXITCODE)" }
Write-Output "built $here\bin\TiaReader.exe"
foreach ($tool in 'TiaBuilder', 'TiaPutGet') {
    & "$fw\csc.exe" /nologo /platform:x64 /target:exe /out:"$here\bin\$tool.exe" `
        /reference:"$api\Siemens.Engineering.dll" /reference:System.Core.dll "$here\$tool.cs"
    if ($LASTEXITCODE -ne 0) { throw "csc failed for $tool ($LASTEXITCODE)" }
    Write-Output "built $here\bin\$tool.exe"
}
