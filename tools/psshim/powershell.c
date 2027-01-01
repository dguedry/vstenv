/* powershell.exe for a Wine prefix, in place of Wine's stub.

   Wine's powershell.exe runs nothing and exits 0 for any command. Most callers
   are happy with that: an installer's "configure the service" script that does
   nothing and reports success is better than one that fails. One question it
   gets wrong is "is this program running?": an exit code of 0 means "yes", so
   electron-builder installers (Softube Central, 2026-10-30) asked whether their
   app was running, were told it always was, and stopped for ever with "<App>
   cannot be closed".

   This answers that question honestly and keeps the stub's behaviour for the
   rest. A command that queries Win32_Process for executables under a folder
   (`$_.Path.StartsWith('<folder>' ...)`) is answered from the real process
   list: exit 0 if one runs, 1 if none; a command that also stops them
   (Stop-Process, .Terminate(), taskkill) ends them and exits 0.

   A service script run with -File is the other case the stub broke: its
   "success" without doing anything left an old service running, so the new
   executable could not replace it, and never pointed the service at the new
   one (Softube's Installer Helper, whose service.ps1 takes stop | start <exe>
   | restart | remove | pace-running). A script that declares its service as
   `$name = '<service>'` and switches on those actions is carried out here
   through the service control manager -- which Wine implements, where its
   sc.exe has no `config` -- reading the names it needs (the dependency in
   `$pace = '...'`, the display name in `-DisplayName '...'`) from the script.

   Start-Process is the third case (Minimal Hub, 2026-11-04). The Hub installs
   its products by writing a script of `Start-Process -FilePath '<installer>'
   -ArgumentList '/VERYSILENT ...' -PassThru` lines followed by `Wait-Process`,
   and runs it elevated through `powershell -Command "$p = Start-Process
   -FilePath '<Hub>' -ArgumentList '--run-elevated-ps1 "<script>"' -Verb RunAs
   -Wait -PassThru; exit $p.ExitCode"`; the Hub then runs `powershell -File
   <script>`. The stub's success at the first step meant "installed" with
   nothing run and the download deleted. Both steps are carried out here: a
   -Command with Start-Process starts that program (and, with -Wait, waits and
   returns its exit code); a -File script made of Start-Process lines runs
   each one in turn, waiting, and exits 1 if any failed -- `New-Item
   -ItemType Directory` and `Remove-Item` lines in it are honoured too, so the
   installers' log folder exists and the downloads are cleaned up as the
   script intends. There is no elevation under Wine, so -Verb RunAs is simply
   a start.

   A question for $PSVersionTable is answered with 5.1, the version Windows ships
   (Waves Central refuses to start without an answer).

   Get-AuthenticodeSignature '<file>' | ConvertTo-Json verifies the file's signature and
   answers as PowerShell does. Electron apps check a downloaded update this way before
   they install it (Slate Audio Center, Softube Central, UA Connect, UJAM); an empty
   answer meant no update, every time (2026-12-28).

   Start-Process (or start, saps, explorer, [Diagnostics.Process]::Start) with a web
   address opens it in the browser. The "open" package many Electron apps use for their
   sign-in page runs `-EncodedCommand` with `Start "https://..."`; the stub's success
   meant no browser and no message (2026-12-28).

   Anything else exits 0, exactly as the stub did. Every call is logged to
   %LOCALAPPDATA%\vstenv-powershell.log so the next surprise can be read, and one that was
   not understood to vstenv-powershell-unknown.log, with who asked and the script's text. */
#include <windows.h>
#include <tlhelp32.h>
#include <wincrypt.h>
#include <stdio.h>
#include <wchar.h>
#include <wctype.h>
#include <shellapi.h>
#include <shlobj.h>
#include <softpub.h>
#include <wintrust.h>

/* %LOCALAPPDATA%\<name>, opened to append; a full file (1 MB) becomes <name>.1 first, so
   the newest calls are always there. */
static HANDLE open_log(const wchar_t *name)
{
    wchar_t path[MAX_PATH + 64], old[MAX_PATH + 64];
    DWORD n = GetEnvironmentVariableW(L"LOCALAPPDATA", path, MAX_PATH);
    if (!n || n > MAX_PATH - 48) return INVALID_HANDLE_VALUE;
    wcscat(path, L"\\"); wcscat(path, name);
    WIN32_FILE_ATTRIBUTE_DATA d;
    if (GetFileAttributesExW(path, GetFileExInfoStandard, &d) && d.nFileSizeLow > 1 << 20)
    {
        wcscpy(old, path); wcscat(old, L".1");
        MoveFileExW(path, old, MOVEFILE_REPLACE_EXISTING);
    }
    return CreateFileW(path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_ALWAYS, 0, NULL);
}

/* One line of UTF-8, in one write. */
static void append_line(const wchar_t *name, const wchar_t *line)
{
    int len = WideCharToMultiByte(CP_UTF8, 0, line, -1, NULL, 0, NULL, NULL);
    char *buf = len > 0 ? malloc(len + 2) : NULL;
    if (!buf) return;
    WideCharToMultiByte(CP_UTF8, 0, line, -1, buf, len, NULL, NULL);
    memcpy(buf + len - 1, "\r\n", 2);
    HANDLE h = open_log(name); DWORD w;
    if (h != INVALID_HANDLE_VALUE) { WriteFile(h, buf, len + 1, &w, NULL); CloseHandle(h); }
    free(buf);
}

/* At most `max` characters of text on one line: line ends become U+23CE, tabs spaces. malloc'd. */
static wchar_t *one_line(const wchar_t *text, size_t max)
{
    size_t len = wcslen(text), n = 0;
    if (len > max) len = max;
    wchar_t *out = calloc(len + 1, sizeof(wchar_t));
    for (size_t i = 0; out && i < len; i++)
    {
        if (text[i] == L'\r') continue;
        out[n++] = text[i] == L'\n' ? 0x23ce : text[i] < L' ' ? L' ' : text[i];
    }
    return out;
}

