/* The Mac app's own program (Lago Agents.app/Contents/MacOS/lago-agents), built by install.sh.
 *
 * It runs Contents/Resources/launch (which starts Python) as a child and waits for it, rather
 * than being a script that becomes Python. macOS counts a child's file, folder and microphone
 * use as its parent app's, so the Privacy settings, the permission prompts and Activity Monitor
 * say "Lago Agents" instead of "python3.15". Signals it gets are passed on, and it exits as
 * the child did. */
#include <errno.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>

extern char **environ;
static volatile pid_t child = 0;

static void pass_on(int sig) {
    if (child > 0) kill(child, sig);
}

int main(int argc, char **argv) {
    char exe[PATH_MAX], real[PATH_MAX], script[PATH_MAX];
    uint32_t size = sizeof exe;
    if (_NSGetExecutablePath(exe, &size) != 0 || !realpath(exe, real)) {
        fprintf(stderr, "lago-agents: can't find where this app is\n");
        return 1;
    }
    char *slash = strrchr(real, '/');  /* .../Contents/MacOS/lago-agents -> .../Contents */
    if (slash) *slash = '\0';
    slash = strrchr(real, '/');
    if (slash) *slash = '\0';
    if (snprintf(script, sizeof script, "%s/Resources/launch", real) >= (int)sizeof script) {
        fprintf(stderr, "lago-agents: this app's path is too long\n");
        return 1;
    }

    char **args = calloc((size_t)argc + 2, sizeof *args);
    if (!args) return 1;
    args[0] = "/bin/sh";
    args[1] = script;
    for (int i = 1; i < argc; i++) args[i + 1] = argv[i];

    struct sigaction action = {0};
    action.sa_handler = pass_on;
    sigemptyset(&action.sa_mask);
    int signals[] = {SIGTERM, SIGINT, SIGHUP, SIGQUIT, SIGUSR1, SIGUSR2};
    for (size_t i = 0; i < sizeof signals / sizeof *signals; i++) sigaction(signals[i], &action, NULL);

    pid_t pid;
    int error = posix_spawn(&pid, "/bin/sh", NULL, NULL, args, environ);
    if (error) {
        fprintf(stderr, "lago-agents: can't start %s: %s\n", script, strerror(error));
        return 1;
    }
    child = pid;
    int status;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) return 1;  /* else a signal we passed on: keep waiting */
    }
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    return 128 + WTERMSIG(status);
}
