/*
 * winswhost: runs a WinSW service under Wine.
 *
 * WinSW (github.com/winsw/winsw) is the .NET service wrapper node-windows and
 * many other installers use: a copy of winsw.exe beside an XML file that names
 * the program to keep running. WinSW registers itself through WMI
 * (System.Management), which Wine Mono does not have, so `winsw install`
 * fails under Wine and the service never exists (UJAM App's "UJAM Install
 * Service", #50: "Could not connect to Installation Service").
 *
 * vstenv (vstenv/winsw.py) registers this program in WinSW's place, with the
 * XML's path as its one argument. It reads the same XML and does what WinSW's
 * service does: starts <executable> with its <argument>s (or <arguments>) in
 * <workingdirectory>, with the <env>s set, output appended to
 * <name>.out.log and <name>.err.log beside the XML, and stops it when the
 * service is stopped. Run outside the service manager it runs the program in
 * the foreground, for tests.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

static SERVICE_STATUS_HANDLE status_handle;
static SERVICE_STATUS status;
static HANDLE stop_event, job;
static wchar_t xml_path[MAX_PATH * 2];

static void set_state(DWORD state, DWORD exit_code)
{
    status.dwServiceType = SERVICE_WIN32_OWN_PROCESS;
    status.dwCurrentState = state;
    status.dwControlsAccepted = state == SERVICE_RUNNING ? SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN : 0;
    status.dwWin32ExitCode = exit_code;
    status.dwWaitHint = state == SERVICE_START_PENDING || state == SERVICE_STOP_PENDING ? 10000 : 0;
    if (status_handle) SetServiceStatus(status_handle, &status);
}

/* ---- the XML: only what WinSW's service reads to start the program ---------------- */

static wchar_t *read_utf8(const wchar_t *path)
{
    HANDLE f = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL,
                           OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return NULL;
    DWORD size = GetFileSize(f, NULL), got = 0;
    char *bytes = malloc(size + 1);
    if (!bytes || !ReadFile(f, bytes, size, &got, NULL)) { CloseHandle(f); free(bytes); return NULL; }
    CloseHandle(f);
    bytes[got] = 0;
    char *b = bytes;
    if (got >= 3 && (unsigned char)b[0] == 0xef && (unsigned char)b[1] == 0xbb && (unsigned char)b[2] == 0xbf) b += 3;
    int n = MultiByteToWideChar(CP_UTF8, 0, b, -1, NULL, 0);
    wchar_t *w = malloc(n * sizeof(wchar_t));
    if (w) MultiByteToWideChar(CP_UTF8, 0, b, -1, w, n);
    free(bytes);
    return w;
}

/* The text of the next <tag>...</tag> at or after *pos, entities decoded; NULL when there is none. */
static wchar_t *next_element(const wchar_t *text, const wchar_t **pos, const wchar_t *tag)
{
    wchar_t open[64], close[64];
    swprintf(open, 64, L"<%ls", tag); swprintf(close, 64, L"</%ls>", tag);
    size_t len = wcslen(open);
    for (const wchar_t *p = *pos ? *pos : text; (p = wcsstr(p, open)); p += len)
    {
        wchar_t after = p[len];
        if (after != L'>' && after != L' ' && after != L'\t' && after != L'\r' && after != L'\n') continue;
        const wchar_t *gt = wcschr(p, L'>');
        if (!gt) return NULL;
        if (gt[-1] == L'/') { *pos = gt + 1; wchar_t *e = malloc(sizeof(wchar_t)); *e = 0; return e; }
        const wchar_t *end = wcsstr(gt + 1, close);
        if (!end) return NULL;
        *pos = end + wcslen(close);
        size_t n = end - (gt + 1);
        wchar_t *out = malloc((n + 1) * sizeof(wchar_t)), *o = out;
        for (const wchar_t *s = gt + 1; s < end; )
        {
            static const struct { const wchar_t *name; wchar_t ch; } ents[] =
                { { L"&amp;", L'&' }, { L"&lt;", L'<' }, { L"&gt;", L'>' }, { L"&quot;", L'"' }, { L"&apos;", L'\'' } };
            int done = 0;
            if (*s == L'&')
                for (size_t i = 0; i < sizeof(ents) / sizeof(ents[0]); i++)
                    if (!wcsncmp(s, ents[i].name, wcslen(ents[i].name))) { *o++ = ents[i].ch; s += wcslen(ents[i].name); done = 1; break; }
            if (!done) *o++ = *s++;
        }
        *o = 0;
        /* trim */
        wchar_t *a = out; while (*a && iswspace(*a)) a++;
        wchar_t *z = a + wcslen(a); while (z > a && iswspace(z[-1])) *--z = 0;
        if (a != out) memmove(out, a, (wcslen(a) + 1) * sizeof(wchar_t));
        return out;
    }
    return NULL;
}

