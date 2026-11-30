# Windows bootstrap: the OS PowerShell runtime is sufficient; no global Python or uv.
$ErrorActionPreference = 'Stop'
function Write-PluginLog {
    param([ValidateSet('DEBUG', 'INFO', 'WARNING', 'ERROR')][string]$Level, [string]$Message)
    if ($Level -eq 'DEBUG' -and $env:GRAPHIFY_PLUGIN_LOG_LEVEL -ne 'DEBUG') { return }
    [Console]::Error.WriteLine(('{0} {1} [graphify-plugin] {2}' -f [DateTimeOffset]::Now.ToString('o'), $Level, $Message))
}
try {
    $PluginRoot = Split-Path -Parent $PSScriptRoot
    $Config = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'runtime.json') -Raw | ConvertFrom-Json
    $PluginHome = $env:GRAPHIFY_PLUGIN_HOME
    if (-not $PluginHome) { $PluginHome = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'graphify-plugin' }
    $PluginHome = [IO.Path]::GetFullPath($PluginHome)
    if ($PluginHome -eq [IO.Path]::GetPathRoot($PluginHome) -or $PluginHome -eq $env:USERPROFILE -or $PluginHome.StartsWith($PluginRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase) -or $PluginHome -eq $PluginRoot) {
        throw 'Runtime home must be a dedicated directory outside the plugin cache'
    }
    $Bootstrap = Join-Path $PluginHome 'bootstrap'
    New-Item -ItemType Directory -Path $PluginHome -Force | Out-Null
    $Owner = Join-Path $PluginHome '.graphify-plugin-owner'
    if (Test-Path -LiteralPath $Owner) {
        if ([IO.File]::ReadAllText($Owner) -ne 'graphify-managed-plugin-runtime-v1') { throw 'Incompatible runtime ownership marker' }
    } elseif (@(Get-ChildItem -LiteralPath $PluginHome -Force).Count -gt 0) {
        throw 'Runtime home is not empty and has no Graphify ownership marker'
    } else { [IO.File]::WriteAllText($Owner, 'graphify-managed-plugin-runtime-v1') }
    if ((Test-Path -LiteralPath $Bootstrap) -and ((Get-Item -LiteralPath $Bootstrap).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Private bootstrap directory must not be a link' }
    New-Item -ItemType Directory -Path $Bootstrap -Force | Out-Null
    $Uv = Join-Path $Bootstrap 'uv.exe'
    $NativeArch = $env:PROCESSOR_ARCHITEW6432
    if (-not $NativeArch) { $NativeArch = $env:PROCESSOR_ARCHITECTURE }
    $Target = switch ($NativeArch) { 'AMD64' { 'x86_64-pc-windows-msvc' }; 'ARM64' { 'aarch64-pc-windows-msvc' }; default { throw 'Unsupported Windows CPU architecture' } }
    $Asset = $Config.uv_assets.$Target
    $InstalledVersion = ''
    if (Test-Path -LiteralPath $Uv) { $InstalledVersion = (& $Uv --version 2>$null) -split ' ' | Select-Object -Index 1 }
    if ($InstalledVersion -ne $Config.uv_version) {
        Write-PluginLog INFO 'Downloading the verified private runtime installer'
        $Stage = Join-Path $Bootstrap ([Guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $Stage | Out-Null
        try {
            $Archive = Join-Path $Stage $Asset.file
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri ('https://github.com/astral-sh/uv/releases/download/{0}/{1}' -f $Config.uv_version, $Asset.file) -OutFile $Archive
            if ((Get-FileHash -LiteralPath $Archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Asset.sha256) { throw 'Runtime installer checksum mismatch' }
            Expand-Archive -LiteralPath $Archive -DestinationPath $Stage
            $DownloadedUv = Get-ChildItem -LiteralPath $Stage -Filter 'uv.exe' -Recurse | Select-Object -First 1
            if (-not $DownloadedUv) { throw 'Verified archive contains no uv executable' }
            Move-Item -LiteralPath $DownloadedUv.FullName -Destination $Uv -Force
        } finally { Remove-Item -LiteralPath $Stage -Recurse -Force }
    }
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $PluginHome 'python'
    $env:UV_CACHE_DIR = Join-Path $PluginHome 'uv-cache'
    $env:UV_PYTHON_PREFERENCE = 'only-managed'
    $env:UV_PYTHON_DOWNLOADS = 'automatic'
    $env:GRAPHIFY_PLUGIN_HOME = $PluginHome
    foreach ($Name in @('PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV', 'UV_PROJECT_ENVIRONMENT')) { [Environment]::SetEnvironmentVariable($Name, $null, 'Process') }
    # Windows PowerShell treats native stderr as an ErrorRecord; capture discovery only.
    $PreviousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $Python = & $Uv python find --no-project $Config.python 2>$null
    $FindExit = $LASTEXITCODE
    $ErrorActionPreference = $PreviousPreference
    if ($FindExit -ne 0) {
        Write-PluginLog INFO 'Installing the private Python runtime'
        & $Uv python install $Config.python --no-bin --no-registry --no-progress
        if ($LASTEXITCODE -ne 0) { throw 'Private Python installation failed' }
        $Python = & $Uv python find --no-project $Config.python
        if ($LASTEXITCODE -ne 0) { throw 'Private Python was not found after installation' }
    }
    if ($env:GRAPHIFY_PLUGIN_BOOTSTRAP_ONLY -eq '1') {
        [IO.File]::WriteAllText((Join-Path $Bootstrap 'python-path.txt'), [string]$Python, [Text.UTF8Encoding]::new($false))
        exit 0
    }
    Write-PluginLog DEBUG 'Starting the versioned plugin runtime manager'
    & $Python -I (Join-Path $PluginRoot 'graphify/plugin_runtime.py') --root $PluginRoot --home $PluginHome --uv $Uv @args
    exit $LASTEXITCODE
} catch {
    Write-PluginLog ERROR 'Plugin bootstrap failed. Check network access, disk permissions and the private runtime directory.'
    # Exceptions may include authenticated proxy URLs or command arguments; do not echo them.
    exit 1
}
