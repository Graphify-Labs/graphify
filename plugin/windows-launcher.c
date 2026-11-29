/* Minimal Windows bridge to the private bootstrap. No shell receives user args. */
#ifndef UNICODE
#define UNICODE
#endif
#define _UNICODE
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

#define CAP 32768

static void log_message(const wchar_t *level, const wchar_t *message) {
    SYSTEMTIME now;
    GetLocalTime(&now);
    fwprintf(stderr, L"%04u-%02u-%02uT%02u:%02u:%02u %ls [graphify-plugin] %ls\n",
             now.wYear, now.wMonth, now.wDay, now.wHour, now.wMinute,
             now.wSecond, level, message);
}

static int fail(const wchar_t *message) {
    log_message(L"ERROR", message);
    return 1;
}

static int append(wchar_t *buffer, size_t *pos, wchar_t ch) {
    if (*pos >= CAP - 1) return 0;
    buffer[(*pos)++] = ch;
    buffer[*pos] = 0;
    return 1;
}

/* Quote according to CommandLineToArgvW / the Microsoft C runtime convention. */
static int quote(wchar_t *buffer, size_t *pos, const wchar_t *argument) {
    if (*pos && !append(buffer, pos, L' ')) return 0;
    if (!append(buffer, pos, L'"')) return 0;
    while (*argument) {
        size_t backslashes = 0;
        while (*argument == L'\\') { ++backslashes; ++argument; }
        size_t count = (*argument == L'"' || !*argument) ? backslashes * 2 : backslashes;
        while (count--) if (!append(buffer, pos, L'\\')) return 0;
        if (!*argument) break;
        if (*argument == L'"' && !append(buffer, pos, L'\\')) return 0;
        if (!append(buffer, pos, *argument++)) return 0;
    }
    return append(buffer, pos, L'"');
}

static int launch(const wchar_t *program, int argc, wchar_t **argv) {
    wchar_t *command = calloc(CAP, sizeof(wchar_t));
    if (!command) return fail(L"Cannot allocate launcher command");
    size_t pos = 0;
    int ok = quote(command, &pos, program);
    for (int i = 0; ok && i < argc; ++i) ok = quote(command, &pos, argv[i]);
    if (!ok) { free(command); return fail(L"Launcher command exceeds Windows limits"); }
    STARTUPINFOW startup = {0};
    PROCESS_INFORMATION process = {0};
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    BOOL created = CreateProcessW(program, command, NULL, NULL, TRUE, 0, NULL, NULL, &startup, &process);
    free(command);
    if (!created) return fail(L"Cannot start private runtime process");
    WaitForSingleObject(process.hProcess, INFINITE);
    DWORD code = 1;
    GetExitCodeProcess(process.hProcess, &code);
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    return (int)code;
}

int wmain(int argc, wchar_t **argv) {
    wchar_t root[CAP], home[CAP], powershell[CAP], bootstrap[CAP], marker[CAP], uv[CAP], manager[CAP];
    DWORD length = GetModuleFileNameW(NULL, root, CAP);
    if (!length || length >= CAP) return fail(L"Cannot locate plugin launcher");
    wchar_t *slash = wcsrchr(root, L'\\');
    if (!slash) return fail(L"Invalid plugin launcher path");
    wchar_t executable[64];
    wcsncpy(executable, slash + 1, 63); executable[63] = 0;
    *slash = 0;
    slash = wcsrchr(root, L'\\');
    if (!slash) return fail(L"Invalid plugin root path");
    *slash = 0;
    wchar_t dispatcher[CAP];
    if (swprintf(dispatcher, CAP, L"%ls\\dispatch.py", root) < 0)
        return fail(L"Plugin path exceeds Windows limits");
    int durable = GetFileAttributesW(dispatcher) != INVALID_FILE_ATTRIBUTES;
    length = GetEnvironmentVariableW(L"GRAPHIFY_PLUGIN_HOME", home, CAP);
    if (length >= CAP) return fail(L"Runtime home path exceeds Windows limits");
    if (durable) {
        wcscpy(home, root);
        SetEnvironmentVariableW(L"GRAPHIFY_PLUGIN_HOME", home);
    } else if (!length) {
        length = GetEnvironmentVariableW(L"LOCALAPPDATA", home, CAP);
        if (!length || length + 17 >= CAP) return fail(L"Windows LocalAppData is unavailable");
        wcscat(home, L"\\graphify-plugin");
        SetEnvironmentVariableW(L"GRAPHIFY_PLUGIN_HOME", home);
    }
    if (!GetSystemDirectoryW(powershell, CAP) || wcslen(powershell) + 45 >= CAP)
        return fail(L"Cannot locate Windows PowerShell");
    wcscat(powershell, L"\\WindowsPowerShell\\v1.0\\powershell.exe");
    if (swprintf(bootstrap, CAP, L"%ls\\plugin\\bootstrap.ps1", root) < 0 ||
        swprintf(manager, CAP, L"%ls\\graphify\\plugin_runtime.py", root) < 0 ||
        swprintf(marker, CAP, L"%ls\\bootstrap\\python-path.txt", home) < 0 ||
        swprintf(uv, CAP, L"%ls\\bootstrap\\uv.exe", home) < 0)
        return fail(L"Plugin path exceeds Windows limits");
    int code = 0;
    if (!durable) {
        SetEnvironmentVariableW(L"GRAPHIFY_PLUGIN_BOOTSTRAP_ONLY", L"1");
        wchar_t *setup[] = {L"-NoLogo", L"-NoProfile", L"-NonInteractive", L"-ExecutionPolicy", L"Bypass", L"-File", bootstrap};
        code = launch(powershell, 7, setup);
        SetEnvironmentVariableW(L"GRAPHIFY_PLUGIN_BOOTSTRAP_ONLY", NULL);
        if (code) return code;
    }
    FILE *file = _wfopen(marker, L"rb");
    if (!file) return fail(L"Private interpreter discovery did not complete");
    char utf8[CAP * 4];
    size_t count = fread(utf8, 1, sizeof(utf8) - 1, file);
    fclose(file);
    utf8[count] = 0;
    wchar_t python[CAP];
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, -1, python, CAP))
        return fail(L"Private interpreter path is invalid");
    wchar_t **arguments = calloc((size_t)argc + 8, sizeof(wchar_t *));
    if (!arguments) return fail(L"Cannot allocate runtime arguments");
    int used = 0;
    arguments[used++] = L"-I";
    if (durable) {
        arguments[used++] = dispatcher;
        if (!wcscmp(executable, L"graphify-python.exe")) arguments[used++] = L"python";
        else if (!wcscmp(executable, L"graphify.exe")) arguments[used++] = L"cli";
    } else {
        arguments[used++] = manager;
        arguments[used++] = L"--root"; arguments[used++] = root;
        arguments[used++] = L"--home"; arguments[used++] = home;
        arguments[used++] = L"--uv"; arguments[used++] = uv;
    }
    for (int i = 1; i < argc; ++i) arguments[used++] = argv[i];
    wchar_t debug[16];
    if (GetEnvironmentVariableW(L"GRAPHIFY_PLUGIN_LOG_LEVEL", debug, 16) && !wcscmp(debug, L"DEBUG"))
        log_message(L"DEBUG", L"Starting the private runtime manager");
    code = launch(python, used, arguments);
    free(arguments);
    return code;
}
