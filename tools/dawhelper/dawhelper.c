/* vstenv-daw-helper: stands in for Wine inside a Flatpak DAW's sandbox.
 *
 * yabridge starts its plugin host from inside the DAW. In a Flatpak sandbox that cannot run
 * vstenv's Wine, so the host launcher (yabridge-host.exe, see vstenv/yabridge.py) runs this
 * instead. It asks vstenv's service (vstenv/dawbridge.py) to start the plugin host, then lives
 * exactly as long as that host: it exits with the host's status, and when it is killed or the DAW
 * goes away, the connection drops and the service ends the host.
 *
 * Statically linked: it runs in whatever runtime the DAW uses.
 * Request:  uint32 length, then NUL-terminated strings: launcher name, WINEPREFIX, FLATPAK_ID,
 *           and yabridge's own arguments.
 * Answer:   'K' (started) then int32 exit status; or 'R' and a line saying why not. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

static const char *activate =
    "gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus "
    "--method org.freedesktop.DBus.StartServiceByName io.github.dguedry.vstenv.Bridge 0 >/dev/null 2>&1 || "
    "dbus-send --session --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus "
    "org.freedesktop.DBus.StartServiceByName string:io.github.dguedry.vstenv.Bridge uint32:0 >/dev/null 2>&1";

static int dial(const char *path) {
    struct sockaddr_un a = {.sun_family = AF_UNIX};
    int s = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (s < 0) return -1;
    strncpy(a.sun_path, path, sizeof a.sun_path - 1);
    if (connect(s, (struct sockaddr *)&a, sizeof a) == 0) return s;
    close(s);
    return -1;
}

static int send_all(int s, const char *p, size_t n) {
    while (n) {
        ssize_t w = send(s, p, n, MSG_NOSIGNAL);
        if (w <= 0) return -1;
        p += w; n -= (size_t)w;
    }
    return 0;
}

int main(int argc, char **argv) {
    static char buf[4 + 16384];
    char path[108], why[256];
    const char *run = getenv("XDG_RUNTIME_DIR"), *prefix = getenv("WINEPREFIX"), *id = getenv("FLATPAK_ID");
    uint32_t n = 0;
    if (argc < 2 || !run || snprintf(path, sizeof path, "%s/vstenv/bridge.sock", run) >= (int)sizeof path) return 2;
    for (int i = -1; i < argc; i++) {
        /* order: argv[1] (launcher), prefix, id, then argv[2..] */
        const char *s = i == -1 ? argv[1] : i == 0 ? (prefix ? prefix : "") : i == 1 ? (id ? id : "") : argv[i];
        size_t l = strlen(s) + 1;
        if (n + l > sizeof buf - 4) { fprintf(stderr, "vstenv: request too long\n"); return 2; }
        memcpy(buf + 4 + n, s, l); n += (uint32_t)l;
    }
    memcpy(buf, &n, 4);

    for (int attempt = 0; attempt < 5; attempt++) {
        int s = dial(path);
        if (s < 0) {
            if (system(activate)) { usleep(200000); }
            for (int i = 0; i < 60 && (s = dial(path)) < 0; i++) usleep(50000);
            if (s < 0) continue;
        }
        char k = 0;
        /* a service that was just closing accepts the connection but never answers: try again */
        if (send_all(s, buf, 4 + n) || recv(s, &k, 1, MSG_WAITALL) != 1) { close(s); usleep(100000); continue; }
        if (k != 'K') {
            ssize_t r = recv(s, why, sizeof why - 1, MSG_WAITALL);
            why[r > 0 ? r : 0] = 0;
            fprintf(stderr, "vstenv did not start this plugin: %s\n", why);
            return 126;
        }
        int32_t status;
        return recv(s, &status, 4, MSG_WAITALL) == 4 ? status & 255 : 126;
    }
    fprintf(stderr, "vstenv: its service did not start. Open VST Environment, then Health, and allow this program again.\n");
    return 127;
}