static void log_line(const wchar_t *what, const wchar_t *cmd, int rc)
{
    wchar_t *text = one_line(cmd, 6000), *line = text ? calloc(wcslen(text) + 128, sizeof(wchar_t)) : NULL;
    SYSTEMTIME t; GetLocalTime(&t);
    if (line)
    {
        swprintf(line, wcslen(text) + 128, L"%04d-%02d-%02d %02d:%02d:%02d %ls -> %d: %ls",
                 t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond, what, rc, text);
        append_line(L"vstenv-powershell.log", line);
    }
    free(text); free(line);
}

/* The program that ran us, by file name; past the shells in between. */
static void caller(wchar_t *name, size_t size)
{
    name[0] = 0;
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) return;
    DWORD pid = GetCurrentProcessId();
    for (int depth = 0; depth < 6; depth++)
    {
        PROCESSENTRY32W pe = { sizeof pe };
        DWORD parent = 0;
        for (BOOL ok = Process32FirstW(snap, &pe); ok; ok = Process32NextW(snap, &pe))
            if (pe.th32ProcessID == pid) { parent = pe.th32ParentProcessID; break; }
        if (!parent || parent == pid) break;
        BOOL found = FALSE;
        for (BOOL ok = Process32FirstW(snap, &pe); ok; ok = Process32NextW(snap, &pe))
            if (pe.th32ProcessID == parent) { found = TRUE; break; }
        if (!found) break;
        wcsncpy(name, pe.szExeFile, size - 1); name[size - 1] = 0;
        if (_wcsicmp(name, L"cmd.exe") && _wcsicmp(name, L"powershell.exe") && _wcsicmp(name, L"start.exe")) break;
        pid = parent;
    }
    CloseHandle(snap);
}

static const wchar_t *find_ci(const wchar_t *hay, const wchar_t *needle)
{
    size_t n = wcslen(needle);
    for (; *hay; hay++) if (!_wcsnicmp(hay, needle, n)) return hay;
    return NULL;
}

/* -EncodedCommand <base64 of UTF-16LE>: decode it, so the patterns below see it. */
static wchar_t *decoded_command(const wchar_t *cmdline)
{
    const wchar_t *p = find_ci(cmdline, L"-enc");
    if (!p) return NULL;
    while (*p && !iswspace(*p)) p++;
    while (iswspace(*p)) p++;
    const wchar_t *e = p; while (*e && !iswspace(*e)) e++;
    DWORD len = 0;
    if (e == p || !CryptStringToBinaryW(p, (DWORD)(e - p), CRYPT_STRING_BASE64, NULL, &len, NULL, NULL)) return NULL;
    BYTE *buf = calloc(1, len + 2);
    if (!buf || !CryptStringToBinaryW(p, (DWORD)(e - p), CRYPT_STRING_BASE64, buf, &len, NULL, NULL)) { free(buf); return NULL; }
    return (wchar_t *)buf;
}

/* The folder in `.StartsWith('<folder>'` / `.StartsWith("<folder>"`, or NULL. */
static wchar_t *startswith_folder(const wchar_t *cmd)
{
    const wchar_t *p = find_ci(cmd, L"StartsWith(");
    if (!p) return NULL;
    p += 11;
    while (*p == L' ') p++;
    wchar_t q = *p;
    if (q != L'\'' && q != L'"') return NULL;
    const wchar_t *s = ++p, *e = wcschr(s, q);
    if (!e || e == s) return NULL;
    wchar_t *out = calloc(e - s + 1, sizeof(wchar_t));
    if (out) wcsncpy(out, s, e - s);
    return out;
}

/* Processes whose executable lies under `folder`; with `stop`, end them. */
static int running_under(const wchar_t *folder, BOOL stop)
{
    size_t n = wcslen(folder);
    int found = 0;
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) return 0;
    PROCESSENTRY32W pe = { sizeof pe };
    for (BOOL ok = Process32FirstW(snap, &pe); ok; ok = Process32NextW(snap, &pe))
    {
        if (pe.th32ProcessID == GetCurrentProcessId()) continue;
        HANDLE h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | (stop ? PROCESS_TERMINATE : 0), FALSE, pe.th32ProcessID);
        if (!h) continue;
        wchar_t image[MAX_PATH * 2]; DWORD sz = MAX_PATH * 2;
        if (QueryFullProcessImageNameW(h, 0, image, &sz) && sz >= n && !_wcsnicmp(image, folder, n))
        {
            found++;
            if (stop) TerminateProcess(h, 1);
        }
        CloseHandle(h);
    }
    CloseHandle(snap);
    return found;
}

/* ---- service scripts ------------------------------------------------------------ */

/* The value of `<var> = '<value>'` or of `<flag> '<value>'` in a script, or NULL. */
static wchar_t *quoted_after(const wchar_t *text, const wchar_t *key)
{
    const wchar_t *p = find_ci(text, key);
    if (!p) return NULL;
    p += wcslen(key);
    while (*p == L' ' || *p == L'=' || *p == L'\t') p++;
    if (*p != L'\'' && *p != L'"') return NULL;
    wchar_t q = *p; const wchar_t *s = ++p, *e = wcschr(s, q);
    if (!e || e == s) return NULL;
    wchar_t *out = calloc(e - s + 1, sizeof(wchar_t));
    if (out) wcsncpy(out, s, e - s);
    return out;
}

static wchar_t *read_text(const wchar_t *path)
{
    HANDLE h = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) return NULL;
    DWORD size = GetFileSize(h, NULL), got = 0;
    char *raw = calloc(1, size + 4);
    if (!raw || !ReadFile(h, raw, size, &got, NULL)) { CloseHandle(h); free(raw); return NULL; }
    CloseHandle(h);
    if (got >= 2 && (BYTE)raw[0] == 0xff && (BYTE)raw[1] == 0xfe)      /* UTF-16LE with BOM */
        return wcsdup((wchar_t *)(raw + 2));
    int skip = (got >= 3 && (BYTE)raw[0] == 0xef && (BYTE)raw[1] == 0xbb && (BYTE)raw[2] == 0xbf) ? 3 : 0;
    int n = MultiByteToWideChar(CP_UTF8, 0, raw + skip, got - skip, NULL, 0);
    wchar_t *w = calloc(n + 1, sizeof(wchar_t));
    if (w) MultiByteToWideChar(CP_UTF8, 0, raw + skip, got - skip, w, n);
    free(raw);
    return w;
}

