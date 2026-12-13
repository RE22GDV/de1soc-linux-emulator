/*
 * Додаткове завдання ЛР8: гра «Змійка» на VGA-виході DE1-SoC.
 *
 * Поле — у буфері пікселів (320 x 240, RGB 5-6-5, 0xC8000000), заголовок і
 * повідомлення — у символьному буфері (80 x 60, 0xC9000000), як у системі
 * DE1-SoC Computer. Змійка ходить клітинками 8 x 8 пікселів по полю 38 x 26
 * у рамці. Темп задає апаратний таймер FPGA Timer0: програма записує період
 * у його регістри й робить крок щоразу, коли таймер виставляє біт TO
 * (переривання не потрібне — біт опитується приблизно раз на мілісекунду).
 * Рахунок — на HEX5..HEX0, рівень швидкості — смужкою на LEDR.
 *
 * Керування: KEY3 — ліворуч, KEY2 — угору, KEY1 — униз, KEY0 — праворуч
 * (кнопки панелі); у терміналі — стрілки або WASD, P — пауза, Q — вихід.
 * Після зіткнення будь-яка кнопка (Enter у терміналі) починає нову гру.
 *
 *   gcc -Wall -O2 snake.c -o snake
 *   ./snake                 гра
 *   ./snake -a              автопілот: змійка грає сама
 *   ./snake -a -n 500 -t 60 -s 7   500 кроків по 60 мс, зерно 7 (для перевірки)
 *
 * Таймер не можна ділити з модулем timer_clock: якщо в таймері дозволено
 * переривання (ITO = 1), програма повідомляє про це й не запускається.
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>
#include "../address_map_arm.h"

/* ---- апаратура ---- */
#define PIXEL_BASE      FPGA_ONCHIP_BASE        /* 0xC8000000 */
#define PIXEL_SPAN      0x40000
#define CHAR_BASE       FPGA_CHAR_BASE          /* 0xC9000000 */
#define CHAR_SPAN       0x2000
#define SCREEN_W        320
#define SCREEN_H        240
#define TEXT_W          80
#define TEXT_H          60

#define TMR_STATUS      0       /* слова регістрів Interval Timer */
#define TMR_CONTROL     1
#define TMR_PERIODL     2
#define TMR_PERIODH     3
#define TMR_TO          0x1
#define TMR_ITO         0x1
#define TMR_CONT        0x2
#define TMR_START       0x4
#define TMR_STOP        0x8
#define TIMER_HZ        100000000u

#define KEY_EDGE        3       /* слово Edgecapture порту KEY */

/* ---- поле ---- */
#define CELL            8
#define HEADER_PX       16      /* 16 пікселів буфера = 32 точки екрана = 4 рядки символів по 8 точок */
#define GRID_W          (SCREEN_W / CELL)                     /* 40 разом із рамкою */
#define GRID_H          ((SCREEN_H - HEADER_PX) / CELL)       /* 28 разом із рамкою */
#define MAX_LEN         ((GRID_W - 2) * (GRID_H - 2))

#define C_BLACK         0x0000
#define C_HEADER        0x0010  /* темно-синій */
#define C_WALL          0x7BEF  /* сірий */
#define C_BODY          0x07E0  /* зелений */
#define C_HEAD          0xFFE0  /* жовтий */
#define C_FOOD          0xF800  /* червоний */
#define C_DEAD          0xF81F  /* пурпуровий — змійка після зіткнення */

#define START_MS        220     /* крок на початку гри */
#define SPEEDUP_MS      8       /* на скільки коротшає крок за кожну їжу */
#define MIN_STEP_MS     60

enum dir { RIGHT, UP, LEFT, DOWN };
static const int DX[4] = { 1, 0, -1, 0 };
static const int DY[4] = { 0, -1, 0, 1 };

struct pos { int x, y; };

struct game {
    struct pos body[MAX_LEN];   /* кільцевий буфер: body[head] — голова */
    int head, len;
    enum dir dir;
    enum dir queue[2];          /* повороти, натиснуті між кроками */
    int queued;
    struct pos food;
    int score, best, steps, games;
    int step_ms;
    int fixed_ms;               /* ключ -t: сталий крок, без прискорення (0 — звичайна гра) */
    int dead;
};

