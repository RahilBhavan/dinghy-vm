/*
 * Process 1 in Dinghy's guest. It takes one-line requests from the host over vsock, one at a time.
 *
 * With your own program at /app (`serve --app`), it starts that once and hands it every request: one line on its
 * standard input, one line back on its standard output. If /app ends, the guest stops, because its state is gone.
 *
 * Without one, it answers these itself, which is what the tests and the report use:
 *   count      the counter, which goes up 10 times a second     touch N   write to N MiB, one byte per page
 *   free       give that memory back to the guest kernel        mem       MemFree as the guest sees it, in KiB
 *   random     "<kernel random> <program random>" in hex        time      the guest's clock, in milliseconds
 *   slow MS    wait that long using no CPU, then "ok"           add N     add N to a tally, answer the new total
 * The program random number comes from a generator seeded once at boot, as many real programs do.
 * Port 52 takes requests. Port 53 only says that the guest is up, even while a request is running.
 */
#define _GNU_SOURCE
#include <fcntl.h>
#include <linux/vm_sockets.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/random.h>
#include <sys/reboot.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static volatile unsigned long counter;
static char *area;
static size_t area_bytes;
static uint64_t state;
static long tally;

static void *count_up(void *unused) {
    for (;;) { usleep(100000); counter++; }
    return unused;
}

static uint64_t program_random(void) { /* xorshift64: fine for a demo, never for secrets */
    state ^= state << 13; state ^= state >> 7; state ^= state << 17;
    return state;
}

static long mem_free_kib(void) {
    char line[128];
    long kib = -1;
    FILE *f = fopen("/proc/meminfo", "r");
    while (f && fgets(line, sizeof line, f)) if (sscanf(line, "MemFree: %ld", &kib) == 1) break;
    if (f) fclose(f);
    return kib;
}

static int listen_on(unsigned port) {
    struct sockaddr_vm here = {.svm_family = AF_VSOCK, .svm_port = port, .svm_cid = VMADDR_CID_ANY};
    int s = socket(AF_VSOCK, SOCK_STREAM | SOCK_CLOEXEC, 0);
    return s < 0 || bind(s, (struct sockaddr *)&here, sizeof here) || listen(s, 16) ? -1 : s;
}

static void *say_up(void *port) {
    for (;;) {
        int c = accept4(*(int *)port, NULL, NULL, SOCK_CLOEXEC);
        if (c >= 0) { dprintf(c, "up\n"); close(c); }
    }
    return NULL;
}

static int to_app = -1, from_app = -1;

