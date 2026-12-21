[CmdletBinding()]
param([switch]$InstallSurface,[switch]$RemoveSurface,[string]$Library,[switch]$SkipSkill)
$ErrorActionPreference='Stop'
$env:PYTHONUTF8='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$work=Join-Path (Split-Path $PSScriptRoot) 'work'
$repo=Join-Path $work 'upstream'
$revision='dbdd30dfa30977b266b77f9b5be9a5d467e7b104'
$hash='82150ADF9FD6BCD21E22D6268F26C629FFA0DED3F70DE4D950F891D6A6412D57'
$marker=Join-Path $work 'remote-owned.json'
if ($InstallSurface -and $RemoveSurface) {throw 'Choose one surface action.'}
if (!$Library) {
    $cfg=Join-Path $env:APPDATA 'Ableton\Live 12.4\Preferences\Library.cfg'
    if (Test-Path -LiteralPath $cfg) {
        $node=([xml](Get-Content -LiteralPath $cfg -Raw)).SelectSingleNode('//UserLibrary/LibraryProject')
        if ($node -and $node.ProjectPath.Value) {$Library=Join-Path $node.ProjectPath.Value $node.ProjectName.Value}
    }
}
if ($RemoveSurface -or $InstallSurface) {
    if (!$Library -or !(Test-Path -LiteralPath $Library)) {throw 'Specify -Library with the actual User Library path.'}
    $remote=Join-Path (Resolve-Path -LiteralPath $Library).Path 'Remote Scripts'
    $dir=Join-Path $remote 'AbletonMCP'
    $file=Join-Path $dir '__init__.py'
    if (Test-Path -LiteralPath "$env:USERPROFILE\.ableton-mcp\live-session.json") {throw 'Disable the surface first.'}
}
if ($RemoveSurface) {
    $owned=Get-Content -LiteralPath $marker -Raw | ConvertFrom-Json
    if ($owned.path -ne $file -or (Get-FileHash -LiteralPath $file).Hash -ne $hash) {throw 'No matching unmodified installation.'}
    foreach ($path in @($remote,$dir,$file)) {
        if ((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'Refusing link.'}
    }
    Remove-Item -LiteralPath $file
    $cache=Join-Path $dir '__pycache__'
    if ((Test-Path -LiteralPath $cache) -and !((Get-Item -LiteralPath $cache).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Get-ChildItem -LiteralPath $cache -File | Where-Object { $_.Name -match '^__init__\.cpython-\d+\.pyc$' -and !($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } | ForEach-Object { Remove-Item -LiteralPath $_.FullName }
        if (!(Get-ChildItem -LiteralPath $cache -Force)) { [IO.Directory]::Delete($cache,$false) }
    }
    if (!(Get-ChildItem -LiteralPath $dir -Force)) { [IO.Directory]::Delete($dir,$false) }
    if ($owned.newParent -and !(Get-ChildItem -LiteralPath $remote -Force)) { [IO.Directory]::Delete($remote,$false) }
    Remove-Item -LiteralPath $marker
    return
}
if (!(Test-Path -LiteralPath $work)) {New-Item -ItemType Directory -Path $work | Out-Null}
if (!(Test-Path -LiteralPath $repo)) {
    git -c core.autocrlf=false clone --no-checkout https://github.com/CanArslanDev/ableton-live-mcp.git $repo
    if ($LASTEXITCODE) {throw 'Clone failed'}
    git -C $repo -c core.autocrlf=false checkout --detach $revision
    if ($LASTEXITCODE) {throw 'Checkout failed'}
}
if ((git -C $repo rev-parse HEAD) -ne $revision) {throw 'Wrong upstream revision. Existing checkout left untouched.'}
git -C $repo diff --quiet HEAD --
if ($LASTEXITCODE) {throw 'Modified upstream checkout'}
foreach ($src in @('AbletonMCP_Remote_Script\__init__.py','MCP_Server\bundled_ableton_remote_script\AbletonMCP_init.py')) {
    if ((Get-FileHash -LiteralPath (Join-Path $repo $src)).Hash -ne $hash) {throw 'Remote Script hash mismatch'}
}
$python=Join-Path $repo '.venv\Scripts\python.exe'
$cacheDir=if ($env:AMLL_CACHE) {$env:AMLL_CACHE} elseif ($env:GLASS_STEPS_CACHE) {$env:GLASS_STEPS_CACHE} else {Join-Path $work 'cache'}
Push-Location $repo
try {
    uv sync --frozen --no-install-project --python 3.14.2 --cache-dir $cacheDir
    if ($LASTEXITCODE) {throw 'Frozen dependency sync failed'}
    uv pip install --python $python --cache-dir $cacheDir pytest==9.0.2 iniconfig==2.3.1 pluggy==1.7.0 pygments==2.21.0
    if ($LASTEXITCODE) {throw 'Test dependencies failed'}
    uv pip install --only-binary :all: --python $python --cache-dir $cacheDir serum2-preset-loader==0.7.0 cbor2==6.3.0 zstandard==0.26.0
    if ($LASTEXITCODE) {throw 'Serum rack dependencies failed'}
} finally {Pop-Location}
$env:PYTHONPATH=$repo
# Prime only the pinned runtime imports. Normal Codex runs stay read-only (-B).
& $python -c "import sys; sys.dont_write_bytecode=False; import MCP_Server, soundfile, scipy.signal, mcp, numpy, mido"
if ($LASTEXITCODE) {throw 'Environment verification failed'}
if ($InstallSurface) {
    if ((Test-Path -LiteralPath $dir) -or (Test-Path -LiteralPath $marker)) {throw 'Refusing to overwrite an existing surface or receipt.'}
    $newParent=!(Test-Path -LiteralPath $remote)
    New-Item -ItemType Directory -Path $dir | Out-Null
    [IO.File]::Copy((Join-Path $repo $src),$file,$false)
    if ((Get-FileHash -LiteralPath $file).Hash -ne $hash) {throw 'Copy verification failed'}
    @{path=$file;newParent=$newParent} | ConvertTo-Json | Set-Content -LiteralPath $marker -Encoding UTF8
    Write-Output 'Restart Live and select AbletonMCP in one empty Control Surface slot, with both ports None.'
}
if (!$SkipSkill) { & (Join-Path $PSScriptRoot 'InstallSkill.ps1') }
$entry=Join-Path $PSScriptRoot 'companion.py'
$runs=Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Ableton\Remix Copies'
Write-Output @"
[mcp_servers.ableton_live]
command = '$python'
args = ['-B', '$entry', 'serve']
cwd = '$PSScriptRoot'
tool_timeout_sec = 240
startup_timeout_sec = 30
env = { AMLL_RUNS = '$runs', PYTHONUTF8 = '1' }
"@