/* The value of attr="..." inside the start tag at p. */
static wchar_t *attribute(const wchar_t *p, const wchar_t *attr)
{
    const wchar_t *gt = wcschr(p, L'>');
    wchar_t key[64]; swprintf(key, 64, L"%ls=\"", attr);
    const wchar_t *a = wcsstr(p, key);
    if (!a || (gt && a > gt)) return NULL;
    a += wcslen(key);
    const wchar_t *e = wcschr(a, L'"');
    if (!e) return NULL;
    wchar_t *out = malloc((e - a + 1) * sizeof(wchar_t));
    memcpy(out, a, (e - a) * sizeof(wchar_t)); out[e - a] = 0;
    return out;
}

/* %BASE% is the XML's folder (WinSW's own variable); %NAME%s are environment variables. */
static wchar_t *expand(const wchar_t *s, const wchar_t *base)
{
    size_t cap = wcslen(s) + 1, n = 0;
    for (const wchar_t *p = s; (p = wcsstr(p, L"%BASE%")); p += 6) cap += wcslen(base);
    wchar_t *tmp = malloc(cap * sizeof(wchar_t));
    for (const wchar_t *p = s; *p; )
        if (!wcsncmp(p, L"%BASE%", 6)) { wcscpy(tmp + n, base); n += wcslen(base); p += 6; }
        else tmp[n++] = *p++;
    tmp[n] = 0;
    DWORD need = ExpandEnvironmentStringsW(tmp, NULL, 0);
    wchar_t *out = malloc((need + 1) * sizeof(wchar_t));
    ExpandEnvironmentStringsW(tmp, out, need + 1);
    free(tmp);
    return out;
}

/* One argument as CommandLineToArgvW reads it back. */
static void append_quoted(wchar_t **buf, size_t *len, size_t *cap, const wchar_t *arg)
{
    size_t need = *len + wcslen(arg) * 2 + 4;
    if (need > *cap) { *cap = need * 2; *buf = realloc(*buf, *cap * sizeof(wchar_t)); }
    wchar_t *o = *buf + *len;
    if (*len) *o++ = L' ';
    if (*arg && !wcspbrk(arg, L" \t\"")) { wcscpy(o, arg); o += wcslen(arg); }
    else
    {
        *o++ = L'"';
        for (const wchar_t *p = arg; ; p++)
        {
            size_t slashes = 0;
            while (*p == L'\\') { p++; slashes++; }
            if (!*p) { for (size_t i = 0; i < slashes * 2; i++) *o++ = L'\\'; break; }
            if (*p == L'"') { for (size_t i = 0; i < slashes * 2 + 1; i++) *o++ = L'\\'; }
            else for (size_t i = 0; i < slashes; i++) *o++ = L'\\';
            *o++ = *p;
        }
        *o++ = L'"';
    }
    *o = 0;
    *len = o - *buf;
}

