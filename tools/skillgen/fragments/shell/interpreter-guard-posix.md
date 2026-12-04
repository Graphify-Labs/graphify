```bash
if [ ! -f graphify-out/.graphify_python ] || ! "$(cat graphify-out/.graphify_python)" -c "import graphify" 2>/dev/null; then
    PYTHON=$(command -v uv >/dev/null 2>&1 && uv tool run --from graphifyy python -c "import sys; print(sys.executable)" 2>/dev/null)
    if [ -z "$PYTHON" ]; then
        GRAPHIFY_BIN=$(which graphify 2>/dev/null)
        _SHEBANG=$(head -1 "$GRAPHIFY_BIN" 2>/dev/null | tr -d '#!')
        case "$_SHEBANG" in
            ""|*[!a-zA-Z0-9/_.@-]*) PYTHON="python3" ;;
            *) "$_SHEBANG" -c "import graphify" 2>/dev/null && PYTHON="$_SHEBANG" || PYTHON="python3" ;;
        esac
    fi
    if ! "$PYTHON" -c "import graphify" 2>/dev/null; then
        if command -v uv >/dev/null 2>&1; then
            uv tool install --upgrade graphifyy -q 2>&1 | tail -3
            PYTHON=$(uv tool run --from graphifyy python -c "import sys; print(sys.executable)" 2>/dev/null)
        else
            "$PYTHON" -m pip install graphifyy -q 2>/dev/null \
              || "$PYTHON" -m pip install graphifyy -q --break-system-packages 2>&1 | tail -3
        fi
    fi
    mkdir -p graphify-out
    "$PYTHON" -c "import sys; open('graphify-out/.graphify_python', 'w', encoding='utf-8').write(sys.executable)"
fi
```
