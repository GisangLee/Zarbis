// JARVIS.app 실행기: macOS 권한(문서 폴더·마이크·로컬 네트워크)을 "JARVIS" 앱 이름으로 받기 위한 껍데기.
// launchd가 이 프로그램을 실행하면, 자식으로 service.sh를 띄우고 끝날 때까지 기다린다.
// 자식 프로세스(파이썬·bun·tcpdump 등)의 권한 요청은 모두 이 앱의 것으로 처리된다.
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
#include <mach-o/dyld.h>
#include <limits.h>

extern char **environ;
static pid_t child = 0;

static void forward(int sig) {
    if (child > 0) kill(child, sig);
}

int main(void) {
    // 프로젝트 경로는 앱 안의 Contents/Resources/root 파일에 적혀 있다
    char exe[PATH_MAX]; uint32_t n = sizeof exe;
    if (_NSGetExecutablePath(exe, &n) != 0) return 2;
    char *slash = strrchr(exe, '/'); if (!slash) return 2; *slash = 0;      // .../Contents/MacOS
    char rootfile[PATH_MAX];
    snprintf(rootfile, sizeof rootfile, "%s/../Resources/root", exe);
    FILE *f = fopen(rootfile, "r"); if (!f) { perror("root"); return 2; }
    char root[PATH_MAX] = {0};
    if (!fgets(root, sizeof root, f)) { fclose(f); return 2; }
    fclose(f);
    root[strcspn(root, "\r\n")] = 0;

    char script[PATH_MAX];
    snprintf(script, sizeof script, "%s/backend/service.sh", root);
    if (chdir(root) != 0) { perror("chdir"); sleep(5); return 1; }

    signal(SIGTERM, forward); signal(SIGINT, forward); signal(SIGHUP, forward);
    char *argv[] = {"/bin/bash", script, NULL};
    if (posix_spawn(&child, "/bin/bash", NULL, NULL, argv, environ) != 0) { perror("spawn"); return 1; }
    int status = 0;
    while (waitpid(child, &status, 0) < 0) { /* 시그널로 끊기면 다시 기다림 */ }
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