struct hw {
    volatile uint32_t *lw;
    volatile uint32_t *ledr, *hex3_0, *hex5_4, *key, *timer;
    volatile uint16_t *pixels;
    volatile char *chars;
    int fd;
};

static const uint8_t seg7[10] = { 0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F };
static volatile sig_atomic_t stop_requested;
static struct termios saved_tty;
static int tty_raw;

static void on_signal(int sig)
{
    (void)sig;
    stop_requested = 1;
}

/* ---------------- відображення ---------------- */

static void fill_rect(struct hw *h, int x0, int y0, int w, int ht, uint16_t c)
{
    for (int y = y0; y < y0 + ht; y++)
        for (int x = x0; x < x0 + w; x++)
            h->pixels[(y << 9) + x] = c;        /* адреса = (y << 10) + (x << 1) */
}

static void draw_cell(struct hw *h, struct pos p, uint16_t c)
{
    /* 7 x 7 з проміжком 1 піксель — клітинки видно окремо */
    fill_rect(h, p.x * CELL, HEADER_PX + p.y * CELL, CELL - 1, CELL - 1, c);
}

static void put_text(struct hw *h, int x, int y, const char *s)
{
    for (; *s && x < TEXT_W; s++, x++)
        h->chars[(y << 7) + x] = *s;
}

static void clear_text_row(struct hw *h, int y)
{
    for (int x = 0; x < TEXT_W; x++)
        h->chars[(y << 7) + x] = ' ';
}

static void clear_screen(struct hw *h)
{
    fill_rect(h, 0, 0, SCREEN_W, SCREEN_H, C_BLACK);
    for (int y = 0; y < TEXT_H; y++)
        clear_text_row(h, y);
}

static void show_number(struct hw *h, unsigned int n)
{
    uint32_t low = 0, high = 0;

    for (int d = 0; d < 6; d++) {
        uint32_t seg = seg7[n % 10];

        if (d < 4)
            low |= seg << (8 * d);
        else
            high |= seg << (8 * (d - 4));
        n /= 10;
        if (n == 0)
            break;
    }
    *h->hex3_0 = low;
    *h->hex5_4 = high;
}

static void draw_header(struct hw *h, const struct game *g)
{
    char line[TEXT_W + 1];

    snprintf(line, sizeof(line), "  SNAKE on DE1-SoC     SCORE %4d     BEST %4d     LENGTH %4d     STEP %3d ms ",
             g->score, g->best, g->len, g->step_ms);
    clear_text_row(h, 1);
    put_text(h, 0, 1, line);
}

static void draw_field(struct hw *h)
{
    fill_rect(h, 0, 0, SCREEN_W, HEADER_PX, C_HEADER);
    fill_rect(h, 0, HEADER_PX, SCREEN_W, SCREEN_H - HEADER_PX, C_BLACK);
    for (int x = 0; x < GRID_W; x++) {
        draw_cell(h, (struct pos){ x, 0 }, C_WALL);
        draw_cell(h, (struct pos){ x, GRID_H - 1 }, C_WALL);
    }
    for (int y = 0; y < GRID_H; y++) {
        draw_cell(h, (struct pos){ 0, y }, C_WALL);
        draw_cell(h, (struct pos){ GRID_W - 1, y }, C_WALL);
    }
    for (int y = 2; y < TEXT_H; y++)
        clear_text_row(h, y);
    put_text(h, 2, 2, "KEY3 left   KEY2 up   KEY1 down   KEY0 right      terminal: arrows/WASD, P, Q");
}

/* ---------------- таймер ---------------- */

