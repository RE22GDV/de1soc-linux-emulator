/*
 * Самостійна робота, завдання 1: «біжучий вогник» на червоних світлодіодах.
 *
 * Програма користувача (userspace). Світиться рівно один світлодіод: спершу
 * крайній правий LEDR0, далі LEDR1, LEDR2 ... LEDR9; біля LEDR9 напрямок
 * змінюється, вогник іде назад до LEDR0, і так по колу. Крайні світлодіоди
 * не повторюються: 0 1 ... 8 9 8 ... 1 0 1 ...
 *
 * Доступ до LEDR — як у increment_leds.c: /dev/mem і mmap мосту Lightweight
 * HPS-to-FPGA, потрібен root.
 *
 * Затримка — clock_nanosleep (родина nanosleep) до абсолютного моменту часу:
 * кожен наступний крок призначено рівно на delay пізніше за попередній за
 * годинником CLOCK_MONOTONIC. З відносним nanosleep(delay) до кожного кроку
 * додавався б ще й час самого циклу, і вогник поступово відставав би.
 *
 * Запуск:  ./running_leds [затримка_мс]     за замовчуванням 200 мс, від 10 до 5000
 * Ctrl+C:  зупинка — світлодіоди гаснуть, відображення пам'яті звільняється.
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

#define LEDR_COUNT        10
#define DELAY_MS_DEFAULT  200
#define DELAY_MS_MIN      10
#define DELAY_MS_MAX      5000

static volatile sig_atomic_t stop_requested;

static void on_signal(int sig)
{
    (void)sig;
    stop_requested = 1;
}

/* Затримка з аргументу командного рядка; 0 — успіх, -1 — помилка */
static int parse_delay(int argc, char *argv[], long *delay_ms)
{
    char *end;

    *delay_ms = DELAY_MS_DEFAULT;
    if (argc < 2)
        return 0;
    errno = 0;
    *delay_ms = strtol(argv[1], &end, 10);
    if (errno || *end != '\0' || *delay_ms < DELAY_MS_MIN || *delay_ms > DELAY_MS_MAX) {
        fprintf(stderr, "Затримка має бути цілим числом мілісекунд від %d до %d\n",
                DELAY_MS_MIN, DELAY_MS_MAX);
        return -1;
    }
    return 0;
}

/* Зсуває момент часу t на ms мілісекунд уперед */
static void advance_ms(struct timespec *t, long ms)
{
    t->tv_sec += ms / 1000;
    t->tv_nsec += (ms % 1000) * 1000000L;
    if (t->tv_nsec >= 1000000000L) {
        t->tv_sec++;
        t->tv_nsec -= 1000000000L;
    }
}

/* Чекає до моменту deadline; якщо сигнал перервав очікування без запиту на зупинку — чекає далі */
static void sleep_until(const struct timespec *deadline)
{
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, deadline, NULL) == EINTR && !stop_requested)
        ;
}

/* Наступна позиція вогника: біля краю напрямок змінюється */
static int next_position(int pos, int *dir)
{
    if (pos == LEDR_COUNT - 1)
        *dir = -1;
    else if (pos == 0)
        *dir = 1;
    return pos + *dir;
}

int main(int argc, char *argv[])
{
    struct sigaction sa = { 0 };
    struct timespec next;
    volatile unsigned int *ledr;
    unsigned long steps = 0;
    long delay_ms;
    void *lw_virtual;
    int fd, pos = 0, dir = 1;

    if (parse_delay(argc, argv, &delay_ms))
        return 1;

    fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (fd == -1) {
        perror("Не вдалося відкрити /dev/mem (потрібні права root)");
        return 1;
    }
    lw_virtual = mmap(NULL, LW_BRIDGE_SPAN, PROT_READ | PROT_WRITE, MAP_SHARED, fd, LW_BRIDGE_BASE);
    if (lw_virtual == MAP_FAILED) {
        perror("mmap мосту Lightweight HPS-to-FPGA");
        close(fd);
        return 1;
    }
    ledr = (volatile unsigned int *)((char *)lw_virtual + LEDR_BASE);

    /* без SA_RESTART: Ctrl+C перериває nanosleep, і цикл завершується одразу */
    sa.sa_handler = on_signal;
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);

    printf("Біжучий вогник LEDR0 -> LEDR9 -> LEDR0, крок %ld мс. Ctrl+C — зупинка\n", delay_ms);
    clock_gettime(CLOCK_MONOTONIC, &next);
    while (!stop_requested) {
        *ledr = 1u << pos;
        advance_ms(&next, delay_ms);
        sleep_until(&next);
        pos = next_position(pos, &dir);
        steps++;
    }

    *ledr = 0;
    printf("\nЗупинено після %lu кроків, світлодіоди вимкнено\n", steps);
    munmap(lw_virtual, LW_BRIDGE_SPAN);
    close(fd);
    return 0;
}
