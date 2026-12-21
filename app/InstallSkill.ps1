param([switch]$Remove)
$ErrorActionPreference = 'Stop'
$base = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }
$dir = Join-Path $base 'skills\amll'
$file = Join-Path $dir 'SKILL.md'
$receipt = Join-Path $dir '.amll-sha256'
$source = Join-Path $PSScriptRoot 'skills\amll\SKILL.md'
foreach ($path in @($dir, $file, $receipt)) {
    if ((Test-Path -LiteralPath $path) -and ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Refusing linked skill path $path"
    }
}
if (Test-Path -LiteralPath $dir) {
    if (!(Test-Path -LiteralPath $file -PathType Leaf) -or !(Test-Path -LiteralPath $receipt -PathType Leaf) -or
        (Get-FileHash -LiteralPath $file).Hash -ne (Get-Content -LiteralPath $receipt -Raw).Trim()) {
        throw 'Unrecognized or modified amll skill. Preserve your edits and use Setup.ps1 -SkipSkill.'
    }
    if ($Remove) {
        Remove-Item -LiteralPath $file, $receipt
        if (!(Get-ChildItem -LiteralPath $dir -Force)) { [IO.Directory]::Delete($dir) }
        return
    }
} elseif ($Remove) {
    return
} else {
    New-Item -ItemType Directory -Path $dir | Out-Null
}
$hash = (Get-FileHash -LiteralPath $source).Hash
Copy-Item -LiteralPath $source -Destination $file
if ((Get-FileHash -LiteralPath $file).Hash -ne $hash) { throw 'Skill copy failed' }
Set-Content -LiteralPath $receipt -Value $hash -Encoding ASCII
Write-Host "Installed amll skill in $dir"