static void start_app(void) {
    int in[2], out[2];
    if (pipe2(in, O_CLOEXEC) || pipe2(out, O_CLOEXEC)) _exit(1);
    if (!fork()) {
        dup2(in[0], 0);
        dup2(out[1], 1); /* standard error stays on the console, which the host keeps in console.log */
        signal(SIGPIPE, SIG_DFL);
        char *args[] = {"/app", NULL}, *env[] = {"PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "HOME=/", NULL};
        execve("/app", args, env);
        perror("dinghy: cannot run /app");
        _exit(127);
    }
    close(in[0]);
    close(out[1]);
    to_app = in[1];
    from_app = out[0];
}

__attribute__((noreturn)) static void app_ended(void) {
    int status = 0;
    wait(&status);
    fprintf(stderr, "dinghy: /app ended (exit status %d, signal %d), so the guest stops\n",
            WIFEXITED(status) ? WEXITSTATUS(status) : -1, WIFSIGNALED(status) ? WTERMSIG(status) : 0);
    reboot(RB_AUTOBOOT);
    _exit(1);
}

static void relay(int c, const char *line, size_t length) {
    static char answer[65536];
    /* An app that printed more than one line would answer the next request with it. Throw such lines away. */
    struct pollfd extra = {.fd = from_app, .events = POLLIN};
    while (poll(&extra, 1, 0) > 0) if (read(from_app, answer, sizeof answer) <= 0) app_ended();
    for (size_t sent = 0; sent < length;) {
        ssize_t n = write(to_app, line + sent, length - sent);
        if (n <= 0) app_ended();
        sent += n;
    }
    /* Read the whole answer even if the host has hung up, so that the next request gets its own. */
    for (int ended = 0; !ended;) {
        ssize_t n = read(from_app, answer, sizeof answer);
        if (n <= 0) app_ended();
        char *newline = memchr(answer, '\n', n);
        if (newline) { n = newline - answer + 1; ended = 1; }
        for (ssize_t sent = 0, w; sent < n && (w = write(c, answer + sent, n - sent)) > 0;) sent += w;
    }
}

int main(void) {
    mkdir("/proc", 0755); mkdir("/sys", 0755); mkdir("/dev", 0755); mkdir("/tmp", 01777);
    mount("proc", "/proc", "proc", 0, NULL);
    mount("sysfs", "/sys", "sysfs", 0, NULL);
    mount("devtmpfs", "/dev", "devtmpfs", 0, NULL);
    signal(SIGPIPE, SIG_IGN); /* the host may hang up before the answer is written */
    if (getrandom(&state, sizeof state, 0) != sizeof state) return 1;
    pthread_t thread;
    pthread_create(&thread, NULL, count_up, NULL);
    int own = !access("/app", F_OK);
    if (own) start_app();
    int server = listen_on(52);
    static int up;
    up = listen_on(53);
    if (server < 0 || up < 0) return 1;
    pthread_create(&thread, NULL, say_up, &up);
    for (;;) {
        int c = accept4(server, NULL, NULL, SOCK_CLOEXEC);
        if (c < 0) continue;
        static char line[4097]; /* LINE_LIMIT in vm.py, a newline and a zero */
        size_t n = 0;
        ssize_t got;
        while (n < sizeof line - 1 && (got = read(c, line + n, sizeof line - 1 - n)) > 0)
            if (line[(n += got) - 1] == '\n') break;
        if (!n || line[n - 1] != '\n') { close(c); continue; } /* never act on half a request: "add 10" is not "add 1" */
        line[n] = 0;
        if (own) relay(c, line, n);
        else if (!strncmp(line, "count", 5)) dprintf(c, "%lu\n", counter);
        else if (!strncmp(line, "touch ", 6)) {
            if (area) munmap(area, area_bytes);
            area_bytes = strtoul(line + 6, NULL, 10) << 20;
            area = mmap(NULL, area_bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
            if (area == MAP_FAILED) { area = NULL; dprintf(c, "failed\n"); }
            else { for (size_t i = 0; i < area_bytes; i += 4096) area[i] = 1; dprintf(c, "ok\n"); }
        } else if (!strncmp(line, "free", 4)) {
            if (area) munmap(area, area_bytes);
            area = NULL;
            dprintf(c, "ok\n");
        } else if (!strncmp(line, "mem", 3)) dprintf(c, "%ld\n", mem_free_kib());
        else if (!strncmp(line, "random", 6)) {
            uint64_t kernel = 0;
            (void)!getrandom(&kernel, sizeof kernel, 0);
            dprintf(c, "%016lx %016lx\n", kernel, program_random());
        } else if (!strncmp(line, "time", 4)) {
            struct timespec t;
            clock_gettime(CLOCK_REALTIME, &t);
            dprintf(c, "%ld\n", t.tv_sec * 1000 + t.tv_nsec / 1000000);
        } else if (!strncmp(line, "slow ", 5)) {
            unsigned long ms = strtoul(line + 5, NULL, 10);
            struct timespec t = {.tv_sec = ms / 1000, .tv_nsec = ms % 1000 * 1000000};
            nanosleep(&t, NULL);
            dprintf(c, "ok\n");
        } else if (!strncmp(line, "add ", 4)) {
            tally += strtol(line + 4, NULL, 10);
            dprintf(c, "%ld\n", tally);
        } else dprintf(c, "unknown\n");
        close(c);
    }
}