static HANDLE open_log(const wchar_t *dir, const wchar_t *stem, const wchar_t *suffix)
{
    wchar_t path[MAX_PATH * 2];
    swprintf(path, MAX_PATH * 2, L"%ls\\%ls.%ls.log", dir, stem, suffix);
    SECURITY_ATTRIBUTES sa = { sizeof(sa), NULL, TRUE };
    HANDLE h = CreateFileW(path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, &sa,
                           OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    return h == INVALID_HANDLE_VALUE ? NULL : h;
}

/* Start the XML's program; returns its process handle, or NULL with the reason in *err. */
static HANDLE start_program(DWORD *err)
{
    wchar_t *text = read_utf8(xml_path);
    if (!text) { *err = GetLastError() ? GetLastError() : ERROR_FILE_NOT_FOUND; return NULL; }
    wchar_t base[MAX_PATH * 2], stem[MAX_PATH];
    wcscpy(base, xml_path);
    wchar_t *slash = wcsrchr(base, L'\\');
    if (slash) *slash = 0; else wcscpy(base, L".");
    const wchar_t *file = slash ? xml_path + (slash - base) + 1 : xml_path;
    wcsncpy(stem, file, MAX_PATH - 1); stem[MAX_PATH - 1] = 0;
    wchar_t *dot = wcsrchr(stem, L'.'); if (dot) *dot = 0;

    const wchar_t *pos = NULL;
    wchar_t *exe_raw = next_element(text, &pos, L"executable");
    if (!exe_raw || !*exe_raw) { *err = ERROR_BAD_CONFIGURATION; free(text); return NULL; }
    wchar_t *exe = expand(exe_raw, base);

    size_t len = 0, cap = 256;
    wchar_t *cmd = malloc(cap * sizeof(wchar_t)); cmd[0] = 0;
    append_quoted(&cmd, &len, &cap, exe);
    pos = NULL;
    for (wchar_t *a; (a = next_element(text, &pos, L"argument")); free(a))
    {
        wchar_t *x = expand(a, base);
        append_quoted(&cmd, &len, &cap, x);
        free(x);
    }
    pos = NULL;
    wchar_t *args = next_element(text, &pos, L"arguments");
    if (args && *args)
    {
        wchar_t *x = expand(args, base);
        size_t need = len + wcslen(x) + 2;
        if (need > cap) { cap = need; cmd = realloc(cmd, cap * sizeof(wchar_t)); }
        wcscat(cmd, L" "); wcscat(cmd, x); len = wcslen(cmd);
        free(x);
    }
    free(args);

    for (const wchar_t *p = text; (p = wcsstr(p, L"<env ")); p += 5)
    {
        wchar_t *name = attribute(p, L"name"), *value = attribute(p, L"value");
        if (name && value) { wchar_t *x = expand(value, base); SetEnvironmentVariableW(name, x); free(x); }
        free(name); free(value);
    }

    pos = NULL;
    wchar_t *wd_raw = next_element(text, &pos, L"workingdirectory");
    wchar_t *wd = wd_raw && *wd_raw ? expand(wd_raw, base) : _wcsdup(base);

    STARTUPINFOW si = { sizeof(si) };
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = NULL;
    si.hStdOutput = open_log(base, stem, L"out");
    si.hStdError = open_log(base, stem, L"err");
    PROCESS_INFORMATION pi;
    BOOL ok = CreateProcessW(NULL, cmd, NULL, NULL, TRUE, CREATE_NO_WINDOW | CREATE_SUSPENDED, NULL, wd, &si, &pi);
    *err = ok ? 0 : GetLastError();
    if (si.hStdOutput) CloseHandle(si.hStdOutput);
    if (si.hStdError) CloseHandle(si.hStdError);
    free(text); free(exe_raw); free(exe); free(cmd); free(wd_raw); free(wd);
    if (!ok) return NULL;
    AssignProcessToJobObject(job, pi.hProcess);     /* the program and what it starts end with the service */
    ResumeThread(pi.hThread);
    CloseHandle(pi.hThread);
    return pi.hProcess;
}

static DWORD run(void)
{
    job = CreateJobObjectW(NULL, NULL);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits = { 0 };
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits));
    DWORD err;
    HANDLE proc = start_program(&err);
    if (!proc) return err;
    set_state(SERVICE_RUNNING, NO_ERROR);
    HANDLE waits[2] = { stop_event, proc };
    DWORD which = WaitForMultipleObjects(2, waits, FALSE, INFINITE), code = 0;
    if (which == WAIT_OBJECT_0)
    {
        set_state(SERVICE_STOP_PENDING, NO_ERROR);
        TerminateJobObject(job, 0);
        WaitForSingleObject(proc, 10000);
    }
    else GetExitCodeProcess(proc, &code);
    CloseHandle(proc);
    CloseHandle(job);
    return which == WAIT_OBJECT_0 || code == 0 ? NO_ERROR : ERROR_PROCESS_ABORTED;
}

static DWORD WINAPI control(DWORD ctrl, DWORD type, void *data, void *ctx)
{
    if (ctrl == SERVICE_CONTROL_STOP || ctrl == SERVICE_CONTROL_SHUTDOWN)
    {
        set_state(SERVICE_STOP_PENDING, NO_ERROR);
        SetEvent(stop_event);
        return NO_ERROR;
    }
    if (ctrl == SERVICE_CONTROL_INTERROGATE) return NO_ERROR;
    return ERROR_CALL_NOT_IMPLEMENTED;
}

static void WINAPI service_main(DWORD argc, wchar_t **argv)
{
    status_handle = RegisterServiceCtrlHandlerExW(L"", control, NULL);
    set_state(SERVICE_START_PENDING, NO_ERROR);
    set_state(SERVICE_STOPPED, run());
}

int wmain(int argc, wchar_t **argv)
{
    if (argc < 2) { fwprintf(stderr, L"usage: winswhost <service.xml>\n"); return 2; }
    wchar_t *part;
    if (!GetFullPathNameW(argv[1], MAX_PATH * 2, xml_path, &part)) return 2;
    stop_event = CreateEventW(NULL, TRUE, FALSE, NULL);
    SERVICE_TABLE_ENTRYW table[] = { { (wchar_t *)L"", service_main }, { NULL, NULL } };
    if (StartServiceCtrlDispatcherW(table)) return 0;
    if (GetLastError() != ERROR_FAILED_SERVICE_CONTROLLER_CONNECT) return 1;
    return (int)run();    /* not started as a service: run the program in the foreground */
}