/* argv after "-File <script>": the script path, then its arguments. */
static int file_args(wchar_t **script, wchar_t **action, wchar_t **arg)
{
    int argc; wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv) return 0;
    for (int i = 1; i < argc - 1; i++)
        if (!_wcsicmp(argv[i], L"-File") || !_wcsicmp(argv[i], L"-f"))
        {
            *script = argv[i + 1];
            *action = i + 2 < argc ? argv[i + 2] : NULL;
            *arg = i + 3 < argc ? argv[i + 3] : NULL;
            /* named parameters: -Action x -Exe y */
            for (int j = i + 2; j < argc - 1; j++)
            {
                if (!_wcsicmp(argv[j], L"-Action")) *action = argv[j + 1];
                else if (!_wcsicmp(argv[j], L"-Exe")) *arg = argv[j + 1];
            }
            return 1;
        }
    return 0;
}

static DWORD service_pid(SC_HANDLE svc, DWORD *state)
{
    SERVICE_STATUS_PROCESS st; DWORD need;
    if (!QueryServiceStatusEx(svc, SC_STATUS_PROCESS_INFO, (BYTE *)&st, sizeof st, &need)) { *state = 0; return 0; }
    *state = st.dwCurrentState;
    return st.dwProcessId;
}

static BOOL wait_state(SC_HANDLE svc, DWORD want, int seconds)
{
    DWORD state;
    for (int i = 0; i < seconds * 4; i++) { service_pid(svc, &state); if (state == want) return TRUE; Sleep(250); }
    return FALSE;
}

static BOOL wait_exit(DWORD pid, int seconds)
{
    if (!pid) return TRUE;
    HANDLE h = OpenProcess(SYNCHRONIZE, FALSE, pid);
    if (!h) return TRUE;                      /* already gone */
    BOOL gone = WaitForSingleObject(h, seconds * 1000) == WAIT_OBJECT_0;
    CloseHandle(h);
    return gone;
}

/* Stop it and wait until its process has exited, so its executable can be replaced. */
static int svc_stop(SC_HANDLE svc)
{
    DWORD state, pid = service_pid(svc, &state);
    if (state == SERVICE_STOPPED || !state) return 0;
    SERVICE_STATUS st;
    if (state != SERVICE_STOP_PENDING) ControlService(svc, SERVICE_CONTROL_STOP, &st);
    if (!wait_exit(pid, 60))
    {
        SERVICE_FAILURE_ACTIONSW none = { 0 };
        ChangeServiceConfig2W(svc, SERVICE_CONFIG_FAILURE_ACTIONS, &none);   /* or it is restarted */
        HANDLE h = OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, FALSE, pid);
        if (h) { TerminateProcess(h, 1); WaitForSingleObject(h, 10000); CloseHandle(h); }
    }
    wait_state(svc, SERVICE_STOPPED, 10);
    return 0;
}

static void svc_recovery(SC_HANDLE svc)
{
    SC_ACTION a[3] = { { SC_ACTION_RESTART, 0 }, { SC_ACTION_RESTART, 0 }, { SC_ACTION_RESTART, 0 } };
    SERVICE_FAILURE_ACTIONSW fa = { 0, NULL, NULL, 3, a };
    ChangeServiceConfig2W(svc, SERVICE_CONFIG_FAILURE_ACTIONS, &fa);
}

static int svc_start(SC_HANDLE svc)
{
    svc_recovery(svc);
    DWORD state; service_pid(svc, &state);
    if (state == SERVICE_RUNNING) return 0;
    if (state != SERVICE_START_PENDING) StartServiceW(svc, 0, NULL);
    return wait_state(svc, SERVICE_RUNNING, 60) ? 0 : 2;
}

/* A service.ps1-style script: carried out here. Returns -1 when it is not one. */
static int service_script(wchar_t **what)
{
    wchar_t *script, *action, *arg;
    if (!file_args(&script, &action, &arg) || !action) return -1;
    wchar_t *text = read_text(script);
    if (!text) return -1;
    wchar_t *name = quoted_after(text, L"$name");
    if (!name || !find_ci(text, L"switch") || !find_ci(text, L"'stop'") || !find_ci(text, L"'start'")) return -1;
    wchar_t *dep = quoted_after(text, L"$pace");
    wchar_t *display = quoted_after(text, L"-DisplayName");
    SC_HANDLE scm = OpenSCManagerW(NULL, NULL, SC_MANAGER_ALL_ACCESS);
    if (!scm) return -1;
    SC_HANDLE svc = OpenServiceW(scm, name, SERVICE_ALL_ACCESS);
    int rc = 0;
    if (!_wcsicmp(action, L"stop")) { *what = L"service stop"; if (svc) rc = svc_stop(svc); }
    else if (!_wcsicmp(action, L"start") && arg)
    {
        *what = L"service start";
        wchar_t path[MAX_PATH * 2]; swprintf(path, MAX_PATH * 2, L"\"%ls\"", arg);
        wchar_t deps[256] = { 0 };                    /* double-NUL-terminated list */
        if (dep) wcsncpy(deps, dep, 250);
        if (svc)
        {
            if (!ChangeServiceConfigW(svc, SERVICE_NO_CHANGE, SERVICE_NO_CHANGE, SERVICE_NO_CHANGE, path,
                                      NULL, NULL, dep ? deps : NULL, NULL, NULL, NULL)) rc = 2;
        }
        else if (!(svc = CreateServiceW(scm, name, display ? display : name, SERVICE_ALL_ACCESS, SERVICE_WIN32_OWN_PROCESS,
                                        SERVICE_AUTO_START, SERVICE_ERROR_NORMAL, path, NULL, NULL, dep ? deps : NULL, NULL, NULL))) rc = 2;
        if (!rc) rc = svc_start(svc);
    }
    else if (!_wcsicmp(action, L"restart")) { *what = L"service restart"; if (svc) rc = svc_start(svc); }
    else if (!_wcsicmp(action, L"remove")) { *what = L"service remove"; if (svc) { svc_stop(svc); DeleteService(svc); } }
    else if (dep && find_ci(action, L"-running"))     /* pace-running: is the dependency running? */
    {
        *what = L"dependency running?";
        SC_HANDLE d = OpenServiceW(scm, dep, SERVICE_QUERY_STATUS);
        DWORD state = 0; if (d) { service_pid(d, &state); CloseServiceHandle(d); }
        rc = state == SERVICE_RUNNING ? 0 : 1;
    }
    else { rc = -1; }
    if (svc) CloseServiceHandle(svc);
    CloseServiceHandle(scm);
    return rc;
}

