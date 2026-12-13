/*
 * Самостійна робота ЛР8, завдання 1: рухомий напис «intEL SoC FPGA» на
 * семисегментних індикаторах HEX5..HEX0, як у рекламній стрічці.
 *
 * Напис входить на індикатори справа й за кожен крок зсувається на одну
 * позицію ліворуч. Після останньої літери йдуть шість пробілів, тож напис
 * повністю виходить з індикаторів, і далі все повторюється: один оберт —
 * 14 символів напису + 6 пробілів = 20 кроків.
 *
 * Доступ до портів — як у increment_leds з ЛР7: /dev/mem і mmap мосту
 * Lightweight HPS-to-FPGA. Затримку відміряє clock_nanosleep до абсолютного
 * моменту часу (як у running_leds з ЛР7), тож час на запис у порти не
 * подовжує крок.
 *
 *   gcc -Wall scroll_message.c -o scroll_message
 *   ./scroll_message [крок_мс]      типово 300 мс; Ctrl+C — стоп, індикатори гаснуть
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include "../address_map_arm.h"

#define DIGITS        6
#define DEFAULT_MS    300
#define MIN_MS        50
#define MAX_MS        5000
#define NSEC_PER_SEC  1000000000L

/* Сегменти g..a (біт 0 — a, біт 6 — g), як на рисунку методички:
 * «i» — лише сегмент c, «G» — як цифра 6 */
#define SEG_BLANK 0x00
#define SEG_i     0x04
#define SEG_n     0x54
#define SEG_t     0x78
#define SEG_E     0x79
#define SEG_L     0x38
#define SEG_S     0x6D
#define SEG_o     0x5C
#define SEG_C     0x39
#define SEG_F     0x71
#define SEG_P     0x73
#define SEG_G     0x7D
#define SEG_A     0x77

/* Стрічка: напис і шість пробілів, після яких напис повністю зник */
static const uint8_t tape[] = {
    SEG_i, SEG_n, SEG_t, SEG_E, SEG_L, SEG_BLANK,
    SEG_S, SEG_o, SEG_C, SEG_BLANK,
    SEG_F, SEG_P, SEG_G, SEG_A,
    SEG_BLANK, SEG_BLANK, SEG_BLANK, SEG_BLANK, SEG_BLANK, SEG_BLANK
};
#define TAPE_LEN ((int)(sizeof(tape) / sizeof(tape[0])))

static volatile sig_atomic_t stop_requested;

static void on_sigint(int sig)
{
    (void)sig;
    stop_requested = 1;
}

/*
 * Кадр step: на HEX5 (лівий індикатор) — символ tape[step - 5], на HEX0 —
 * tape[step]; індекси до початку стрічки дають пробіл. Так на кроці 0 справа
 * з'являється «i», а напис рухається ліворуч.
 */
static uint8_t frame_char(int step, int digit)
{
    int i = (step - digit) % TAPE_LEN;      /* digit 0 — HEX0, правий */

    if (i < 0)
        i += TAPE_LEN;
    return tape[i];
}

static void show_frame(volatile uint32_t *hex3_0, volatile uint32_t *hex5_4, int step)
{
    uint32_t low = 0, high = 0;
    int d;

    for (d = 0; d < 4; d++)
        low |= (uint32_t)frame_char(step, d) << (8 * d);
    for (d = 4; d < DIGITS; d++)
        high |= (uint32_t)frame_char(step, d) << (8 * (d - 4));
    *hex3_0 = low;
    *hex5_4 = high;
}

/*
 * Момент наступного кроку: + ms мілісекунд. На 32-розрядному ARM тип long має
 * 32 розряди, і ms * 1 000 000 при кроці понад 2147 мс переповнився б, тож
 * цілі секунди додаються окремо, а в наносекунди переводиться лише залишок
 * (до 999 мс, тобто менше за 10^9).
 */
static void advance_ms(struct timespec *t, long ms)
{
    t->tv_sec += ms / 1000;
    t->tv_nsec += (ms % 1000) * 1000000L;
    if (t->tv_nsec >= NSEC_PER_SEC) {
        t->tv_nsec -= NSEC_PER_SEC;
        t->tv_sec++;
    }
}

int main(int argc, char *argv[])
{
    long step_ms = DEFAULT_MS;
    struct sigaction sa;
    struct timespec deadline;
    volatile uint32_t *hex3_0, *hex5_4;
    void *lw;
    int fd, step;

    if (argc > 1) {
        char *end;

        step_ms = strtol(argv[1], &end, 10);
        if (*end != '\0' || step_ms < MIN_MS || step_ms > MAX_MS) {
            fprintf(stderr, "Крок має бути від %d до %d мс\n", MIN_MS, MAX_MS);
            return 1;
        }
    }

    fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (fd == -1) {
        fprintf(stderr, "Не вдалося відкрити /dev/mem: %s\n", strerror(errno));
        return 1;
    }
    lw = mmap(NULL, LW_BRIDGE_SPAN, PROT_READ | PROT_WRITE, MAP_SHARED, fd, LW_BRIDGE_BASE);
    if (lw == MAP_FAILED) {
        fprintf(stderr, "Не вдалося відобразити міст ПЛІС: %s\n", strerror(errno));
        close(fd);
        return 1;
    }
    hex3_0 = (volatile uint32_t *)((char *)lw + HEX3_HEX0_BASE);
    hex5_4 = (volatile uint32_t *)((char *)lw + HEX5_HEX4_BASE);

    /* без SA_RESTART: Ctrl+C перериває clock_nanosleep, і цикл завершується одразу */
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_sigint;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);

    printf("Рухомий напис «intEL SoC FPGA», крок %ld мс, оберт %d кроків. Ctrl+C — стоп.\n",
           step_ms, TAPE_LEN);
    fflush(stdout);

    clock_gettime(CLOCK_MONOTONIC, &deadline);
    for (step = 0; !stop_requested; step = (step + 1) % TAPE_LEN) {
        show_frame(hex3_0, hex5_4, step);
        advance_ms(&deadline, step_ms);
        while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &deadline, NULL) == EINTR
               && !stop_requested)
            ;
    }

    *hex3_0 = 0;
    *hex5_4 = 0;
    munmap(lw, LW_BRIDGE_SPAN);
    close(fd);
    printf("\nЗупинено, індикатори погашено.\n");
    return 0;
}
