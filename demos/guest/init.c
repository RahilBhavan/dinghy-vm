/*
 * The only program in the lesson VM. It is process 1, and answers one-line requests from the host over vsock:
 *   count      the counter, which goes up 10 times a second     touch N   write to N MiB, one byte per page
 *   free       give that memory back to the guest kernel        mem       MemFree as the guest sees it, in KiB
 *   random     "<kernel random> <program random>" in hex        time      the guest's clock, in milliseconds
 * The program random number comes from a generator seeded once at boot, as many real programs do.
 */
#define _GNU_SOURCE
#include <linux/vm_sockets.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static volatile unsigned long counter;
static char *area;
static size_t area_bytes;
static uint64_t state;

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

int main(void) {
    mkdir("/proc", 0755);
    mount("proc", "/proc", "proc", 0, NULL);
    if (getrandom(&state, sizeof state, 0) != sizeof state) return 1;
    pthread_t thread;
    pthread_create(&thread, NULL, count_up, NULL);
    struct sockaddr_vm here = {.svm_family = AF_VSOCK, .svm_port = 52, .svm_cid = VMADDR_CID_ANY};
    int server = socket(AF_VSOCK, SOCK_STREAM, 0);
    if (server < 0 || bind(server, (struct sockaddr *)&here, sizeof here) || listen(server, 16)) return 1;
    for (;;) {
        int c = accept(server, NULL, NULL);
        if (c < 0) continue;
        char line[64] = {0};
        for (size_t n = 0; n < sizeof line - 1 && read(c, line + n, 1) == 1 && line[n] != '\n'; n++) {}
        if (!strncmp(line, "count", 5)) dprintf(c, "%lu\n", counter);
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
        } else dprintf(c, "unknown\n");
        close(c);
    }
}