/* A call nothing here understood: when, who asked, the command, and the text of the -File
   script, which is often a temporary file that is gone a moment later. One line with tabs
   between; Health shows them and the person can send them to us (psscripts.py). */
static void log_unknown(const wchar_t *cmd)
{
    wchar_t who[MAX_PATH], *script = NULL, *action, *arg, *text = NULL;
    caller(who, MAX_PATH);
    if (file_args(&script, &action, &arg)) text = read_text(script);
    wchar_t *c = one_line(cmd, 8000), *b = one_line(text ? text : L"", 12000);
    size_t len = (c ? wcslen(c) : 0) + (b ? wcslen(b) : 0) + MAX_PATH + 64;
    wchar_t *line = calloc(len, sizeof(wchar_t));
    SYSTEMTIME t; GetLocalTime(&t);
    if (c && b && line)
    {
        swprintf(line, len, L"%04d-%02d-%02d %02d:%02d:%02d\t%ls\t%ls\t%ls",
                 t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond, who, c, b);
        append_line(L"vstenv-powershell-unknown.log", line);
    }
    free(c); free(b); free(line); free(text);
}

/* ---- Start-Process ---------------------------------------------------------------- */

/* The PowerShell string literal at p ('...' with '' for a quote, or "..."):
   malloc'd text, and *endp just past its closing quote. NULL if p is not one. */
static wchar_t *ps_string(const wchar_t *p, const wchar_t **endp)
{
    while (*p == L' ' || *p == L'\t') p++;
    wchar_t q = *p;
    if (q != L'\'' && q != L'"') return NULL;
    wchar_t *out = calloc(wcslen(p) + 1, sizeof(wchar_t));
    if (!out) return NULL;
    size_t n = 0;
    for (p++; *p; p++)
    {
        if (*p == q)
        {
            if (q == L'\'' && p[1] == L'\'') { out[n++] = q; p++; continue; }
            break;
        }
        out[n++] = *p;
    }
    if (*p != q) { free(out); return NULL; }
    if (endp) *endp = p + 1;
    return out;
}

/* The literal after `-Name` within this statement (up to the next newline or
   semicolon), or NULL. */
static wchar_t *param(const wchar_t *stmt, const wchar_t *name)
{
    const wchar_t *end = stmt;
    while (*end && *end != L'\n' && *end != L';') end++;
    const wchar_t *p = find_ci(stmt, name);
    if (!p || p >= end) return NULL;
    return ps_string(p + wcslen(name), NULL);
}

/* Start exe with args in its own folder; with wait, its exit code, else 0.
   -1 if it could not be started. */
static int start_process(const wchar_t *exe, const wchar_t *args, BOOL wait)
{
    size_t len = wcslen(exe) + (args ? wcslen(args) : 0) + 8;
    wchar_t *cmdline = calloc(len, sizeof(wchar_t));
    if (!cmdline) return -1;
    swprintf(cmdline, len, L"\"%ls\"%ls%ls", exe, args && *args ? L" " : L"", args ? args : L"");
    wchar_t *dir = wcsdup(exe), *slash = dir ? wcsrchr(dir, L'\\') : NULL;
    if (slash) *slash = 0;
    STARTUPINFOW si = { sizeof si }; PROCESS_INFORMATION pi = { 0 };
    BOOL ok = CreateProcessW(NULL, cmdline, NULL, NULL, FALSE, 0, NULL, slash ? dir : NULL, &si, &pi);
    free(cmdline); free(dir);
    if (!ok) return -1;
    DWORD code = 0;
    if (wait) { WaitForSingleObject(pi.hProcess, INFINITE); GetExitCodeProcess(pi.hProcess, &code); }
    CloseHandle(pi.hThread); CloseHandle(pi.hProcess);
    return wait ? (int)code : 0;
}

/* Every Start-Process in `text`, in order, each waited for: 0 if all exited 0,
   1 otherwise, -1 if there is none. New-Item -ItemType Directory and
   Remove-Item lines are carried out on the way. */
static int run_start_processes(const wchar_t *text, BOOL wait_each)
{
    int found = 0, failed = 0;
    for (const wchar_t *p = text; (p = find_ci(p, L"Start-Process")); p += 13)
    {
        wchar_t *exe = param(p, L"-FilePath");
        if (!exe) continue;
        wchar_t *args = param(p, L"-ArgumentList");
        found++;
        int rc = start_process(exe, args, wait_each);
        if (rc != 0) failed++;
        free(exe); free(args);
    }
    if (!found) return -1;
    for (const wchar_t *p = text; (p = find_ci(p, L"Remove-Item")); p += 11)
    {
        wchar_t *path = param(p, L"-Path");
        if (!path) path = ps_string(p + 11, NULL);
        if (!path) { const wchar_t *f = find_ci(p, L"-Force"); if (f) path = ps_string(f + 6, NULL); }
        if (path) { DeleteFileW(path); free(path); }
    }
    return failed ? 1 : 0;
}