static void timer_set_step(struct hw *h, int step_ms)
{
    uint32_t load = TIMER_HZ / 1000u * (uint32_t)step_ms - 1;   /* N + 1 тактів */

    h->timer[TMR_CONTROL] = TMR_STOP;
    h->timer[TMR_STATUS] = 0;
    h->timer[TMR_PERIODL] = load & 0xFFFF;      /* запис зупиняє й завантажує лічильник */
    h->timer[TMR_PERIODH] = load >> 16;
    h->timer[TMR_CONTROL] = TMR_CONT | TMR_START;   /* без ITO: біт TO опитується */
}

/* Смужка швидкості на LEDR: 1 світлодіод при 220 мс, усі 10 при 60 мс і коротшому кроці */
static uint32_t speed_bar(int step_ms)
{
    int level = 1 + (START_MS - step_ms) / ((START_MS - MIN_STEP_MS) / 9);

    if (level < 1)
        level = 1;                              /* крок -t довший за 220 мс */
    if (level > 10)
        level = 10;
    return (1u << level) - 1;
}

/* Новий крок гри: таймер, смужка на LEDR і заголовок змінюються разом */
static void set_step(struct hw *h, struct game *g, int step_ms)
{
    g->step_ms = step_ms;
    timer_set_step(h, step_ms);
    *h->ledr = speed_bar(step_ms);
    draw_header(h, g);
}

/* Чи настав кінець лічби; якщо так — скинути TO */
static int timer_expired(struct hw *h)
{
    if (!(h->timer[TMR_STATUS] & TMR_TO))
        return 0;
    h->timer[TMR_STATUS] = 0;
    return 1;
}

/* ---------------- гра ---------------- */

static struct pos body_at(const struct game *g, int i)     /* i = 0 — голова */
{
    return g->body[(g->head - i + MAX_LEN) % MAX_LEN];
}

static int on_body(const struct game *g, struct pos p, int skip_tail)
{
    for (int i = 0; i < g->len - skip_tail; i++) {
        struct pos b = body_at(g, i);

        if (b.x == p.x && b.y == p.y)
            return 1;
    }
    return 0;
}

static int is_wall(struct pos p)
{
    return p.x <= 0 || p.y <= 0 || p.x >= GRID_W - 1 || p.y >= GRID_H - 1;
}

static void place_food(struct hw *h, struct game *g)
{
    struct pos p;

    do {
        p.x = 1 + rand() % (GRID_W - 2);
        p.y = 1 + rand() % (GRID_H - 2);
    } while (on_body(g, p, 0));
    g->food = p;
    draw_cell(h, p, C_FOOD);
}

static void new_game(struct hw *h, struct game *g)
{
    g->len = 4;
    g->head = 3;
    for (int i = 0; i < g->len; i++)
        g->body[i] = (struct pos){ 6 + i, GRID_H / 2 };
    g->dir = RIGHT;
    g->queued = 0;
    g->score = 0;
    g->dead = 0;
    g->games++;
    draw_field(h);
    for (int i = 0; i < g->len; i++)
        draw_cell(h, body_at(g, i), i == 0 ? C_HEAD : C_BODY);
    place_food(h, g);
    show_number(h, 0);
    set_step(h, g, g->fixed_ms ? g->fixed_ms : START_MS);  /* таймер, LEDR, заголовок */
}

static void turn(struct game *g, enum dir d)
{
    enum dir last = g->queued ? g->queue[g->queued - 1] : g->dir;

    if (g->queued == 2 || d == last || (d + 2) % 4 == last)
        return;                 /* розворот назад і повтори ігноруються */
    g->queue[g->queued++] = d;
}

/* Автопілот: безпечний напрямок, що наближає до їжі; інакше будь-який безпечний */
static void autopilot(struct game *g)
{
    struct pos hd = body_at(g, 0);
    int best = -1, best_dist = 1 << 30;

    for (int d = 0; d < 4; d++) {
        struct pos n = { hd.x + DX[d], hd.y + DY[d] };
        int dist;

        if ((d + 2) % 4 == (int)g->dir || is_wall(n) || on_body(g, n, 1))
            continue;
        dist = abs(n.x - g->food.x) + abs(n.y - g->food.y);
        if (dist < best_dist) {
            best_dist = dist;
            best = d;
        }
    }
    if (best >= 0)
        g->dir = best;
}

