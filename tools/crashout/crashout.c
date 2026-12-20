/* vstenv-crashout.exe: Wine's crash report for windowed programs and helper processes too.
 *
 * Wine starts "winedbg --auto <pid> <event>" when a program crashes. winedbg is a console
 * program: started by a windowed one it gets a console of its own, and its report goes there
 * instead of the crashed program's output, where vstenv reads it. This stands between the
 * two. It runs winedbg with its output into a pipe and passes every line on to the output it
 * inherited from the crashed program, as before.
 *
 * A helper process that a program starts (Gig Performer's plugin scanner) usually has its
 * output going to its parent or nowhere, so that copy reached no log: a crash there left only
 * "starting debugger..." (found 2026-12-19). So the report is also kept as a file:
 * C:\windows\vstenv-crashes\<time>-<exe>-<pid>.txt, headed by which program crashed and which
 * programs started it, so vstenv can tell whose run it belongs to (compat.crash_log).
 * It stays until winedbg is done: the crashed program waits for one of them.
 */
#include <windows.h>
#include <tlhelp32.h>
#include <stdio.h>

#define MAX_FILE (1024 * 1024)      /* a report with thousands of frames must not fill the disk */
#define MAX_FILES 200               /* vstenv prunes the folder; this is the guard if it never runs */

static const WCHAR *base_name( const WCHAR *path )
{
    const WCHAR *p = wcsrchr( path, '\\' );
    return p ? p + 1 : path;
}

/* "<exe> pid <n>" for pid and its parents, from a process snapshot */
static void chain( DWORD pid, char *out, size_t size )
{
    PROCESSENTRY32W pe = { sizeof(pe) };
    DWORD want = pid;
    int level = 0, found;
    HANDLE snap = CreateToolhelp32Snapshot( TH32CS_SNAPPROCESS, 0 );
    size_t len = 0;

    out[0] = 0;
    if (snap == INVALID_HANDLE_VALUE) return;
    while (want && level < 6)
    {
        found = 0;
        if (Process32FirstW( snap, &pe ))
        {
            do
            {
                if (pe.th32ProcessID != want) continue;
                len += snprintf( out + len, size - len, "%s%ls pid %lu", level ? " < " : "", pe.szExeFile, (unsigned long)want );
                if (len >= size) { out[size - 1] = 0; CloseHandle( snap ); return; }
                want = pe.th32ParentProcessID; found = 1;
                break;
            } while (Process32NextW( snap, &pe ));
        }
        if (!found) break;
        level++;
    }
    CloseHandle( snap );
}

static int count_files( const WCHAR *dir )
{
    WCHAR pat[MAX_PATH + 8];
    WIN32_FIND_DATAW fd;
    HANDLE h;
    int n = 0;

    swprintf( pat, MAX_PATH + 8, L"%ls\\*.txt", dir );
    if ((h = FindFirstFileW( pat, &fd )) == INVALID_HANDLE_VALUE) return 0;
    do n++; while (FindNextFileW( h, &fd ));
    FindClose( h );
    return n;
}

/* the file the report is kept in, or INVALID_HANDLE_VALUE */
static HANDLE open_keep_file( DWORD pid )
{
    WCHAR dir[MAX_PATH], exe[MAX_PATH] = L"unknown", path[MAX_PATH * 2], *p;
    char head[1024], who[768];
    SYSTEMTIME t;
    DWORD n = MAX_PATH, written;
    HANDLE proc, file;

    if (!GetModuleFileNameW( NULL, dir, MAX_PATH ) || !(p = wcsrchr( dir, '\\' ))) return INVALID_HANDLE_VALUE;
    lstrcpyW( p, L"\\vstenv-crashes" );
    CreateDirectoryW( dir, NULL );
    if (count_files( dir ) >= MAX_FILES) return INVALID_HANDLE_VALUE;

    if ((proc = OpenProcess( PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid )))
    {
        WCHAR full[MAX_PATH];
        if (QueryFullProcessImageNameW( proc, 0, full, &n )) lstrcpynW( exe, base_name( full ), MAX_PATH );
        CloseHandle( proc );
    }
    for (p = exe; *p; p++) if (wcschr( L"<>:\"/\\|?* ", *p )) *p = '_';
    GetLocalTime( &t );
    swprintf( path, MAX_PATH * 2, L"%ls\\%04u%02u%02u-%02u%02u%02u-%ls-%lu.txt", dir, t.wYear, t.wMonth, t.wDay,
              t.wHour, t.wMinute, t.wSecond, exe, (unsigned long)pid );
    file = CreateFileW( path, GENERIC_WRITE, FILE_SHARE_READ, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL );
    if (file == INVALID_HANDLE_VALUE) return file;
    chain( pid, who, sizeof(who) );
    n = snprintf( head, sizeof(head), "crashed: %s\n", who[0] ? who : "(process gone)" );
    if (n >= sizeof(head)) n = sizeof(head) - 1;
    WriteFile( file, head, n, &written, NULL );
    return file;
}

int WINAPI wWinMain( HINSTANCE inst, HINSTANCE prev, WCHAR *args, int show )
{
    SECURITY_ATTRIBUTES sa = { sizeof(sa), NULL, TRUE };
    STARTUPINFOW si = { sizeof(si) };
    PROCESS_INFORMATION pi;
    WCHAR exe[MAX_PATH], cmd[MAX_PATH + 128];
    HANDLE rd = NULL, wr = NULL, out = GetStdHandle( STD_OUTPUT_HANDLE ), keep;
    unsigned long pid, event;
    char buf[4096];
    DWORD got, done, kept = 0;
    UINT n;

    if (swscanf( args, L"%lu %lu", &pid, &event ) != 2) return 1;
    n = GetSystemDirectoryW( exe, MAX_PATH - 16 );
    if (!n || n >= MAX_PATH - 16) return 1;
    lstrcatW( exe, L"\\winedbg.exe" );
    swprintf( cmd, sizeof(cmd) / sizeof(*cmd), L"\"%ls\" --auto %lu %lu", exe, pid, event );

    keep = open_keep_file( pid );
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = GetStdHandle( STD_INPUT_HANDLE );
    if (CreatePipe( &rd, &wr, &sa, 0 ))
    {
        SetHandleInformation( rd, HANDLE_FLAG_INHERIT, 0 );
        si.hStdOutput = si.hStdError = wr;
    }
    else    /* no pipe: winedbg writes to the inherited output directly, as before */
    {
        rd = wr = NULL;
        si.hStdOutput = out;
        si.hStdError = GetStdHandle( STD_ERROR_HANDLE );
    }
    /* the event is named by its handle number, which winedbg inherits from here in turn */
    if (!CreateProcessW( exe, cmd, NULL, NULL, TRUE, CREATE_NO_WINDOW, NULL, NULL, &si, &pi ))
    {
        if (keep != INVALID_HANDLE_VALUE) CloseHandle( keep );
        return 1;
    }
    CloseHandle( pi.hThread );
    if (wr)
    {
        CloseHandle( wr );          /* so the read below ends when winedbg does */
        while (ReadFile( rd, buf, sizeof(buf), &got, NULL ) && got)
        {
            if (out && out != INVALID_HANDLE_VALUE) WriteFile( out, buf, got, &done, NULL );
            if (keep != INVALID_HANDLE_VALUE && kept < MAX_FILE)
            {
                WriteFile( keep, buf, got, &done, NULL );
                kept += got;
            }
        }
        CloseHandle( rd );
    }
    WaitForSingleObject( pi.hProcess, INFINITE );
    if (keep != INVALID_HANDLE_VALUE) CloseHandle( keep );
    return 0;
}