static void make_directories(const wchar_t *text)
{
    for (const wchar_t *p = text; (p = find_ci(p, L"New-Item")); p += 8)
    {
        if (!find_ci(p, L"Directory")) continue;
        wchar_t *path = param(p, L"-Path");
        if (path) { SHCreateDirectoryExW(NULL, path, NULL); free(path); }
    }
}

/* `-File <script>` whose body is Start-Process lines (the Hub's install script). */
static int start_process_script(void)
{
    wchar_t *script, *action, *arg;
    if (!file_args(&script, &action, &arg)) return -1;
    wchar_t *text = read_text(script);
    if (!text || !find_ci(text, L"Start-Process")) return -1;
    make_directories(text);
    return run_start_processes(text, TRUE);
}

/* `start "C:\\folder\\program.exe"`: the program without -FilePath in front, under any of the
   command's names. Native Access opens an installed product this way, with a stray slash
   in the path (`start "C:\\Program Files\\...\\Kontakt 8\\/Kontakt 8.exe"`); the stub said
   it had worked and nothing opened. The command must be that and nothing else, with a full
   path; only -Wait, -Verb, -WindowStyle and -ArgumentList may follow. -1 if it is not. */
static int start_path(const wchar_t *text)
{
    static const wchar_t *names[] = { L"Start-Process", L"start", L"saps", NULL };
    while (iswspace(*text) || *text == L'&') text++;
    const wchar_t *p = NULL;
    for (const wchar_t **k = names; *k && !p; k++)
    {
        size_t n = wcslen(*k);
        if (!_wcsnicmp(text, *k, n) && iswspace(text[n])) p = text + n;
    }
    if (!p) return -1;
    while (iswspace(*p)) p++;
    const wchar_t *rest = NULL;
    wchar_t *path = ps_string(p, &rest);
    if (!path)
    {
        size_t n = wcscspn(p, L" \t\r\n;'\"");
        if (!(path = calloc(n + 1, sizeof(wchar_t)))) return -1;
        wcsncpy(path, p, n); rest = p + n;
    }
    BOOL full = (iswalpha(path[0]) && path[1] == L':' && (path[2] == L'\\' || path[2] == L'/')) || !wcsncmp(path, L"\\\\", 2);
    while (iswspace(*rest)) rest++;
    if (!full || wcspbrk(path, L"$`*?<>|") || wcspbrk(rest, L";|&\n") || (*rest && *rest != L'-')) { free(path); return -1; }
    size_t out = 0;                                 /* one backslash between names, a UNC path's first two kept */
    for (size_t i = 0; path[i]; i++)
    {
        wchar_t c = path[i] == L'/' ? L'\\' : path[i];
        if (c == L'\\' && out > 1 && path[out - 1] == L'\\') continue;
        path[out++] = c;
    }
    path[out] = 0;
    wchar_t *args = param(rest, L"-ArgumentList");
    int rc;
    if (out > 4 && !_wcsicmp(path + out - 4, L".exe")) rc = start_process(path, args, find_ci(rest, L"-Wait") != NULL);
    else rc = (INT_PTR)ShellExecuteW(NULL, L"open", path, args, NULL, SW_SHOWNORMAL) > 32 ? 0 : 1;   /* a folder, a document */
    free(path); free(args);
    return rc < 0 ? 1 : rc;
}

/* `-Command "... Start-Process -FilePath '<exe>' ... [-Wait] ..."`, or the same
   command with no -Command in front of it, as given on the command line (after
   CommandLineToArgvW, so \" is already "). */
static int start_process_command(void)
{
    int argc; wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv) return -1;
    int i = 1;
    for (; i < argc; i++) if (!_wcsicmp(argv[i], L"-Command") || !_wcsicmp(argv[i], L"-c")) break;
    if (i >= argc - 1)
    {
        /* No -Command: as PowerShell does, the first argument that is not one of its own
           switches starts the command, and everything after it belongs to the command
           (`powershell.exe Start-Process -FilePath '<exe>' ... -Verb runAs`: the UJAM App
           starting its install service, and Electron apps elevating a batch file). */
        static const wchar_t *with_value[] = { L"-ExecutionPolicy", L"-ep", L"-WindowStyle", L"-w", L"-InputFormat",
                                               L"-OutputFormat", L"-Version", L"-PSConsoleFile", L"-ConfigurationName", NULL };
        for (i = 1; i < argc; i++)
        {
            if (argv[i][0] != L'-' && argv[i][0] != L'/') break;
            if (!_wcsicmp(argv[i], L"-File") || !_wcsicmp(argv[i], L"-f") || !_wcsicmp(argv[i], L"-EncodedCommand")
                || !_wcsicmp(argv[i], L"-enc") || !_wcsicmp(argv[i], L"-e")) return -1;
            for (const wchar_t **v = with_value; *v; v++) if (!_wcsicmp(argv[i], *v)) { i++; break; }
        }
        if (i >= argc) return -1;
        i--;                                    /* the command is argv[i + 1 ...], as after -Command */
    }
    size_t len = 1; for (int j = i + 1; j < argc; j++) len += wcslen(argv[j]) + 1;
    wchar_t *text = calloc(len, sizeof(wchar_t));
    if (!text) return -1;
    for (int j = i + 1; j < argc; j++) { wcscat(text, argv[j]); if (j < argc - 1) wcscat(text, L" "); }
    int rc = find_ci(text, L"Start-Process") ? run_start_processes(text, find_ci(text, L"-Wait") != NULL) : -1;
    if (rc < 0) rc = start_path(text);
    free(text);
    return rc;
}

/* A command that starts a web address: open it in the browser. 0 if one was opened, 1 if
   that failed, -1 if this is not such a command. Only http(s): a program's path keeps
   going through start_process_command. */