static void game_over(struct hw *h, struct game *g)
{
    char line[TEXT_W + 1];

    g->dead = 1;
    if (g->score > g->best)
        g->best = g->score;
    for (int i = 0; i < g->len; i++)
        draw_cell(h, body_at(g, i), C_DEAD);
    snprintf(line, sizeof(line), "GAME OVER   score %d   -   press any KEY (Enter) to play again", g->score);
    put_text(h, (TEXT_W - (int)strlen(line)) / 2, 30, line);
    draw_header(h, g);
    *h->ledr = 0x3FF;
    printf("Гра %d: зіткнення, рахунок %d, довжина %d\r\n", g->games, g->score, g->len);
    fflush(stdout);
}

static void step(struct hw *h, struct game *g, int autoplay)
{
    struct pos hd, n;
    int grow;

    if (autoplay) {
        autopilot(g);
    } else if (g->queued) {
        g->dir = g->queue[0];
        g->queue[0] = g->queue[1];
        g->queued--;
    }
    hd = body_at(g, 0);
    n = (struct pos){ hd.x + DX[g->dir], hd.y + DY[g->dir] };
    grow = (n.x == g->food.x && n.y == g->food.y);
    g->steps++;
    if (is_wall(n) || on_body(g, n, grow ? 0 : 1)) {
        game_over(h, g);
        return;
    }
    if (!grow)
        draw_cell(h, body_at(g, g->len - 1), C_BLACK);     /* хвіст іде далі */
    draw_cell(h, hd, C_BODY);
    g->head = (g->head + 1) % MAX_LEN;
    g->body[g->head] = n;
    if (grow) {
        g->len++;
        g->score++;
        show_number(h, g->score);
        if (!g->fixed_ms && g->step_ms - SPEEDUP_MS >= MIN_STEP_MS)
            set_step(h, g, g->step_ms - SPEEDUP_MS);
        else
            draw_header(h, g);                  /* новий рахунок і довжина */
        if (g->len < MAX_LEN)
            place_food(h, g);
    }
    draw_cell(h, n, C_HEAD);
}

/* ---------------- введення ---------------- */

static void tty_restore(void)
{
    if (tty_raw)
        tcsetattr(STDIN_FILENO, TCSANOW, &saved_tty);
    tty_raw = 0;
}

static void tty_setup(void)
{
    struct termios t;

    if (!isatty(STDIN_FILENO) || tcgetattr(STDIN_FILENO, &saved_tty) != 0)
        return;
    t = saved_tty;
    t.c_lflag &= ~(ICANON | ECHO);
    t.c_cc[VMIN] = 0;
    t.c_cc[VTIME] = 0;
    if (tcsetattr(STDIN_FILENO, TCSANOW, &t) == 0)
        tty_raw = 1;
}

/* Повертає: -1 нічого, 0..3 напрямок, 'q' вихід, 'p' пауза, 'n' нова гра */
static int read_terminal(void)
{
    static int esc;             /* 0, 1 після ESC, 2 після ESC [ */
    unsigned char c;

    while (read(STDIN_FILENO, &c, 1) == 1) {
        if (esc == 1) {
            esc = (c == '[') ? 2 : 0;
            continue;
        }
        if (esc == 2) {
            esc = 0;
            switch (c) {
            case 'A': return UP;
            case 'B': return DOWN;
            case 'C': return RIGHT;
            case 'D': return LEFT;
            default: continue;
            }
        }
        switch (c) {
        case 27: esc = 1; break;
        case 'w': case 'W': return UP;
        case 's': case 'S': return DOWN;
        case 'd': case 'D': return RIGHT;
        case 'a': case 'A': return LEFT;
        case 'q': case 'Q': return 'q';
        case 'p': case 'P': return 'p';
        case '\r': case '\n': case ' ': return 'n';
        default: break;
        }
    }
    return -1;
}

/* Кнопки: KEY3 ліворуч, KEY2 угору, KEY1 униз, KEY0 праворуч.
 * Якщо між перевірками натиснуто кілька кнопок, береться кнопка з найбільшим номером. */
