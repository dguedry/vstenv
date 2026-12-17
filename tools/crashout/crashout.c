/* vstenv-crashout.exe: Wine's crash report for windowed programs too.
 *
 * Wine starts "winedbg --auto <pid> <event>" when a program crashes. winedbg is a console
 * program: started by a windowed one it gets a console of its own, and its report goes there
 * instead of the crashed program's output, where vstenv reads it. This stands between the
 * two. Being a windowed program it keeps the output it inherits, and starts winedbg with
 * exactly that. It stays until winedbg is done: the crashed program waits for one of them.
 */
#include <windows.h>
#include <stdio.h>

int WINAPI wWinMain( HINSTANCE inst, HINSTANCE prev, WCHAR *args, int show )
{
    STARTUPINFOW si = { sizeof(si) };
    PROCESS_INFORMATION pi;
    WCHAR exe[MAX_PATH], cmd[MAX_PATH + 128];
    unsigned long pid, event;
    UINT n;

    if (swscanf( args, L"%lu %lu", &pid, &event ) != 2) return 1;
    n = GetSystemDirectoryW( exe, MAX_PATH - 16 );
    if (!n || n >= MAX_PATH - 16) return 1;
    lstrcatW( exe, L"\\winedbg.exe" );
    swprintf( cmd, sizeof(cmd) / sizeof(*cmd), L"\"%ls\" --auto %lu %lu", exe, pid, event );
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = GetStdHandle( STD_INPUT_HANDLE );
    si.hStdOutput = GetStdHandle( STD_OUTPUT_HANDLE );
    si.hStdError = GetStdHandle( STD_ERROR_HANDLE );
    /* the event is named by its handle number, which winedbg inherits from here in turn */
    if (!CreateProcessW( exe, cmd, NULL, NULL, TRUE, CREATE_NO_WINDOW, NULL, NULL, &si, &pi )) return 1;
    CloseHandle( pi.hThread );
    WaitForSingleObject( pi.hProcess, INFINITE );
    return 0;
}