static int open_link(const wchar_t *cmd)
{
    static const wchar_t *starts[] = { L"Start-Process", L"start", L"saps", L"explorer.exe", L"explorer", L"::Start(", NULL };
    for (const wchar_t *u = cmd; (u = find_ci(u, L"http")); u += 4)
    {
        if (_wcsnicmp(u, L"http://", 7) && _wcsnicmp(u, L"https://", 8)) continue;
        const wchar_t *b = u;               /* back over the quote (\" on a command line) and blanks */
        while (b > cmd && wcschr(L" \t'\"`\\", b[-1])) b--;
        if (b - cmd >= 9 && !_wcsnicmp(b - 9, L"-FilePath", 9)) { b -= 9; while (b > cmd && iswspace(b[-1])) b--; }
        BOOL start = FALSE;
        for (const wchar_t **k = starts; *k && !start; k++)
        {
            size_t n = wcslen(*k);
            if ((size_t)(b - cmd) < n || _wcsnicmp(b - n, *k, n)) continue;
            const wchar_t *before = b - n;  /* a word of its own, not the end of another one */
            start = **k == L':' || before == cmd || wcschr(L" \t\r\n;&|{('\"\\", before[-1]);
        }
        if (!start) continue;
        size_t len = wcscspn(u, L" \t\r\n'\"`\\");
        if (u == b || !wcschr(L"'\"`", u[-1])) len = min(len, wcscspn(u, L";)"));     /* not quoted: ends with the statement */
        wchar_t *url = calloc(len + 1, sizeof(wchar_t));
        if (!url) return -1;
        wcsncpy(url, u, len);
        int rc = (INT_PTR)ShellExecuteW(NULL, L"open", url, NULL, NULL, SW_SHOWNORMAL) > 32 ? 0 : 1;
        free(url);
        return rc;
    }
    return -1;
}

/* `text` to stdout as UTF-8. */
static void put(const wchar_t *text)
{
    int n = WideCharToMultiByte(CP_UTF8, 0, text, -1, NULL, 0, NULL, NULL);
    char *out = n > 0 ? malloc(n) : NULL;
    DWORD written;
    if (!out) return;
    WideCharToMultiByte(CP_UTF8, 0, text, -1, out, n, NULL, NULL);
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), out, n - 1, &written, NULL);
    free(out);
}

/* `text` as a JSON string, or null. */
static void put_json(const wchar_t *text)
{
    if (!text) { put(L"null"); return; }
    wchar_t *out = calloc(wcslen(text) * 6 + 3, sizeof(wchar_t)), *o = out;
    if (!out) { put(L"null"); return; }
    *o++ = L'"';
    for (; *text; text++)
    {
        if (*text == L'"' || *text == L'\\') { *o++ = L'\\'; *o++ = *text; }
        else if (*text < 0x20) o += swprintf(o, 7, L"\\u%04x", *text);
        else *o++ = *text;
    }
    *o++ = L'"';
    put(out);
    free(out);
}

/* A certificate's subject or issuer as .NET writes it: `CN=Name, O="Company, Inc.", C=US`. Malloc'd. */
static wchar_t *cert_name(CERT_NAME_BLOB *name)
{
    DWORD flags = CERT_X500_NAME_STR | CERT_NAME_STR_REVERSE_FLAG;
    DWORD n = CertNameToStrW(X509_ASN_ENCODING, name, flags, NULL, 0);
    wchar_t *out = n > 1 ? calloc(n, sizeof(wchar_t)) : NULL;
    if (out) CertNameToStrW(X509_ASN_ENCODING, name, flags, out, n);
    return out;
}

/* Roots that only sign code, by SHA-256 fingerprint. Wine takes its trusted roots from Linux,
   whose list is for web sites and has none of these, so a genuine Softube or Universal Audio
   file would not lead anywhere. From the list of Microsoft's root program (Included, no server
   authentication), https://www.ccadb.org/resources, read 2026-12-28; the two cross-signed ones,
   the same key as Sectigo's R46, from crt.sectigo.com/SectigoPublicCodeSigningRootR46.p7c. */
static const wchar_t *const code_roots[] =
{
    L"7B9D553E1C92CB6E8803E137F4F287D4363757F5D44B37D52F9FCA22FB97DF86",  /* GlobalSign Code Signing Root R45 */
    L"26C6C5FD4928FD57A8A4C5724FDD279745869C60C338E262FFE901C31BD1DB2B",  /* GlobalSign Code Signing Root E45 */
    L"7E76260AE69A55D3F060B0FD18B2A8C01443C87B60791030C9FA0B0585101A38",  /* Sectigo Public Code Signing Root R46 */
    L"8F6371D8CC5AA7CA149667A98B5496398951E4319F7AFBCC6A660D673E438D0B",  /* Sectigo Public Code Signing Root E46 */
    L"7353B6D6C2D6DA4247773F3F07D075DECB5134212BEAD0928EF1F46115260941",  /* DigiCert CS RSA4096 Root G5 */
    L"26C56AD2208D1E9B152F66853BF4797CBEB7552C1F3F477251E8CB1AE7E797BF",  /* DigiCert CS ECC P384 Root G5 */
    L"253E3CA36E37E867EE68867B997B9EC724DCC3161063AB0393B54F2BB7B6C315",  /* SSL.com Code Signing RSA Root CA 2022 */
    L"E17DB396AFC136FF1D6DCDA4BB443DA2D817131855BE1C4B6FECEA221036722A",  /* SSL.com Code Signing ECC Root CA 2022 */
    L"BC7C4E46DA2DCF0C25866027B7D164D8EA0D2E82DECA3B520A67070947B7B5D4",  /* IdenTrust Commercial Root Code Signing RSA CA 2 */
    L"B80847FDA453BF6ED876CA7BC046A2481909E15B6ED376E665E7AD09F3864E71",  /* Entrust Code Signing Root Certification Authority - CSBR1 */
    L"5367F20C7ADE0E2BCA790915056D086B720C33C1FA2A2661ACF787E3292E1270",  /* Microsoft Identity Verification Root Certificate Authority 2020 */
    L"17A999FE8BB02FAE28C5EA8B0FDA68AE4828B6B589E13E27D9D5E4017F776418",  /* Sectigo Public Code Signing Root R46, signed by USERTrust */
    L"7DB9F7402A523DD338663B33D55AAD0DD08CB67E687DF0D4D98E7C5FCA27EFD1",  /* Sectigo Public Code Signing Root R46, signed by AAA Certificate Services */
};