static int read_keys(struct hw *h)
{
    static const int key_dir[4] = { RIGHT, DOWN, UP, LEFT };
    uint32_t edge = h->key[KEY_EDGE] & 0xF;

    if (!edge)
        return -1;
    h->key[KEY_EDGE] = edge;                    /* запис скидає Edgecapture */
    for (int k = 3; k >= 0; k--)
        if (edge & (1u << k))
            return key_dir[k];
    return -1;
}

/* ---------------- запуск ---------------- */

/*
 * Контролери VGA: Resolution має бути 320 x 240 і 80 x 60, а передній буфер
 * пікселів — on-chip memory (так після ввімкнення). Якщо інша програма
 * залишила передній буфер в SDRAM, змійка просить обміну буферів і чекає,
 * поки біт S регістра Status стане 0.
 */
static int vga_check(volatile uint32_t *lw)
{
    volatile uint32_t *pix_ctrl = lw + PIXEL_BUF_CTRL_BASE / 4;
    volatile uint32_t *char_ctrl = lw + CHAR_BUF_CTRL_BASE / 4;
    struct timespec ms = { 0, 1000000 };

    if (pix_ctrl[2] != (SCREEN_H << 16 | SCREEN_W) || char_ctrl[2] != (TEXT_H << 16 | TEXT_W)) {
        fprintf(stderr, "Несподівана роздільна здатність VGA: 0x%08x, 0x%08x\n",
                (unsigned)pix_ctrl[2], (unsigned)char_ctrl[2]);
        return -1;
    }
    if (pix_ctrl[0] != PIXEL_BASE) {
        pix_ctrl[1] = PIXEL_BASE;               /* Backbuffer */
        pix_ctrl[0] = 1;                        /* запит обміну */
        for (int i = 0; (pix_ctrl[3] & 1) && i < 1000; i++)
            nanosleep(&ms, NULL);
        if (pix_ctrl[0] != PIXEL_BASE) {
            fprintf(stderr, "Передній буфер VGA не вдалося перемкнути на 0x%08x\n", PIXEL_BASE);
            return -1;
        }
    }
    return 0;
}

/* Звільнити відображення й /dev/mem, не змінюючи стану портів */
static void hw_unmap(void *lw, void *pix, void *chr, int fd)
{
    if (chr && chr != MAP_FAILED)
        munmap(chr, CHAR_SPAN);
    if (pix && pix != MAP_FAILED)
        munmap(pix, PIXEL_SPAN);
    if (lw && lw != MAP_FAILED)
        munmap(lw, LW_BRIDGE_SPAN);
    if (fd != -1)
        close(fd);
}

static int hw_open(struct hw *h)
{
    void *lw, *pix, *chr;

    h->fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (h->fd == -1) {
        fprintf(stderr, "Не вдалося відкрити /dev/mem: %s\n", strerror(errno));
        return -1;
    }
    lw = mmap(NULL, LW_BRIDGE_SPAN, PROT_READ | PROT_WRITE, MAP_SHARED, h->fd, LW_BRIDGE_BASE);
    if (lw == MAP_FAILED) {
        fprintf(stderr, "Не вдалося відобразити міст ПЛІС: %s\n", strerror(errno));
        hw_unmap(NULL, NULL, NULL, h->fd);
        return -1;
    }
    if (vga_check(lw) != 0) {                   /* повідомлення друкує vga_check */
        hw_unmap(lw, NULL, NULL, h->fd);
        return -1;
    }
    pix = mmap(NULL, PIXEL_SPAN, PROT_READ | PROT_WRITE, MAP_SHARED, h->fd, PIXEL_BASE);
    chr = mmap(NULL, CHAR_SPAN, PROT_READ | PROT_WRITE, MAP_SHARED, h->fd, CHAR_BASE);
    if (pix == MAP_FAILED || chr == MAP_FAILED) {
        fprintf(stderr, "Не вдалося відобразити пам'ять VGA: %s\n", strerror(errno));
        hw_unmap(lw, pix, chr, h->fd);
        return -1;
    }
    h->lw = lw;
    h->ledr = (volatile uint32_t *)((char *)lw + LEDR_BASE);
    h->hex3_0 = (volatile uint32_t *)((char *)lw + HEX3_HEX0_BASE);
    h->hex5_4 = (volatile uint32_t *)((char *)lw + HEX5_HEX4_BASE);
    h->key = (volatile uint32_t *)((char *)lw + KEY_BASE);
    h->timer = (volatile uint32_t *)((char *)lw + TIMER_BASE);
    h->pixels = pix;
    h->chars = chr;
    return 0;
}

