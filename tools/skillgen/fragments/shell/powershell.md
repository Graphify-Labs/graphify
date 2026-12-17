```powershell
# Detect Python with graphify — uv/pipx-aware (fixes #831)
New-Item -ItemType Directory -Force -Path graphify-out | Out-Null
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

# Save interpreter path — all subsequent steps read this.
# `Out-File -Encoding utf8` always writes a BOM on Windows PowerShell 5.1 (utf8NoBOM
# only exists from PowerShell 6), and that BOM rides into the saved path, so the hook
# rebuild fails with WinError 123 (#3028). WriteAllText with an explicit BOM-less
# encoding writes the bytes POSIX writes, and adds no trailing newline.
$Utf8NoBom = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText((Join-Path $PWD 'graphify-out\.graphify_python'), [string]$GRAPHIFY_PYTHON, $Utf8NoBom)
# Save scan root so `graphify update` (no args) knows where to look next time.
# INPUT_PATH is captured through a single-quoted (literal) here-string, never
# substituted directly into the command line: an unquoted bareword argument
# substituted here would let a malicious path (a stray `;`, `|`, or `$(...)`)
# execute as script code the moment this line runs.
$InputPathRaw = @'
INPUT_PATH
'@
$ResolvedRoot = (Resolve-Path $InputPathRaw.Trim() -ErrorAction Stop).Path
[System.IO.File]::WriteAllText((Join-Path $PWD 'graphify-out\.graphify_root'), $ResolvedRoot, $Utf8NoBom)
# The extraction-spec path travels the same way: Steps B0/B3 hand it to the
# semantic cache as prompt_file, and a path pasted into those calls breaks
# (or executes) on a quote exactly like a hostile scan root would. SPEC_PATH
# is the absolute path of the references\extraction-spec.md that ships beside
# this SKILL.md. Resolve-Path -ErrorAction Stop keeps a bad INPUT_PATH loud:
# the step dies before .graphify_root is written. The spec path is resolved
# the same way before it is stored, so a pasted path that does not resolve
# fails here instead of silently mis-attributing B0/B3 cache entries (#1939).
$SpecPathRaw = @'
SPEC_PATH
'@
$ResolvedSpec = (Resolve-Path $SpecPathRaw.Trim() -ErrorAction Stop).Path
[System.IO.File]::WriteAllText((Join-Path $PWD 'graphify-out\.graphify_spec'), $ResolvedSpec, $Utf8NoBom)
```

If the import succeeds, print nothing and move straight to Step 2.

**In every subsequent block, run Python through the saved interpreter — `& (Get-Content graphify-out\.graphify_python)` in place of a bare `python3` — so every step uses the interpreter that actually has graphify.**