static int is_code_root(const CERT_CONTEXT *cert)
{
    BYTE hash[32]; DWORD size = sizeof hash;
    wchar_t text[65];
    if (!CryptHashCertificate(0, CALG_SHA_256, 0, cert->pbCertEncoded, cert->cbCertEncoded, hash, &size) || size != 32) return 0;
    for (DWORD i = 0; i < 32; i++) swprintf(text + 2 * i, 3, L"%02X", hash[i]);
    for (size_t i = 0; i < sizeof code_roots / sizeof *code_roots; i++)
        if (!wcscmp(text, code_roots[i])) return 1;
    return 0;
}

/* The error flags of the signer's own certificate chain; 0 only when it leads to a root this
   computer trusts, or to one of code_roots, and is meant for signing code. WinVerifyTrust alone is not enough: Wine's called
   a file valid whose certificate anybody could have made (2026-12-28). */
static DWORD chain_errors(const CERT_CONTEXT *cert)
{
    char *usage[] = { (char *)szOID_PKIX_KP_CODE_SIGNING };
    CERT_CHAIN_PARA para = { sizeof para };
    const CERT_CHAIN_CONTEXT *chain = NULL;
    para.RequestedUsage.dwType = USAGE_MATCH_TYPE_AND;
    para.RequestedUsage.Usage.cUsageIdentifier = 1;
    para.RequestedUsage.Usage.rgpszUsageIdentifier = usage;
    if (!CertGetCertificateChain(NULL, cert, NULL, cert->hCertStore, &para, 0, NULL, &chain)) return ~0u;
    DWORD errors = chain->TrustStatus.dwErrorStatus;
    if (chain->cChain != 1 || !chain->rgpChain[0]->cElement) errors = ~0u;
    else if (errors && !(errors & ~(CERT_TRUST_IS_UNTRUSTED_ROOT | CERT_TRUST_IS_PARTIAL_CHAIN)))
    {
        const CERT_SIMPLE_CHAIN *path = chain->rgpChain[0];
        if (is_code_root(path->rgpElement[path->cElement - 1]->pCertContext)) errors = 0;
    }
    CertFreeCertificateChain(chain);
    return errors;
}

/* CryptMsgGetParam's answer, malloc'd, or NULL. */
static void *msg_param(HCRYPTMSG msg, DWORD type, DWORD *size)
{
    void *out;
    *size = 0;
    if (!CryptMsgGetParam(msg, type, 0, NULL, size) || !*size || !(out = calloc(1, *size))) return NULL;
    if (CryptMsgGetParam(msg, type, 0, out, size)) return out;
    free(out);
    return NULL;
}

/* Whether the signed attributes name the hash of this very content. The signature covers only
   the attributes; the content holds the file's hash. Wine compares the file with the content and
   the signature with the attributes, but not these two with each other, so a genuine signature
   could be moved to any other file (2026-12-28). */
static int content_is_signed(HCRYPTMSG msg)
{
    DWORD signer_size, content_size, size = 64, skip = 2;
    CMSG_SIGNER_INFO *signer = msg_param(msg, CMSG_SIGNER_INFO_PARAM, &signer_size);
    BYTE *content = msg_param(msg, CMSG_CONTENT_PARAM, &content_size), hash[64];
    int found = 0, ok = 0;
    if (signer && signer->HashAlgorithm.pszObjId && content && content_size > 6 && content[0] == 0x30)
    {
        ALG_ID id = CertOIDToAlgId(signer->HashAlgorithm.pszObjId);
        if (content[1] & 0x80) skip += content[1] & 0x7f;       /* what is hashed starts after the tag and length */
        if (id && skip < content_size
            && CryptHashCertificate(0, id, 0, content + skip, content_size - skip, hash, &size))
            for (DWORD i = 0; i < signer->AuthAttrs.cAttr; i++)
            {
                const CRYPT_ATTRIBUTE *a = &signer->AuthAttrs.rgAttr[i];
                if (strcmp(a->pszObjId, szOID_RSA_messageDigest)) continue;
                found++;
                ok = a->cValue == 1 && a->rgValue[0].cbData == size + 2 && a->rgValue[0].pbData[0] == 0x04
                     && a->rgValue[0].pbData[1] == size && !memcmp(a->rgValue[0].pbData + 2, hash, size);
            }
    }
    free(signer); free(content);
    return ok && found == 1;
}

/* `Get-AuthenticodeSignature [-LiteralPath|-FilePath] '<file>' | ConvertTo-Json`: verify the
   file with WinVerifyTrust and print the parts of PowerShell's answer that say who signed it
   and whether that holds. Status 0 (valid) comes from a verified signature and nothing else.
   `ConvertTo-Json test`, how the same apps ask whether ConvertTo-Json is there, prints "test". */