static void hw_close(struct hw *h)
{
    h->timer[TMR_CONTROL] = TMR_STOP;
    h->timer[TMR_STATUS] = 0;
    clear_screen(h);
    *h->ledr = 0;
    *h->hex3_0 = 0;
    *h->hex5_4 = 0;
    hw_unmap((void *)h->lw, (void *)h->pixels, (void *)h->chars, h->fd);
}

static void usage(const char *prog)
{
    fprintf(stderr, "Використання: %s [-a] [-n кроків] [-t мс] [-s зерно]\n"
            "  -a  автопілот   -n  зупинитися після N кроків   -t  крок, мс (60..1000)\n", prog);
}

int main(int argc, char *argv[])
{
    static struct game g;
    struct hw h;
    struct sigaction sa;
    struct timespec ms = { 0, 1000000 };
    int autoplay = 0, max_steps = 0, fixed_ms = 0, paused = 0, opt;
    unsigned int seed = (unsigned int)time(NULL);

    while ((opt = getopt(argc, argv, "an:t:s:")) != -1) {
        switch (opt) {
        case 'a': autoplay = 1; break;
        case 'n': max_steps = atoi(optarg); break;
        case 't': fixed_ms = atoi(optarg); break;
        case 's': seed = (unsigned int)strtoul(optarg, NULL, 10); break;
        default: usage(argv[0]); return 1;
        }
    }
    if (fixed_ms && (fixed_ms < MIN_STEP_MS || fixed_ms > 1000)) {
        usage(argv[0]);
        return 1;
    }
    if (hw_open(&h) != 0)
        return 1;
    if (h.timer[TMR_CONTROL] & TMR_ITO) {
        fprintf(stderr, "Таймер FPGA Timer0 уже використовує модуль ядра "
                "(timer_clock?). Спершу: rmmod timer_clock\n");
        hw_unmap((void *)h.lw, (void *)h.pixels, (void *)h.chars, h.fd);
        return 1;
    }
    srand(seed);

    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    tty_setup();
    printf("Змійка на VGA (вікно «DE1-SoC — монітор VGA»). %s Q або Ctrl+C — вихід.\r\n",
           autoplay ? "Автопілот." : "KEY3/KEY2/KEY1/KEY0 або стрілки.");
    fflush(stdout);

    h.key[KEY_EDGE] = 0xF;                      /* старі натискання не рахуються */
    g.fixed_ms = fixed_ms;
    new_game(&h, &g);

    while (!stop_requested && !(max_steps && g.steps >= max_steps)) {
        int in = read_terminal();
        int key = read_keys(&h);

        if (in == 'q')
            break;
        if (in == 'p') {
            paused = !paused;
            put_text(&h, 36, 30, paused ? "PAUSE" : "     ");
        }
        if (g.dead && (key >= 0 || in == 'n' || autoplay)) {
            new_game(&h, &g);
            continue;
        }
        if (in >= 0 && in < 4)
            turn(&g, (enum dir)in);
        if (key >= 0)
            turn(&g, (enum dir)key);
        if (timer_expired(&h) && !paused && !g.dead)
            step(&h, &g, autoplay);
        nanosleep(&ms, NULL);
    }

    if (g.score > g.best)
        g.best = g.score;
    printf("\r\nПідсумок: кроків %d, ігор %d, рахунок %d, довжина %d, найкращий %d\r\n",
           g.steps, g.games, g.score, g.len, g.best);
    tty_restore();
    hw_close(&h);
    return 0;
}
