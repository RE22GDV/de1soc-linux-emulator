/*
 * Перший варіант running_leds.c — для порівняння в tests/measure_clock.py.
 * Відрізняється лише затримкою: після кожного запису в LEDR програма засинає
 * функцією nanosleep на відносний час, тож до кожного кроку додається ще й час
 * виконання циклу й запізнення пробудження.
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include "../address_map_arm.h"

#define LEDR_COUNT 10

static volatile sig_atomic_t stop_requested;

static void on_signal(int sig)
{
    (void)sig;
    stop_requested = 1;
}

static void sleep_ms(long ms)
{
    struct timespec left = { ms / 1000, (ms % 1000) * 1000000L };

    while (nanosleep(&left, &left) == -1 && errno == EINTR && !stop_requested)
        ;
}

int main(int argc, char *argv[])
{
    struct sigaction sa = { 0 };
    long delay_ms = argc > 1 ? strtol(argv[1], NULL, 10) : 200;
    volatile unsigned int *ledr;
    void *lw;
    int fd, pos = 0, dir = 1;

    fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (fd == -1)
        return 1;
    lw = mmap(NULL, LW_BRIDGE_SPAN, PROT_READ | PROT_WRITE, MAP_SHARED, fd, LW_BRIDGE_BASE);
    if (lw == MAP_FAILED)
        return 1;
    ledr = (volatile unsigned int *)((char *)lw + LEDR_BASE);
    sa.sa_handler = on_signal;
    sigaction(SIGINT, &sa, NULL);
    while (!stop_requested) {
        *ledr = 1u << pos;
        sleep_ms(delay_ms);
        if (pos == LEDR_COUNT - 1)
            dir = -1;
        else if (pos == 0)
            dir = 1;
        pos += dir;
    }
    *ledr = 0;
    munmap(lw, LW_BRIDGE_SPAN);
    close(fd);
    return 0;
}
