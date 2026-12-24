/* The smallest useful Dinghy app: read a line, answer with a line, and keep something in memory between them. */
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    char line[4097];
    long total = 0;
    while (fgets(line, sizeof line, stdin)) {
        total += strtol(line, NULL, 10);
        printf("%ld\n", total);
        fflush(stdout); /* or the answer waits in a buffer, and so does the caller */
    }
}
