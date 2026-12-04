```powershell
$GraphifyPythonFile = "graphify-out\.graphify_python"
$NeedsDetect = $true
if (Test-Path $GraphifyPythonFile) {
    $SavedPython = Get-Content $GraphifyPythonFile -Raw
    if ($SavedPython) {
        & $SavedPython.Trim() -c "import graphify" 2>$null
        if ($LASTEXITCODE -eq 0) { $NeedsDetect = $false }
    }
}

if ($NeedsDetect) {
    $GRAPHIFY_PYTHON = $null

    function Find-GraphifyPython([switch]$ForInstall) {
        # 1. uv tool install — 'uv tool dir' is authoritative, respects UV_TOOL_DIR automatically
        if (Get-Command uv -ErrorAction SilentlyContinue) {
            $uvDir = (uv tool dir 2>$null).Trim()
            if ($uvDir) {
                $py = Join-Path $uvDir "graphifyy\Scripts\python.exe"
                if (Test-Path $py) {
                    & $py -c "import graphify" 2>$null
                    if ($LASTEXITCODE -eq 0) { return $py }
                }
            }
        }
        # 2. pipx install — 'pipx environment' respects PIPX_HOME automatically
        if (Get-Command pipx -ErrorAction SilentlyContinue) {
            $venvs = (pipx environment --value PIPX_LOCAL_VENVS 2>$null).Trim()
            if ($venvs) {
                $py = Join-Path $venvs "graphifyy\Scripts\python.exe"
                if (Test-Path $py) {
                    & $py -c "import graphify" 2>$null
                    if ($LASTEXITCODE -eq 0) { return $py }
                }
            }
        }
        # 3. Active environment, Python Install Manager shim, and registered runtimes
        $pyCmd = Get-Command python -ErrorAction SilentlyContinue
        $candidates = @(
            if ($pyCmd) { $pyCmd.Source }
            if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "Python\bin\python.exe" }
            if (Get-Command py -ErrorAction SilentlyContinue) {
                foreach ($line in (py -0p 2>$null)) {
                    if ($line -match '^\s*-\S+\s+(?:\*\s*)?(.+?)\s*$') {
                        $Matches[1].Trim('"')
                    }
                }
            }
        )
        $probe = "import graphify, sys; print(sys.executable)"
        if ($ForInstall) {
            $probe = "import sys; sys.exit(1) if not (3,11,5) <= sys.version_info[:3] < (3,15) else print(sys.executable)"
        }
        foreach ($candidate in $candidates) {
            if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                $exe = & $candidate -c $probe 2>$null
                if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
            }
        }
        return $null
    }

    # Try to find the right Python (uv → pipx → active env)
    $GRAPHIFY_PYTHON = Find-GraphifyPython

    # Not found — install then re-detect
    if (-not $GRAPHIFY_PYTHON) {
        if (Get-Command uv -ErrorAction SilentlyContinue) {
            uv tool install --upgrade graphifyy -q 2>&1 | Select-Object -Last 3
        } else {
            $installPython = Find-GraphifyPython -ForInstall
            if (-not $installPython) { throw "Graphify needs Python 3.11.5 through 3.14." }
            & $installPython -m pip install graphifyy -q 2>&1 | Select-Object -Last 3
        }
        $GRAPHIFY_PYTHON = Find-GraphifyPython
        if (-not $GRAPHIFY_PYTHON) { throw "Could not find an interpreter with graphify installed." }
    }

    New-Item -ItemType Directory -Force -Path graphify-out | Out-Null
    $Utf8NoBom = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText((Join-Path $PWD $GraphifyPythonFile), [string]$GRAPHIFY_PYTHON, $Utf8NoBom)
}
```