static int signature(const wchar_t *cmd)
{
    const wchar_t *p = find_ci(cmd, L"Get-AuthenticodeSignature");
    if (!p)
    {
        const wchar_t *t = find_ci(cmd, L"ConvertTo-Json test");
        if (!t || (t > cmd && !wcschr(L" \"", t[-1])) || (t[19] && !wcschr(L" \"", t[19]))) return -1;
        put(L"\"test\"\r\n");
        return 0;
    }
    if (!find_ci(p, L"ConvertTo-Json") || find_ci(p, L"where")) return -1;      /* another question about it */
    p += 25;
    while (iswspace(*p)) p++;
    if (!_wcsnicmp(p, L"-LiteralPath", 12)) p += 12;
    else if (!_wcsnicmp(p, L"-FilePath", 9)) p += 9;
    const wchar_t *end;
    wchar_t *file = ps_string(p, &end);
    if (!file) return -1;
    while (iswspace(*end)) end++;
    if (*end != L'|') { free(file); return -1; }
    if (GetFileAttributesW(file) == INVALID_FILE_ATTRIBUTES)
    {
        static const char err[] = "Get-AuthenticodeSignature : File was not found.\r\n";
        DWORD n;
        WriteFile(GetStdHandle(STD_ERROR_HANDLE), err, sizeof err - 1, &n, NULL);
        free(file);
        return 1;
    }

    GUID action = WINTRUST_ACTION_GENERIC_VERIFY_V2;
    WINTRUST_FILE_INFO info = { sizeof info, file, NULL, NULL };
    WINTRUST_DATA data = { sizeof data };
    data.dwUIChoice = WTD_UI_NONE;
    data.fdwRevocationChecks = WTD_REVOKE_NONE;
    data.dwUnionChoice = WTD_CHOICE_FILE;
    data.pFile = &info;
    data.dwStateAction = WTD_STATEACTION_VERIFY;
    LONG rc = WinVerifyTrust(INVALID_HANDLE_VALUE, &action, &data);

    wchar_t *subject = NULL, *issuer = NULL, thumb[64] = L"";
    DWORD errors = ~0u;
    int whole = 0;
    CRYPT_PROVIDER_DATA *prov = data.hWVTStateData ? WTHelperProvDataFromStateData(data.hWVTStateData) : NULL;
    CRYPT_PROVIDER_SGNR *signer = prov ? WTHelperGetProvSignerFromChain(prov, 0, FALSE, 0) : NULL;
    CRYPT_PROVIDER_CERT *cert = signer ? WTHelperGetProvCertFromChain(signer, 0) : NULL;
    if (cert && cert->pCert)
    {
        BYTE hash[20]; DWORD size = sizeof hash;
        errors = chain_errors(cert->pCert);
        whole = prov->csSigners == 1 && prov->hMsg && content_is_signed(prov->hMsg);
        subject = cert_name(&cert->pCert->pCertInfo->Subject);
        issuer = cert_name(&cert->pCert->pCertInfo->Issuer);
        if (CertGetCertificateContextProperty(cert->pCert, CERT_SHA1_HASH_PROP_ID, hash, &size))
            for (DWORD i = 0; i < size; i++) swprintf(thumb + 2 * i, 3, L"%02X", hash[i]);
    }
    data.dwStateAction = WTD_STATEACTION_CLOSE;
    WinVerifyTrust(INVALID_HANDLE_VALUE, &action, &data);

    /* System.Management.Automation.SignatureStatus */
    int status = 1; const wchar_t *text = L"The signature could not be verified.";
    if (rc == 0 && errors == 0 && whole && subject) { status = 0; text = L"Signature verified."; }
    else if (rc == TRUST_E_NOSIGNATURE) { status = 2; text = L"The file is not digitally signed."; }
    else if (rc == TRUST_E_BAD_DIGEST || (rc == 0 && !whole)) { status = 3; text = L"The contents of the file do not match its signature."; }
    else if (rc == TRUST_E_EXPLICIT_DISTRUST) { status = 4; text = L"The signer is not trusted."; }

    wchar_t number[128];
    put(L"{\"SignerCertificate\":");
    if (subject)
    {
        put(L"{\"Subject\":"); put_json(subject); put(L",\"Issuer\":"); put_json(issuer);
        put(L",\"Thumbprint\":"); put_json(thumb); put(L"}");
    }
    else put(L"null");
    swprintf(number, 128, L",\"TimeStamperCertificate\":null,\"Status\":%d,\"StatusMessage\":", status);
    put(number); put_json(text); put(L",\"Path\":"); put_json(file); put(L"}\r\n");
    swprintf(number, 128, L"signature status %d (WinVerifyTrust %08lx, chain %08lx, content %d)", status, rc, errors, whole);
    log_line(number, file, 0);
    free(subject); free(issuer); free(file);
    return 0;
}

/* `$PSVersionTable.PSVersion...`: the version of Windows PowerShell that Windows 10 and 11
   ship, 5.1.  The stub printed nothing, and Waves Central (V17, 2026-12-15), which asks for
   "{Major}.{Minor}" as it starts, said it "cannot access PowerShell" and stopped. */
static int ps_version(const wchar_t *cmd)
{
    const wchar_t *p = find_ci(cmd, L"$PSVersionTable");
    if (!p) return -1;
    const char *out;
    if (find_ci(p, L".Major") && find_ci(p, L".Minor")) out = "5.1\r\n";
    else if (find_ci(p, L".Major")) out = "5\r\n";
    else if (find_ci(p, L".Minor")) out = "1\r\n";
    else out = "5.1.19041.5486\r\n";
    DWORD n;
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), out, (DWORD)strlen(out), &n, NULL);
    return 0;
}

int wmain(void)
{
    const wchar_t *cmdline = GetCommandLineW();
    wchar_t *decoded = decoded_command(cmdline);
    const wchar_t *cmd = decoded ? decoded : cmdline;
    int rc = 0;
    wchar_t *folder = find_ci(cmd, L"Win32_Process") ? startswith_folder(cmd) : NULL;
    if (folder)
    {
        BOOL stop = find_ci(cmd, L"Stop-Process") || find_ci(cmd, L".Terminate(") || find_ci(cmd, L"taskkill");
        int n = running_under(folder, stop);
        rc = stop ? 0 : (n ? 0 : 1);
        log_line(stop ? L"stop processes" : (n ? L"running" : L"not running"), cmd, rc);
    }
    else
    {
        wchar_t *what = L"service script";
        int src = service_script(&what);
        if (src < 0 && (src = start_process_script()) >= 0) what = L"install script";
        if (src < 0 && (src = signature(cmd)) >= 0) what = L"signature";
        if (src < 0 && (src = open_link(cmd)) >= 0) what = L"link";
        if (src < 0 && (src = start_process_command()) >= 0) what = L"start-process";
        if (src < 0 && (src = ps_version(cmd)) >= 0) what = L"version";
        if (src >= 0) { rc = src; log_line(what, cmd, rc); }
        else { log_line(L"stub", cmd, rc); log_unknown(cmd); }
    }
    return rc;
}
