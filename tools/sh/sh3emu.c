/* sh3emu: an SH-3 (SH7709 family, big-endian) system interpreter for the NTG1
 * navigation software, written from the Renesas manuals.
 *
 *   cc -O2 -o sh3emu tools/sh/sh3emu.c
 *   ./sh3emu IMAGE.decoded.bin [--max N] [--dvd DISC.iso] [--flash ADDR=FILE] [--flash-out FILE]
 *            [--most-on] [--patch ADDR=WORD] [--bp ADDR] [--reg rN=VALUE] [--io ADDR=VALUE] [--adc INPUT=VALUE]
 *            [--tap ADDR] [--trace LO-HI] [--dump ADDR:LENGTH] [--dvd-quiet] [--pclk N] [-v]
 *
 *   cc -O2 -shared -fPIC -DSH3EMU_LIB -o libsh3emu.so tools/sh/sh3emu.c     (for ctypes, see test_sh3emu.py)
 *
 * The image is the decoded application package (python3 -m ntg1 firmware ISO DIR). It is
 * never part of this repository: it is read from the user's own disc at run time.
 *
 * What is modelled: the CPU with privileged state (SR, register banks, SSR/SPC, VBR,
 * exceptions, interrupts, SLEEP), 64 MB of RAM in area 3, the flash chip in area 0 with its
 * program and erase commands, the timer unit, the interrupt controller's priorities, the
 * analog converter, DMA, and the transmit side of the three serial ports (their text goes
 * to stdout, one line per channel of the software's console multiplexer). Of the board: the
 * pins that load the FPGA, the missing development Ethernet board, the FPGA's port to the
 * MOST transceiver with the chip behind it (sh3emu_most.c), and the FPGA's port to the DVD
 * drive with an ATAPI drive behind it that serves an image file (sh3emu_ata.c; its interrupt
 * arrives on the IRL pins at level 4, the transceiver's control message interrupt at level 9,
 * remembered by the FPGA until acknowledged). Every other device register keeps the value last written and reads back as
 * that; all such accesses are counted and reported, which is how the next missing device
 * shows itself. No MMU, no cache. Time: one instruction is one peripheral clock
 * (36.864 MHz), so a simulated second costs about 37 million instructions.
 *
 * With this the V19 image starts VxWorks and the whole navigation application. With --dvd
 * its own driver finds the drive, the disc is mounted and its files are opened. What comes
 * next depends on the flash: the software compares the packages on the disc with the ones
 * in the flash and installs what differs, as on a real update. --flash puts a file there
 * before the start (the application package as it is on the disc belongs at A0030000),
 * --flash-out keeps the 4 MB for the next run.
 *
 * Without --most-on the MOST ring is dark and the software shuts the box down in good order
 * about 20 seconds after the start. With it the software's network layer reaches "network
 * on" and the box stays on. The GPS receiver is not modelled: the database manager asks for
 * the version of the receiver's software and would wait 35 seconds and then try to update
 * it. For V19 the patches
 *   --patch 0c2296ba=e064 --patch 0c2296bc=7064 --patch 0c2296be=7064 --patch 0c2296c0=000b --patch 0c2296c2=0009
 * make the version query answer 300 (no update wanted). With both, the database manager
 * opens the map database, loads its tables, the map task opens the map file and the software
 * reports itself fully operable. It then waits for the head unit. That side is not in this
 * file: built as a library, the interpreter takes control messages for the software
 * (sh3_most_receive) and hands out the ones it sends (sh3_most_sent), and navbox.py plays the
 * head unit with them, up to a route request.
 *
 * --patch replaces one instruction word of the loaded image. The software's console falls
 * silent after 10 seconds when no logging terminal answers on the serial line; for V19
 * --patch 0c128c70=afc7 skips that check, so that the trace goes on.
 */
#include <setjmp.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "sh3emu_ata.c"
#include "sh3emu_most.c"

#define RAM_SIZE   0x04000000u          /* area 3: 0x0C000000..0x0FFFFFFF */
#define FLASH_SIZE 0x01000000u          /* area 0, mirrored */

#define SR_MD 0x40000000u
#define SR_RB 0x20000000u
#define SR_BL 0x10000000u
#define SR_IMASK 0x000000F0u
#define SR_HI_MASK (SR_MD | SR_RB | SR_BL | SR_IMASK)

enum { STOP_LIMIT = 1, STOP_BREAK = 2, STOP_FATAL = 3, STOP_DEADLOCK = 4 };

/* interrupt sources */
enum {
    IRQ_TMU0, IRQ_TMU1, IRQ_TMU2, IRQ_SCI_RXI, IRQ_SCI_TXI,
    IRQ_IRQ0, IRQ_IRQ1, IRQ_IRQ2, IRQ_IRQ3, IRQ_IRQ4, IRQ_IRQ5, IRQ_PINT07, IRQ_PINT815,
    IRQ_DMAC0, IRQ_DMAC1, IRQ_DMAC2, IRQ_DMAC3,
    IRQ_IRDA_RXI, IRQ_IRDA_TXI, IRQ_SCIF_RXI, IRQ_SCIF_TXI, IRQ_ADC, IRQ_COUNT
};
/* priority register: 0 IPRA, 1 IPRB (0xFFFFFEE2/4), 2 IPRC, 3 IPRD, 4 IPRE (0xA4000016/18/1A) */
static const struct { uint16_t evt2; uint8_t ipr, shift, legacy; const char *name; } IRQS[IRQ_COUNT] = {
    {0x400, 0, 12, 1, "TMU0"}, {0x420, 0, 8, 1, "TMU1"}, {0x440, 0, 4, 1, "TMU2"},
    {0x500, 1, 4, 1, "SCI-RXI"}, {0x520, 1, 4, 1, "SCI-TXI"},
    {0x600, 2, 0, 0, "IRQ0"}, {0x620, 2, 4, 0, "IRQ1"}, {0x640, 2, 8, 0, "IRQ2"}, {0x660, 2, 12, 0, "IRQ3"},
    {0x680, 3, 0, 0, "IRQ4"}, {0x6A0, 3, 4, 0, "IRQ5"}, {0x700, 3, 12, 0, "PINT0-7"}, {0x720, 3, 8, 0, "PINT8-15"},
    {0x800, 4, 12, 0, "DMAC0"}, {0x820, 4, 12, 0, "DMAC1"}, {0x840, 4, 12, 0, "DMAC2"}, {0x860, 4, 12, 0, "DMAC3"},
    {0x8A0, 4, 8, 0, "IrDA-RXI"}, {0x8E0, 4, 8, 0, "IrDA-TXI"}, {0x920, 4, 4, 0, "SCIF-RXI"}, {0x960, 4, 4, 0, "SCIF-TXI"},
    {0x980, 4, 0, 0, "ADC"},
};

#define IOLOG_MAX 8192
#define EXT_SLOTS 65536                 /* generic device bytes, open addressing */
#define BRANCH_RING 64
#define OVERRIDE_MAX 64
#define CON_CHANNELS 48                 /* console lines being collected per serial port */
#define ADC_SCAN_PCLK 2000              /* peripheral clocks for one scan of four analog inputs */
#define PCLK_HZ 36864000.0              /* peripheral clock: the system timer divides it to 1 kHz */

typedef struct {
    uint32_t addr; uint8_t size, write; uint64_t count; uint32_t first_pc, first_value, last_value;
} IoLog;

typedef struct Machine {
    uint32_t r[16], rbank[8];
    uint32_t pc, pr, gbr, vbr, mach, macl, ssr, spc;
    uint32_t sr;                        /* MD, RB, BL, IMASK */
    uint32_t t, s, q, m;
    uint8_t *ram, *flash;
    int flash_state;                    /* position in the flash chip's command sequence */
    uint32_t flash_programs, flash_erases;
    uint64_t cycles, next_event, idle_cycles, limit;
    int sleeping, check_irq;
    uint32_t pending;                   /* bit per IRQ source */
    uint64_t irq_taken[IRQ_COUNT], irl_taken, exceptions, dma_units;
    /* devices */
    uint8_t reg_ff[0x400];              /* 0xFFFFFC00..0xFFFFFFFF */
    uint8_t reg_a4[0x1000];             /* 0xA4000000..0xA4000FFF */
    uint32_t ext_addr[EXT_SLOTS]; uint8_t ext_val[EXT_SLOTS], ext_used[EXT_SLOTS];
    struct { uint32_t tcor, tcnt; uint16_t tcr; uint64_t base; } tmu[3];
    uint8_t tstr;
    uint32_t cycles_per_pclk;           /* CPU cycles per peripheral clock */
    /* diagnostics */
    IoLog iolog[IOLOG_MAX]; int iolog_n; int verbose;
    uint32_t ring_from[BRANCH_RING], ring_to[BRANCH_RING]; unsigned ring_pos;
    uint8_t *bpmap; int bp_count; int bp_skip;
    uint32_t ov_addr[OVERRIDE_MAX], ov_val[OVERRIDE_MAX]; int ov_n;
    uint32_t trace_lo, trace_hi;        /* device accesses in this range are printed one by one */
    Ata ata;                            /* the DVD drive behind the FPGA at 0xB8300000 */
    struct { uint8_t chan, n; char text[250]; } con[3][CON_CHANNELS];
    uint8_t con_cur[3], con_esc[3];
    uint64_t adc_at;                    /* cycle at which the running analog scan ends, 0: none */
    uint16_t adc[8];                    /* the eight analog inputs, 10 bits */
    Most most;                          /* the MOST transceiver behind its FPGA port */
    int most_pin, most_latch;           /* its interrupt line, and the FPGA's memory of the line going active */
    uint64_t con_bytes;
    char fatal_msg[256];
    jmp_buf jb;
    void (*putc_cb)(int channel, int c);
    void (*line_cb)(const char *line);
} Machine;

static void fatal(Machine *m, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(m->fatal_msg, sizeof m->fatal_msg, fmt, ap);
    va_end(ap);
    longjmp(m->jb, STOP_FATAL);
}

/* ---------------------------------------------------------------- status register */

static inline uint32_t get_sr(const Machine *m)
{
    return m->sr | (m->m << 9) | (m->q << 8) | (m->s << 1) | m->t;
}

static void set_sr(Machine *m, uint32_t v)
{
    uint32_t old_bank = (m->sr & SR_MD) && (m->sr & SR_RB);
    uint32_t new_bank = (v & SR_MD) && (v & SR_RB);
    if (old_bank != new_bank) {
        for (int i = 0; i < 8; i++) {
            uint32_t x = m->r[i];
            m->r[i] = m->rbank[i];
            m->rbank[i] = x;
        }
    }
    m->sr = v & SR_HI_MASK;
    m->m = (v >> 9) & 1;
    m->q = (v >> 8) & 1;
    m->s = (v >> 1) & 1;
    m->t = v & 1;
    m->check_irq = 1;
}

/* ---------------------------------------------------------------- device registers */

static inline uint32_t be_get(const uint8_t *p, int size)
{
    return size == 1 ? p[0] : size == 2 ? (uint32_t)(p[0] << 8 | p[1])
         : ((uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]);
}

static inline void be_put(uint8_t *p, int size, uint32_t v)
{
    if (size == 1) p[0] = (uint8_t)v;
    else if (size == 2) { p[0] = (uint8_t)(v >> 8); p[1] = (uint8_t)v; }
    else { p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v; }
}

static unsigned ext_slot(Machine *m, uint32_t a, int create)
{
    unsigned h = (a * 2654435761u) >> 16;
    for (unsigned i = 0; i < EXT_SLOTS; i++) {
        unsigned k = (h + i) & (EXT_SLOTS - 1);
        if (!m->ext_used[k]) {
            if (!create) return EXT_SLOTS;
            m->ext_used[k] = 1;
            m->ext_addr[k] = a;
            m->ext_val[k] = 0;
            return k;
        }
        if (m->ext_addr[k] == a) return k;
    }
    fatal(m, "device byte table full");
    return EXT_SLOTS;
}

static uint32_t store_get(Machine *m, uint32_t ca, int size)
{
    if (ca >= 0xFFFFFC00u) return be_get(m->reg_ff + (ca - 0xFFFFFC00u), size);
    if (ca >= 0xA4000000u && ca < 0xA4001000u - 3) return be_get(m->reg_a4 + (ca - 0xA4000000u), size);
    uint32_t v = 0;
    for (int i = 0; i < size; i++) {
        unsigned k = ext_slot(m, ca + i, 0);
        v = v << 8 | (k < EXT_SLOTS ? m->ext_val[k] : 0);
    }
    return v;
}

static void store_put(Machine *m, uint32_t ca, int size, uint32_t v)
{
    if (ca >= 0xFFFFFC00u) { be_put(m->reg_ff + (ca - 0xFFFFFC00u), size, v); return; }
    if (ca >= 0xA4000000u && ca < 0xA4001000u - 3) { be_put(m->reg_a4 + (ca - 0xA4000000u), size, v); return; }
    for (int i = 0; i < size; i++)
        m->ext_val[ext_slot(m, ca + i, 1)] = (uint8_t)(v >> (8 * (size - 1 - i)));
}

static void io_log(Machine *m, uint32_t ca, int size, int write, uint32_t value)
{
    unsigned h = ((ca * 2654435761u) >> 19) ^ (unsigned)(write * 4096 + size);
    if (ca >= m->trace_lo && ca < m->trace_hi)
        printf("[io] %s%d %08x %s %x  pc %08x\n", write ? "w" : "r", size * 8, ca, write ? "<-" : "->", value, m->pc);
    for (unsigned i = 0; i < IOLOG_MAX; i++) {
        IoLog *e = &m->iolog[(h + i) % IOLOG_MAX];
        if (!e->count) {
            if (m->iolog_n >= IOLOG_MAX - 1) return;
            m->iolog_n++;
            e->addr = ca; e->size = (uint8_t)size; e->write = (uint8_t)write;
            e->first_pc = m->pc; e->first_value = value;
            if (m->verbose)
                fprintf(stderr, "[io] %s%d %08x %s %x at pc %08x\n", write ? "w" : "r", size * 8, ca,
                        write ? "<-" : "->", value, m->pc);
        }
        if (e->addr == ca && e->size == size && e->write == write) {
            e->count++;
            e->last_value = value;
            return;
        }
    }
}

/* ---- interrupts */

static int irq_level(const Machine *m, int src)
{
    static const uint32_t where[5] = {0x2E2, 0x2E4, 0x016, 0x018, 0x01A};
    const uint8_t *p = IRQS[src].ipr < 2 ? m->reg_ff + where[IRQS[src].ipr] : m->reg_a4 + where[IRQS[src].ipr];
    return (be_get(p, 2) >> IRQS[src].shift) & 15;
}

static void exception(Machine *m, uint32_t offset, uint32_t spc)
{
    m->spc = spc;
    m->ssr = get_sr(m);
    set_sr(m, get_sr(m) | SR_MD | SR_RB | SR_BL);
    m->ring_from[m->ring_pos % BRANCH_RING] = spc | 1;
    m->ring_to[m->ring_pos++ % BRANCH_RING] = m->vbr + offset;
    m->pc = m->vbr + offset;
    m->exceptions++;
}

static uint32_t store_get(Machine *m, uint32_t ca, int size);

/* The FPGA asks for interrupts on the IRL pins, as an encoded level. Known so far: the DVD drive's
   interrupt line at level 4, let through by bit 5 of the FPGA's enable register at 0xB8000000, and
   the MOST transceiver's line at level 9, let through by bit 1. The transceiver's interrupt is
   remembered when its line goes active, until the software writes bit 1 to 0xB8000004. */
static int irl_level(Machine *m)
{
    if (m->most_latch && (store_get(m, 0xB8000000u, 2) & 0x02)) return 9;
    if (m->ata.intrq && !(m->ata.devctl & 2) && (store_get(m, 0xB8000000u, 2) & 0x20)) return 4;
    return 0;
}

static void most_line(Machine *m)
{
    int pin = most_int(&m->most);
    if (pin && !m->most_pin) m->most_latch = 1;
    m->most_pin = pin;
    m->check_irq = 1;
}

static int irq_accept(Machine *m)
{
    int irl = irl_level(m);
    if ((!m->pending && !irl) || (m->sr & SR_BL)) return 0;
    int best = -1, best_level = (int)((m->sr & SR_IMASK) >> 4);
    for (int i = 0; i < IRQ_COUNT; i++)
        if (m->pending >> i & 1) {
            int level = irq_level(m, i);
            if (level > best_level) { best = i; best_level = level; }
        }
    if (irl > best_level) { best = IRQ_COUNT; best_level = irl; }
    if (best < 0) return 0;
    uint32_t level_code = 0x200u + (uint32_t)(15 - best_level) * 0x20u;
    uint32_t evt2 = best == IRQ_COUNT ? level_code : IRQS[best].evt2;
    be_put(m->reg_ff + 0x3D8, 4, best < IRQ_COUNT && IRQS[best].legacy ? evt2 : level_code);    /* INTEVT */
    be_put(m->reg_a4 + 0x000, 4, evt2);             /* INTEVT2 */
    if (best == IRQ_COUNT) m->irl_taken++; else m->irq_taken[best]++;
    m->sleeping = 0;
    exception(m, 0x600, m->pc);
    return 1;
}

static void irq_set(Machine *m, int src, int on)
{
    uint32_t bit = 1u << src;
    if (on) { if (!(m->pending & bit)) { m->pending |= bit; m->check_irq = 1; } }
    else m->pending &= ~bit;
}

/* ---- timer unit (TMU), registers at 0xFFFFFE90.. */

static uint64_t tmu_period(const Machine *m, int ch)
{
    static const uint32_t div[8] = {4, 16, 64, 256, 0, 0, 0, 0};
    return (uint64_t)div[m->tmu[ch].tcr & 7] * m->cycles_per_pclk;
}

static void tmu_sync(Machine *m, int ch)
{
    uint64_t period = tmu_period(m, ch);
    if (!(m->tstr >> ch & 1) || !period) { m->tmu[ch].base = m->cycles; return; }
    uint64_t ticks = (m->cycles - m->tmu[ch].base) / period;
    m->tmu[ch].base += ticks * period;
    if (ticks <= m->tmu[ch].tcnt) m->tmu[ch].tcnt -= (uint32_t)ticks;
    else {
        uint64_t over = ticks - m->tmu[ch].tcnt - 1;
        m->tmu[ch].tcnt = (uint32_t)(m->tmu[ch].tcor - over % ((uint64_t)m->tmu[ch].tcor + 1));
        m->tmu[ch].tcr |= 0x100;                    /* UNF */
    }
}

static void tmu_update(Machine *m)
{
    m->next_event = UINT64_MAX;
    for (int ch = 0; ch < 3; ch++) {
        tmu_sync(m, ch);
        irq_set(m, IRQ_TMU0 + ch, (m->tmu[ch].tcr & 0x120) == 0x120);
        uint64_t period = tmu_period(m, ch);
        if ((m->tstr >> ch & 1) && period) {
            uint64_t at = m->tmu[ch].base + ((uint64_t)m->tmu[ch].tcnt + 1) * period;
            if (at < m->next_event) m->next_event = at;
        }
    }
    if (m->adc_at && m->cycles >= m->adc_at) { m->adc_at = 0; m->reg_a4[0x90] |= 0x80; }    /* ADF */
    irq_set(m, IRQ_ADC, (m->reg_a4[0x90] & 0xC0) == 0xC0);
    if (m->adc_at && m->adc_at < m->next_event) m->next_event = m->adc_at;
}

/* ---- serial output */

static void con_flush(Machine *m, int port, int k)
{
    static const char *name[3] = {"sci", "irda", "scif"};
    int chan = m->con[port][k].chan;
    if (!m->con[port][k].n) return;
    m->con[port][k].text[m->con[port][k].n] = 0;
    char line[320];
    if (chan > 32 && chan < 127) snprintf(line, sizeof line, "[%s/%c] %s", name[port], chan, m->con[port][k].text);
    else if (chan) snprintf(line, sizeof line, "[%s/%02x] %s", name[port], chan, m->con[port][k].text);
    else snprintf(line, sizeof line, "[%s] %s", name[port], m->con[port][k].text);
    if (m->line_cb) m->line_cb(line);
    else { puts(line); fflush(stdout); }
    m->con[port][k].n = 0;
}

static void con_put(Machine *m, int port, int c)
{
    m->con_bytes++;
    if (m->putc_cb) { m->putc_cb(port, c); return; }
    /* The software's console multiplexer ("Multikonsole") marks a change of channel with E5 <letter>,
       also in the middle of a line: one line is collected per channel. Line 0 is text before any mark. */
    if (c == 0xE5 && !m->con_esc[port]) { m->con_esc[port] = 1; return; }
    if (m->con_esc[port]) {
        int k = 1;
        m->con_esc[port] = 0;
        while (k < CON_CHANNELS - 1 && m->con[port][k].chan && m->con[port][k].chan != c) k++;
        if (m->con[port][k].chan != c) { con_flush(m, port, k); m->con[port][k].chan = (uint8_t)c; }
        m->con_cur[port] = (uint8_t)k;
        return;
    }
    int k = m->con_cur[port];
    if (c == '\n') { con_flush(m, port, k); return; }
    if (c == '\r') return;
    if (m->con[port][k].n > 240) con_flush(m, port, k);
    if (c >= 32 && c < 127) m->con[port][k].text[m->con[port][k].n++] = (char)c;
    else m->con[port][k].n += (uint8_t)snprintf(m->con[port][k].text + m->con[port][k].n, 8, "\\x%02x", c & 255);
}

static void serial_irqs(Machine *m)
{
    irq_set(m, IRQ_SCI_TXI, m->reg_ff[0x284] & 0x80);           /* SCSCR.TIE, TDRE always set */
    irq_set(m, IRQ_IRDA_TXI, m->reg_a4[0x144] & 0x80);          /* SCSCR1/2 are 8 bits wide */
    irq_set(m, IRQ_SCIF_TXI, m->reg_a4[0x154] & 0x80);
}

/* ---- dispatch */

/* The flash chip, as far as the software uses it (AMD style command set on a 16-bit bus):
 * AA 55 A0 + one data word programs (bits can only go from 1 to 0); AA 55 80 AA 55 30
 * erases the sector written to, AA 55 80 AA 55 10 the whole chip.  Everything completes
 * at once, so the status polling that follows reads the final data.  Sectors are taken
 * as 64 KB, 8 KB in the first 64 KB (the chip type is not known). */
static void flash_write(Machine *m, uint32_t ca, uint32_t v)
{
    uint32_t off = ca & (FLASH_SIZE - 1) & ~1u, key = off & 0xFFFEu, b = v & 0xFFu;
    switch (m->flash_state) {
    case 0: m->flash_state = (key == 0xAAAAu && b == 0xAA) ? 1 : 0; return;
    case 1: m->flash_state = (key == 0x5554u && b == 0x55) ? 2 : 0; return;
    case 2:
        m->flash_state = key != 0xAAAAu ? 0 : b == 0xA0 ? 3 : b == 0x80 ? 4 : 0;
        return;
    case 3:
        m->flash[off] &= (uint8_t)(v >> 8); m->flash[off + 1] &= (uint8_t)v;
        m->flash_programs++; m->flash_state = 0;
        return;
    case 4: m->flash_state = (key == 0xAAAAu && b == 0xAA) ? 5 : 0; return;
    case 5: m->flash_state = (key == 0x5554u && b == 0x55) ? 6 : 0; return;
    default:
        if (b == 0x30) {
            uint32_t size = off < 0x10000u ? 0x2000u : 0x10000u;
            memset(m->flash + (off & ~(size - 1)), 0xFF, size);
            m->flash_erases++;
        } else if (b == 0x10 && key == 0xAAAAu) {
            memset(m->flash, 0xFF, FLASH_SIZE);
            m->flash_erases++;
        }
        m->flash_state = 0;
        return;
    }
}

static uint32_t io_read(Machine *m, uint32_t a, int size)
{
    uint32_t ca = a >= 0xE0000000u ? a : (0xA0000000u | (a & 0x1FFFFFFFu));
    uint32_t v;
    if (ca < 0xA4000000u) {                         /* area 0: flash */
        if (ca >= m->trace_lo && ca < m->trace_hi) {   /* one line per run of consecutive reads */
            static uint32_t next;
            if (ca != next) printf("[flash] read from %08x (%d bytes at a time)  pc %08x\n", ca, size, m->pc);
            next = ca + (uint32_t)size;
        }
        return be_get(m->flash + ((ca & (FLASH_SIZE - 1)) & ~(uint32_t)(size - 1)), size);
    }
    if (ca >= 0xF0000000u && ca < 0xF2000000u) return 0;        /* cache address and data arrays */
    if (ca >= 0xB0000000u && ca < 0xB4000000u) {    /* area 4: the development Ethernet board, not fitted */
        v = 0xFFFFFFFFu >> (32 - 8 * size);
        io_log(m, ca, size, 0, v);
        return v;
    }
    for (int i = 0; i < m->ov_n; i++)
        if (m->ov_addr[i] == ca) { io_log(m, ca, size, 0, m->ov_val[i]); return m->ov_val[i]; }
    if (ca >= 0xB8300000u && ca < 0xB8300100u && ata_read(&m->ata, ca - 0xB8300000u, &v)) {
        io_log(m, ca, size, 0, v);
        m->check_irq = 1;
        return v;
    }
    switch (ca) {
    case 0xFFFFFE88u: v = 0x84; break;              /* SCSSR: TDRE, TEND */
    case 0xA4000148u: case 0xA4000158u: v = 0x0060; break;   /* SCSSR1/2: TEND, TDFE */
    case 0xA400014Eu: case 0xA400015Eu: v = 0; break;        /* SCFDR1/2: both FIFOs empty */
    case 0xA4000128u:                               /* port E: bit 4 (FPGA INIT) follows bit 5 (PROGRAM) */
        v = store_get(m, ca, size);
        v = (v & ~0x10u) | ((v & 0x20) ? 0x10 : 0);
        break;
    case 0xA4000130u: v = store_get(m, ca, size) | 0x10; break;     /* port J bit 4: FPGA DONE */
    case 0xA4000080u: case 0xA4000084u: case 0xA4000088u: case 0xA400008Cu:     /* analog data, upper 8 bits */
        v = (m->adc[((m->reg_a4[0x90] & 4) ? 4 : 0) + ((ca >> 2) & 3)] >> 2) & 0xFF; break;
    case 0xA4000082u: case 0xA4000086u: case 0xA400008Au: case 0xA400008Eu:     /* lower 2 bits */
        v = (m->adc[((m->reg_a4[0x90] & 4) ? 4 : 0) + ((ca >> 2) & 3)] & 3) << 6; break;
    case 0xB820008Cu: v = most_read(&m->most); most_line(m); break; /* MOST transceiver: next byte */
    case 0xB8000008u: v = store_get(m, ca, size) | (m->ata.intrq ? 0x24 : 0) | (m->most_pin ? 0x02 : 0); break;  /* FPGA interrupt status */
    case 0xFFFFFE92u: v = m->tstr; break;
    case 0xFFFFFE94u: case 0xFFFFFEA0u: case 0xFFFFFEACu:
        v = m->tmu[(ca - 0xFFFFFE94u) / 12].tcor; break;
    case 0xFFFFFE98u: case 0xFFFFFEA4u: case 0xFFFFFEB0u:
        tmu_sync(m, (int)((ca - 0xFFFFFE98u) / 12));
        v = m->tmu[(ca - 0xFFFFFE98u) / 12].tcnt; break;
    case 0xFFFFFE9Cu: case 0xFFFFFEA8u: case 0xFFFFFEB4u:
        tmu_sync(m, (int)((ca - 0xFFFFFE9Cu) / 12));
        v = m->tmu[(ca - 0xFFFFFE9Cu) / 12].tcr; break;
    default: v = store_get(m, ca, size); break;
    }
    io_log(m, ca, size, 0, v);
    return v;
}

static void io_write(Machine *m, uint32_t a, int size, uint32_t v)
{
    uint32_t ca = a >= 0xE0000000u ? a : (0xA0000000u | (a & 0x1FFFFFFFu));
    if (ca >= 0xF0000000u && ca < 0xF2000000u) return;          /* cache address and data arrays */
    io_log(m, ca, size, 1, v);
    if (ca < 0xA4000000u) { flash_write(m, ca, v); return; }
    if (ca >= 0xB8300000u && ca < 0xB8300100u) {
        m->check_irq = 1;
        if (ata_write(&m->ata, ca - 0xB8300000u, v)) return;
    }
    switch (ca) {
    case 0xFFFFFE86u: con_put(m, 0, (int)(v & 255)); return;
    case 0xA4000146u: con_put(m, 1, (int)(v & 255)); return;
    case 0xA4000156u: con_put(m, 2, (int)(v & 255)); return;
    case 0xFFFFFE92u:
        tmu_update(m); m->tstr = (uint8_t)(v & 7);
        for (int ch = 0; ch < 3; ch++) m->tmu[ch].base = m->cycles;
        tmu_update(m); return;
    case 0xFFFFFE94u: case 0xFFFFFEA0u: case 0xFFFFFEACu:
        tmu_update(m); m->tmu[(ca - 0xFFFFFE94u) / 12].tcor = v; tmu_update(m); return;
    case 0xFFFFFE98u: case 0xFFFFFEA4u: case 0xFFFFFEB0u:
        tmu_update(m); m->tmu[(ca - 0xFFFFFE98u) / 12].tcnt = v; tmu_update(m); return;
    case 0xFFFFFE9Cu: case 0xFFFFFEA8u: case 0xFFFFFEB4u: {
        int ch = (int)((ca - 0xFFFFFE9Cu) / 12);
        tmu_update(m);
        m->tmu[ch].tcr = (uint16_t)((v & 0x3F) | (m->tmu[ch].tcr & v & 0x100));   /* UNF: only cleared */
        m->tmu[ch].base = m->cycles;
        tmu_update(m); return;
    }
    case 0xA400002Cu: case 0xA400003Cu: case 0xA400004Cu: case 0xA400005Cu:     /* DMA CHCR: TE (bit 1) can only be cleared */
        store_put(m, ca, size, (v & ~2u) | (store_get(m, ca, size) & v & 2));
        m->check_irq = 1; return;
    case 0xA4000090u:                               /* ADCSR: ADF (bit 7) can only be cleared, ADST (bit 5) starts a scan */
        m->reg_a4[0x90] = (uint8_t)((v & 0x7F) | (m->reg_a4[0x90] & v & 0x80));
        if (!(v & 0x20)) m->adc_at = 0;
        else if (!m->adc_at && !(m->reg_a4[0x90] & 0x80))
            m->adc_at = m->cycles + (uint64_t)ADC_SCAN_PCLK * m->cycles_per_pclk;
        tmu_update(m); return;
    /* The FPGA's port to the MOST transceiver (OS8104), registers 4 bytes apart from 0xB8200080:
       3 data, 4 count, 5/6 address, 9 control (bit 4 starts and clears itself, bit 5 write, bit 6 end), 22 status. */
    case 0xB82000A4u:
        if (v & 0x10) m->most.ptr = (store_get(m, 0xB8200094u, 2) << 8 | (store_get(m, 0xB8200098u, 2) & 0xFF)) & 0x3FF;
        if (v & 0x40) store_put(m, 0xB82000D8u, 2, store_get(m, 0xB82000D8u, 2) | 4);
        store_put(m, ca, size, v & ~0x10u); return;
    case 0xB820008Cu: most_write(&m->most, (uint8_t)v); most_line(m); return;
    case 0xB8000004u: if (v & 0x02) { m->most_latch = 0; m->check_irq = 1; } break;    /* FPGA interrupt acknowledge */
    case 0xB82000D8u: store_put(m, ca, size, store_get(m, ca, size) & ~v); return;      /* written ones clear */
    default: break;
    }
    store_put(m, ca, size, v);
    switch (ca) {
    case 0xFFFFFE84u: case 0xA4000144u: case 0xA4000154u: serial_irqs(m); break;
    case 0xFFFFFEE2u: case 0xFFFFFEE4u: case 0xA4000016u: case 0xA4000018u: case 0xA400001Au: case 0xB8000000u:
    case 0xA4000060u:
        m->check_irq = 1; break;
    default: break;
    }
}

/* ---------------------------------------------------------------- memory */

#define IS_RAM(a) ((((a) & 0x1C000000u) == 0x0C000000u) && (a) < 0xE0000000u)

static inline uint32_t rd8(Machine *m, uint32_t a)
{
    if (IS_RAM(a)) return m->ram[a & (RAM_SIZE - 1)];
    return io_read(m, a, 1);
}

static inline uint32_t rd16(Machine *m, uint32_t a)
{
    if (a & 1) fatal(m, "unaligned 16-bit read at %08x, pc %08x", a, m->pc);
    if (IS_RAM(a)) { const uint8_t *p = m->ram + (a & (RAM_SIZE - 1)); return (uint32_t)(p[0] << 8 | p[1]); }
    return io_read(m, a, 2);
}

static inline uint32_t rd32(Machine *m, uint32_t a)
{
    if (a & 3) fatal(m, "unaligned 32-bit read at %08x, pc %08x", a, m->pc);
    if (IS_RAM(a)) {
        uint32_t v;
        memcpy(&v, m->ram + (a & (RAM_SIZE - 1)), 4);
        return __builtin_bswap32(v);
    }
    return io_read(m, a, 4);
}

static inline void wr8(Machine *m, uint32_t a, uint32_t v)
{
    if (IS_RAM(a)) m->ram[a & (RAM_SIZE - 1)] = (uint8_t)v;
    else io_write(m, a, 1, v & 0xFF);
}

static inline void wr16(Machine *m, uint32_t a, uint32_t v)
{
    if (a & 1) fatal(m, "unaligned 16-bit write at %08x, pc %08x", a, m->pc);
    if (IS_RAM(a)) { uint8_t *p = m->ram + (a & (RAM_SIZE - 1)); p[0] = (uint8_t)(v >> 8); p[1] = (uint8_t)v; }
    else io_write(m, a, 2, v & 0xFFFF);
}

static inline void wr32(Machine *m, uint32_t a, uint32_t v)
{
    if (a & 3) fatal(m, "unaligned 32-bit write at %08x, pc %08x", a, m->pc);
    if (IS_RAM(a)) { v = __builtin_bswap32(v); memcpy(m->ram + (a & (RAM_SIZE - 1)), &v, 4); }
    else io_write(m, a, 4, v);
}

static inline uint32_t fetch(Machine *m, uint32_t pc)
{
    if (IS_RAM(pc) && !(pc & 1)) { const uint8_t *p = m->ram + (pc & (RAM_SIZE - 1)); return (uint32_t)(p[0] << 8 | p[1]); }
    fatal(m, "execution outside RAM at %08x", pc);
    return 0;
}

/* ---------------------------------------------------------------- instructions */

#define SEXT8(x) ((uint32_t)(int32_t)(int8_t)(x))
#define SEXT16(x) ((uint32_t)(int32_t)(int16_t)(x))

static void exec_slot(Machine *m, uint32_t pc);

static inline void branch_note(Machine *m, uint32_t from, uint32_t to)
{
    m->ring_from[m->ring_pos % BRANCH_RING] = from;
    m->ring_to[m->ring_pos++ % BRANCH_RING] = to;
}

static void mac_l(Machine *m, uint32_t n, uint32_t mm)
{
    int64_t a = (int32_t)rd32(m, m->r[n]);
    m->r[n] += 4;
    int64_t b = (int32_t)rd32(m, m->r[mm]);
    m->r[mm] += 4;
    int64_t mac = (int64_t)((uint64_t)m->mach << 32 | m->macl);
    int64_t prod = a * b;
    if (!m->s) mac = (int64_t)((uint64_t)mac + (uint64_t)prod);
    else {
        const int64_t hi = 0x00007FFFFFFFFFFFLL, lo = -0x0000800000000000LL;
#ifdef __SIZEOF_INT128__
        __int128 sum = (__int128)mac + prod;
        mac = sum > hi ? hi : sum < lo ? lo : (int64_t)sum;
#else                                                   /* MSVC */
        if (prod > 0 && mac > INT64_MAX - prod) mac = hi;
        else if (prod < 0 && mac < INT64_MIN - prod) mac = lo;
        else { int64_t sum = mac + prod; mac = sum > hi ? hi : sum < lo ? lo : sum; }
#endif
    }
    m->mach = (uint32_t)((uint64_t)mac >> 32);
    m->macl = (uint32_t)mac;
}

static void mac_w(Machine *m, uint32_t n, uint32_t mm)
{
    int32_t a = (int16_t)rd16(m, m->r[n]);
    m->r[n] += 2;
    int32_t b = (int16_t)rd16(m, m->r[mm]);
    m->r[mm] += 2;
    int64_t prod = (int64_t)a * b;
    if (!m->s) {
        uint64_t mac = ((uint64_t)m->mach << 32 | m->macl) + (uint64_t)prod;
        m->mach = (uint32_t)(mac >> 32);
        m->macl = (uint32_t)mac;
    } else {
        int64_t sum = (int64_t)(int32_t)m->macl + prod;
        if (sum > 0x7FFFFFFFLL) { m->macl = 0x7FFFFFFFu; m->mach |= 1; }
        else if (sum < -0x80000000LL) { m->macl = 0x80000000u; m->mach |= 1; }
        else m->macl = (uint32_t)sum;
    }
}

static inline void div1(Machine *m, uint32_t n, uint32_t mm)
{
    uint32_t *r = m->r, old_q = m->q, tmp0, tmp1, tmp2 = r[mm];
    m->q = r[n] >> 31;
    r[n] = r[n] << 1 | m->t;
    tmp0 = r[n];
    if (old_q == m->m) { r[n] -= tmp2; tmp1 = r[n] > tmp0; }
    else { r[n] += tmp2; tmp1 = r[n] < tmp0; }
    /* Q becomes: (borrow/carry) xor (the bit shifted out) xor M */
    m->q = tmp1 ^ m->q ^ m->m;
    m->t = m->q == m->m;
}

#define ILLEGAL() fatal(m, "illegal instruction %04x at %08x%s", op, pc, slot ? " (delay slot)" : "")
#define DELAYED(expr) do { uint32_t tgt_ = (expr); if (slot) ILLEGAL(); exec_slot(m, pc + 2); \
                           branch_note(m, pc, tgt_); m->pc = tgt_; return; } while (0)

static inline void exec(Machine *m, uint32_t pc, uint32_t op, const int slot)
{
    uint32_t *r = m->r;
    const uint32_t n = (op >> 8) & 15, mm = (op >> 4) & 15;
    uint32_t a, v;

    m->pc = pc + 2;
    switch (op >> 12) {
    case 0x0:
        switch (op & 15) {
        case 0x2:
            switch (mm) {
            case 0: r[n] = get_sr(m); return;
            case 1: r[n] = m->gbr; return;
            case 2: r[n] = m->vbr; return;
            case 3: r[n] = m->ssr; return;
            case 4: r[n] = m->spc; return;
            default: if (mm >= 8) { r[n] = m->rbank[mm - 8]; return; } ILLEGAL();
            }
            return;
        case 0x3:
            if (mm == 0) { m->pr = pc + 4; DELAYED(pc + 4 + r[n]); }        /* BSRF */
            if (mm == 2) DELAYED(pc + 4 + r[n]);                           /* BRAF */
            if (mm == 8) return;                                           /* PREF */
            ILLEGAL(); return;
        case 0x4: wr8(m, r[n] + r[0], r[mm]); return;
        case 0x5: wr16(m, r[n] + r[0], r[mm]); return;
        case 0x6: wr32(m, r[n] + r[0], r[mm]); return;
        case 0x7: m->macl = r[n] * r[mm]; return;
        case 0x8:
            switch (op) {
            case 0x0008: m->t = 0; return;
            case 0x0018: m->t = 1; return;
            case 0x0028: m->mach = m->macl = 0; return;
            case 0x0038: return;                                           /* LDTLB: no MMU */
            case 0x0048: m->s = 0; return;
            case 0x0058: m->s = 1; return;
            default: ILLEGAL();
            }
            return;
        case 0x9:
            if (op == 0x0009) return;
            if (op == 0x0019) { m->m = m->q = m->t = 0; return; }
            if (mm == 2) { r[n] = m->t; return; }
            ILLEGAL(); return;
        case 0xA:
            if (mm == 0) { r[n] = m->mach; return; }
            if (mm == 1) { r[n] = m->macl; return; }
            if (mm == 2) { r[n] = m->pr; return; }
            ILLEGAL(); return;
        case 0xB:
            if (op == 0x000B) DELAYED(m->pr);                              /* RTS */
            if (op == 0x001B) { m->sleeping = 1; m->check_irq = 1; return; }
            if (op == 0x002B) {                                            /* RTE */
                uint32_t tgt = m->spc;
                if (slot) ILLEGAL();
                set_sr(m, m->ssr);
                exec_slot(m, pc + 2);
                branch_note(m, pc, tgt);
                m->pc = tgt;
                return;
            }
            ILLEGAL(); return;
        case 0xC: r[n] = SEXT8(rd8(m, r[mm] + r[0])); return;
        case 0xD: r[n] = SEXT16(rd16(m, r[mm] + r[0])); return;
        case 0xE: r[n] = rd32(m, r[mm] + r[0]); return;
        case 0xF: mac_l(m, n, mm); return;
        default: ILLEGAL(); return;
        }
    case 0x1: wr32(m, r[n] + (op & 15) * 4, r[mm]); return;
    case 0x2:
        switch (op & 15) {
        case 0x0: wr8(m, r[n], r[mm]); return;
        case 0x1: wr16(m, r[n], r[mm]); return;
        case 0x2: wr32(m, r[n], r[mm]); return;
        case 0x4: v = r[mm]; a = r[n] - 1; wr8(m, a, v); r[n] = a; return;
        case 0x5: v = r[mm]; a = r[n] - 2; wr16(m, a, v); r[n] = a; return;
        case 0x6: v = r[mm]; a = r[n] - 4; wr32(m, a, v); r[n] = a; return;
        case 0x7: m->q = r[n] >> 31; m->m = r[mm] >> 31; m->t = m->q ^ m->m; return;
        case 0x8: m->t = (r[n] & r[mm]) == 0; return;
        case 0x9: r[n] &= r[mm]; return;
        case 0xA: r[n] ^= r[mm]; return;
        case 0xB: r[n] |= r[mm]; return;
        case 0xC: v = r[n] ^ r[mm];
            m->t = !(v & 0xFF000000u) || !(v & 0x00FF0000u) || !(v & 0x0000FF00u) || !(v & 0x000000FFu); return;
        case 0xD: r[n] = r[mm] << 16 | r[n] >> 16; return;
        case 0xE: m->macl = (r[n] & 0xFFFF) * (r[mm] & 0xFFFF); return;
        case 0xF: m->macl = (uint32_t)((int32_t)(int16_t)r[n] * (int32_t)(int16_t)r[mm]); return;
        default: ILLEGAL(); return;
        }
    case 0x3:
        switch (op & 15) {
        case 0x0: m->t = r[n] == r[mm]; return;
        case 0x2: m->t = r[n] >= r[mm]; return;
        case 0x3: m->t = (int32_t)r[n] >= (int32_t)r[mm]; return;
        case 0x4: div1(m, n, mm); return;
        case 0x5: { uint64_t p = (uint64_t)r[n] * r[mm]; m->mach = (uint32_t)(p >> 32); m->macl = (uint32_t)p; return; }
        case 0x6: m->t = r[n] > r[mm]; return;
        case 0x7: m->t = (int32_t)r[n] > (int32_t)r[mm]; return;
        case 0x8: r[n] -= r[mm]; return;
        case 0xA: { uint32_t t1 = r[n] - r[mm], t0 = r[n]; r[n] = t1 - m->t; m->t = (t0 < t1) || (t1 < r[n]); return; }
        case 0xB: { uint32_t res = r[n] - r[mm];
                    m->t = ((r[n] ^ r[mm]) & (r[n] ^ res)) >> 31; r[n] = res; return; }
        case 0xC: r[n] += r[mm]; return;
        case 0xD: { int64_t p = (int64_t)(int32_t)r[n] * (int32_t)r[mm];
                    m->mach = (uint32_t)((uint64_t)p >> 32); m->macl = (uint32_t)p; return; }
        case 0xE: { uint32_t t1 = r[n] + r[mm], t0 = r[n]; r[n] = t1 + m->t; m->t = (t0 > t1) || (t1 > r[n]); return; }
        case 0xF: { uint32_t res = r[n] + r[mm];
                    m->t = (~(r[n] ^ r[mm]) & (r[n] ^ res)) >> 31; r[n] = res; return; }
        default: ILLEGAL(); return;
        }
    case 0x4:
        switch (op & 0xFF) {
        case 0x00: m->t = r[n] >> 31; r[n] <<= 1; return;                  /* SHLL */
        case 0x10: r[n]--; m->t = r[n] == 0; return;                       /* DT */
        case 0x20: m->t = r[n] >> 31; r[n] <<= 1; return;                  /* SHAL */
        case 0x01: m->t = r[n] & 1; r[n] >>= 1; return;                    /* SHLR */
        case 0x11: m->t = (int32_t)r[n] >= 0; return;                      /* CMP/PZ */
        case 0x21: m->t = r[n] & 1; r[n] = (uint32_t)((int32_t)r[n] >> 1); return;   /* SHAR */
        case 0x02: v = m->mach; goto push;
        case 0x12: v = m->macl; goto push;
        case 0x22: v = m->pr; goto push;
        case 0x03: v = get_sr(m); goto push;
        case 0x13: v = m->gbr; goto push;
        case 0x23: v = m->vbr; goto push;
        case 0x33: v = m->ssr; goto push;
        case 0x43: v = m->spc; goto push;
        case 0x04: m->t = r[n] >> 31; r[n] = r[n] << 1 | m->t; return;      /* ROTL */
        case 0x24: v = r[n] >> 31; r[n] = r[n] << 1 | m->t; m->t = v; return;          /* ROTCL */
        case 0x05: m->t = r[n] & 1; r[n] = r[n] >> 1 | m->t << 31; return; /* ROTR */
        case 0x15: m->t = (int32_t)r[n] > 0; return;                       /* CMP/PL */
        case 0x25: v = r[n] & 1; r[n] = r[n] >> 1 | m->t << 31; m->t = v; return;      /* ROTCR */
        case 0x06: m->mach = rd32(m, r[n]); r[n] += 4; return;
        case 0x16: m->macl = rd32(m, r[n]); r[n] += 4; return;
        case 0x26: m->pr = rd32(m, r[n]); r[n] += 4; return;
        case 0x07: if (slot) ILLEGAL(); v = rd32(m, r[n]); r[n] += 4; set_sr(m, v); return;
        case 0x17: m->gbr = rd32(m, r[n]); r[n] += 4; return;
        case 0x27: m->vbr = rd32(m, r[n]); r[n] += 4; return;
        case 0x37: m->ssr = rd32(m, r[n]); r[n] += 4; return;
        case 0x47: m->spc = rd32(m, r[n]); r[n] += 4; return;
        case 0x08: r[n] <<= 2; return;
        case 0x18: r[n] <<= 8; return;
        case 0x28: r[n] <<= 16; return;
        case 0x09: r[n] >>= 2; return;
        case 0x19: r[n] >>= 8; return;
        case 0x29: r[n] >>= 16; return;
        case 0x0A: m->mach = r[n]; return;
        case 0x1A: m->macl = r[n]; return;
        case 0x2A: m->pr = r[n]; return;
        case 0x0B: m->pr = pc + 4; DELAYED(r[n]);                          /* JSR */
        case 0x1B: v = rd8(m, r[n]); m->t = v == 0; wr8(m, r[n], v | 0x80); return;    /* TAS.B */
        case 0x2B: DELAYED(r[n]);                                          /* JMP */
        case 0x0E: if (slot) ILLEGAL(); set_sr(m, r[n]); return;
        case 0x1E: m->gbr = r[n]; return;
        case 0x2E:
#ifndef SH3EMU_LIB                                  /* the software moves its vectors once at the start and once to restart */
            if (m->vbr != r[n]) printf("[cpu] vbr %08x -> %08x  pc %08x  after %llu instructions\n", m->vbr, r[n], m->pc, (unsigned long long)(m->cycles - m->idle_cycles));
#endif
            m->vbr = r[n]; return;
        case 0x3E: m->ssr = r[n]; return;
        case 0x4E: m->spc = r[n]; return;
        default: break;
        }
        switch (op & 15) {
        case 0x3: if (mm >= 8) { v = m->rbank[mm - 8]; goto push; } ILLEGAL(); return;
        case 0x7: if (mm >= 8) { m->rbank[mm - 8] = rd32(m, r[n]); r[n] += 4; return; } ILLEGAL(); return;
        case 0xE: if (mm >= 8) { m->rbank[mm - 8] = r[n]; return; } ILLEGAL(); return;
        case 0xC:                                                          /* SHAD */
            if (!(r[mm] & 0x80000000u)) r[n] <<= (r[mm] & 31);
            else if (!(r[mm] & 31)) r[n] = (r[n] & 0x80000000u) ? 0xFFFFFFFFu : 0;
            else r[n] = (uint32_t)((int32_t)r[n] >> ((~r[mm] & 31) + 1));
            return;
        case 0xD:                                                          /* SHLD */
            if (!(r[mm] & 0x80000000u)) r[n] <<= (r[mm] & 31);
            else if (!(r[mm] & 31)) r[n] = 0;
            else r[n] >>= ((~r[mm] & 31) + 1);
            return;
        case 0xF: mac_w(m, n, mm); return;
        default: ILLEGAL(); return;
        }
    push:
        a = r[n] - 4; wr32(m, a, v); r[n] = a; return;
    case 0x5: r[n] = rd32(m, r[mm] + (op & 15) * 4); return;
    case 0x6:
        switch (op & 15) {
        case 0x0: r[n] = SEXT8(rd8(m, r[mm])); return;
        case 0x1: r[n] = SEXT16(rd16(m, r[mm])); return;
        case 0x2: r[n] = rd32(m, r[mm]); return;
        case 0x3: r[n] = r[mm]; return;
        case 0x4: v = SEXT8(rd8(m, r[mm])); if (n != mm) r[mm] += 1; r[n] = v; return;
        case 0x5: v = SEXT16(rd16(m, r[mm])); if (n != mm) r[mm] += 2; r[n] = v; return;
        case 0x6: v = rd32(m, r[mm]); if (n != mm) r[mm] += 4; r[n] = v; return;
        case 0x7: r[n] = ~r[mm]; return;
        case 0x8: r[n] = (r[mm] & 0xFFFF0000u) | ((r[mm] & 0xFF) << 8) | ((r[mm] >> 8) & 0xFF); return;
        case 0x9: r[n] = r[mm] << 16 | r[mm] >> 16; return;
        case 0xA: { uint32_t tmp = 0 - r[mm]; r[n] = tmp - m->t; m->t = (0 < tmp) || (tmp < r[n]); return; }
        case 0xB: r[n] = 0 - r[mm]; return;
        case 0xC: r[n] = r[mm] & 0xFF; return;
        case 0xD: r[n] = r[mm] & 0xFFFF; return;
        case 0xE: r[n] = SEXT8(r[mm]); return;
        default: r[n] = SEXT16(r[mm]); return;
        }
    case 0x7: r[n] += SEXT8(op); return;
    case 0x8:
        switch (n) {
        case 0x0: wr8(m, r[mm] + (op & 15), r[0]); return;
        case 0x1: wr16(m, r[mm] + (op & 15) * 2, r[0]); return;
        case 0x4: r[0] = SEXT8(rd8(m, r[mm] + (op & 15))); return;
        case 0x5: r[0] = SEXT16(rd16(m, r[mm] + (op & 15) * 2)); return;
        case 0x8: m->t = r[0] == SEXT8(op); return;
        case 0x9: if (slot) ILLEGAL(); if (m->t) { a = pc + 4 + SEXT8(op) * 2; branch_note(m, pc, a); m->pc = a; } return;
        case 0xB: if (slot) ILLEGAL(); if (!m->t) { a = pc + 4 + SEXT8(op) * 2; branch_note(m, pc, a); m->pc = a; } return;
        case 0xD: case 0xF: {
            int take = n == 0xD ? m->t != 0 : m->t == 0;
            if (slot) ILLEGAL();
            exec_slot(m, pc + 2);
            if (take) { a = pc + 4 + SEXT8(op) * 2; branch_note(m, pc, a); m->pc = a; }
            else m->pc = pc + 4;
            return;
        }
        default: ILLEGAL(); return;
        }
    case 0x9: r[n] = SEXT16(rd16(m, pc + 4 + (op & 0xFF) * 2)); return;
    case 0xA: DELAYED(pc + 4 + (uint32_t)(((int32_t)(op << 20)) >> 19));
    case 0xB: m->pr = pc + 4; DELAYED(pc + 4 + (uint32_t)(((int32_t)(op << 20)) >> 19));
    case 0xC:
        switch (n) {
        case 0x0: wr8(m, m->gbr + (op & 0xFF), r[0]); return;
        case 0x1: wr16(m, m->gbr + (op & 0xFF) * 2, r[0]); return;
        case 0x2: wr32(m, m->gbr + (op & 0xFF) * 4, r[0]); return;
        case 0x3:
            if (slot) ILLEGAL();
            be_put(m->reg_ff + 0x3D0, 4, (op & 0xFF) << 2);                /* TRA */
            be_put(m->reg_ff + 0x3D4, 4, 0x160);                           /* EXPEVT */
            exception(m, 0x100, pc + 2);
            return;
        case 0x4: r[0] = SEXT8(rd8(m, m->gbr + (op & 0xFF))); return;
        case 0x5: r[0] = SEXT16(rd16(m, m->gbr + (op & 0xFF) * 2)); return;
        case 0x6: r[0] = rd32(m, m->gbr + (op & 0xFF) * 4); return;
        case 0x7: r[0] = (pc & ~3u) + 4 + (op & 0xFF) * 4; return;
        case 0x8: m->t = (r[0] & op & 0xFF) == 0; return;
        case 0x9: r[0] &= op & 0xFF; return;
        case 0xA: r[0] ^= op & 0xFF; return;
        case 0xB: r[0] |= op & 0xFF; return;
        case 0xC: m->t = (rd8(m, m->gbr + r[0]) & op & 0xFF) == 0; return;
        case 0xD: a = m->gbr + r[0]; wr8(m, a, rd8(m, a) & op & 0xFF); return;
        case 0xE: a = m->gbr + r[0]; wr8(m, a, rd8(m, a) ^ (op & 0xFF)); return;
        default: a = m->gbr + r[0]; wr8(m, a, rd8(m, a) | (op & 0xFF)); return;
        }
    case 0xD: r[n] = rd32(m, (pc & ~3u) + 4 + (op & 0xFF) * 4); return;
    case 0xE: r[n] = SEXT8(op); return;
    default: ILLEGAL(); return;
    }
}

static void exec_slot(Machine *m, uint32_t pc)
{
    exec(m, pc, fetch(m, pc), 1);
}

/* ---------------------------------------------------------------- DMA controller */

/* Four channels at 0xA4000020, 16 bytes each (SAR, DAR, DMATCR, CHCR), and DMAOR at 0xA4000060. A transfer
   runs at once and as far as its source has data: the software reads the DVD drive with channel 1, from the
   FPGA's data register into memory, on the FPGA's request. */
static void dmac_run(Machine *m)
{
    if ((be_get(m->reg_a4 + 0x60, 2) & 7) != 1) return;         /* DMAOR: DME set, no NMIF, no AE */
    for (int ch = 0; ch < 4; ch++) {
        uint8_t *r = m->reg_a4 + 0x20 + 0x10 * ch;
        uint32_t chcr = be_get(r + 12, 4);
        if ((chcr & 3) == 1) {                                  /* DE set, TE clear */
            uint32_t sar = be_get(r, 4), dar = be_get(r + 4, 4), count = be_get(r + 8, 4) & 0xFFFFFF;
            int size = ((chcr >> 3) & 3) == 0 ? 1 : ((chcr >> 3) & 3) == 1 ? 2 : 4;
            int sm = (chcr >> 12) & 3, dm = (chcr >> 14) & 3;
            int from_dvd = (sar & 0x1FFFFFFFu) == 0x183000C0u;
            if (!count) count = 0x1000000;
            while (count && (!from_dvd || ata_data_waits(&m->ata))) {
                uint32_t v = size == 1 ? rd8(m, sar) : size == 2 ? rd16(m, sar) : rd32(m, sar);
                if (size == 1) wr8(m, dar, v); else if (size == 2) wr16(m, dar, v); else wr32(m, dar, v);
                if (sm == 1) sar += (uint32_t)size; else if (sm == 2) sar -= (uint32_t)size;
                if (dm == 1) dar += (uint32_t)size; else if (dm == 2) dar -= (uint32_t)size;
                count--;
                m->dma_units++;
            }
            be_put(r, 4, sar); be_put(r + 4, 4, dar); be_put(r + 8, 4, count);
            if (!count) { chcr |= 2; be_put(r + 12, 4, chcr); }         /* TE */
        }
        irq_set(m, IRQ_DMAC0 + ch, (chcr & 6) == 6);            /* TE and IE */
    }
}

/* ---------------------------------------------------------------- run */

int sh3_run(Machine *m, uint64_t max_instructions)
{
    int stop = setjmp(m->jb);
    if (stop) return stop;
    m->limit = m->cycles - m->idle_cycles + max_instructions;
    for (;;) {
        if (m->cycles >= m->next_event) tmu_update(m);
        if (m->check_irq) {
            m->check_irq = 0;
            dmac_run(m);
            irq_accept(m);
        }
        if (m->sleeping) {
            if (m->next_event == UINT64_MAX) { snprintf(m->fatal_msg, sizeof m->fatal_msg, "SLEEP with no timer running"); return STOP_DEADLOCK; }
            m->idle_cycles += m->next_event - m->cycles;
            m->cycles = m->next_event;
            m->check_irq = 1;
            if (m->cycles - m->idle_cycles >= m->limit) return STOP_LIMIT;
            continue;
        }
        uint32_t pc = m->pc;
        if (m->bpmap && IS_RAM(pc) && (m->bpmap[(pc & (RAM_SIZE - 1)) >> 4] >> ((pc >> 1) & 7) & 1)) {
            if (!m->bp_skip) { m->bp_skip = 1; return STOP_BREAK; }
            m->bp_skip = 0;
        }
        exec(m, pc, fetch(m, pc), 0);
        m->cycles++;
        if (m->cycles - m->idle_cycles >= m->limit) return STOP_LIMIT;
    }
}

Machine *sh3_new(void)
{
    Machine *m = calloc(1, sizeof *m);
    if (!m) return NULL;
    m->ram = calloc(1, RAM_SIZE);
    m->flash = malloc(FLASH_SIZE);
    if (!m->ram || !m->flash) return NULL;
    memset(m->flash, 0xFF, FLASH_SIZE);
    m->sr = SR_MD | SR_RB | SR_BL | SR_IMASK;       /* state after reset */
    m->next_event = UINT64_MAX;
    m->cycles_per_pclk = 1;             /* the software's microsecond delay gives up when an instruction takes much less */
    for (int i = 0; i < 8; i++) m->adc[i] = 0x200;
    ata_init(&m->ata);
    most_init(&m->most);
#ifdef SH3EMU_LIB
    m->ata.quiet = 1;
    m->most.quiet = 1;
#endif
    for (int ch = 0; ch < 3; ch++) { m->tmu[ch].tcor = m->tmu[ch].tcnt = 0xFFFFFFFFu; }
    return m;
}

void sh3_free(Machine *m);

/* A copy of a machine that runs on its own: what fork does for navbox.py --serve, where there is no fork. */
Machine *sh3_clone(const Machine *o)
{
    Machine *m = malloc(sizeof *m);
    if (!m) return NULL;
    memcpy(m, o, sizeof *m);
    m->ram = malloc(RAM_SIZE);
    m->flash = malloc(FLASH_SIZE);
    m->bpmap = o->bpmap ? malloc(RAM_SIZE / 16) : NULL;
    if (!m->ram || !m->flash || (o->bpmap && !m->bpmap)) { sh3_free(m); return NULL; }
    memcpy(m->ram, o->ram, RAM_SIZE);
    memcpy(m->flash, o->flash, FLASH_SIZE);
    if (o->bpmap) memcpy(m->bpmap, o->bpmap, RAM_SIZE / 16);
    return m;
}

void sh3_free(Machine *m)
{
    if (m) { free(m->ram); free(m->flash); free(m->bpmap); free(m); }
}

int sh3_load(Machine *m, uint32_t address, const uint8_t *data, uint32_t length)
{
    if (!IS_RAM(address) || (address & (RAM_SIZE - 1)) + (uint64_t)length > RAM_SIZE) return -1;
    memcpy(m->ram + (address & (RAM_SIZE - 1)), data, length);
    return 0;
}

int sh3_read(Machine *m, uint32_t address, uint8_t *out, uint32_t length)
{
    if (!IS_RAM(address) || (address & (RAM_SIZE - 1)) + (uint64_t)length > RAM_SIZE) return -1;
    memcpy(out, m->ram + (address & (RAM_SIZE - 1)), length);
    return 0;
}

/* 0-15 R0-R15, 16 PC, 17 PR, 18 SR, 19 GBR, 20 VBR, 21 MACH, 22 MACL, 23 SSR, 24 SPC, 32-39 the other bank */
uint32_t sh3_get(Machine *m, int reg)
{
    if (reg < 16) return m->r[reg];
    if (reg >= 32 && reg < 40) return m->rbank[reg - 32];
    switch (reg) {
    case 16: return m->pc; case 17: return m->pr; case 18: return get_sr(m); case 19: return m->gbr;
    case 20: return m->vbr; case 21: return m->mach; case 22: return m->macl; case 23: return m->ssr;
    case 24: return m->spc; default: return 0;
    }
}

void sh3_set(Machine *m, int reg, uint32_t v)
{
    if (reg < 16) { m->r[reg] = v; return; }
    if (reg >= 32 && reg < 40) { m->rbank[reg - 32] = v; return; }
    switch (reg) {
    case 16: m->pc = v; break; case 17: m->pr = v; break; case 18: set_sr(m, v); break; case 19: m->gbr = v; break;
    case 20: m->vbr = v; break; case 21: m->mach = v; break; case 22: m->macl = v; break; case 23: m->ssr = v; break;
    case 24: m->spc = v; break; default: break;
    }
}

void sh3_breakpoint(Machine *m, uint32_t address)
{
    if (!m->bpmap) m->bpmap = calloc(1, RAM_SIZE / 16);
    if (m->bpmap && IS_RAM(address)) m->bpmap[(address & (RAM_SIZE - 1)) >> 4] |= (uint8_t)(1u << ((address >> 1) & 7));
    m->bp_count++;
}

const char *sh3_message(Machine *m) { return m->fatal_msg; }
void sh3_console(Machine *m, void (*cb)(int channel, int c)) { m->putc_cb = cb; }
uint64_t sh3_interrupts(Machine *m, int source) { return source >= 0 && source < IRQ_COUNT ? m->irq_taken[source] : 0; }
uint64_t sh3_cycles(Machine *m) { return m->cycles - m->idle_cycles; }

/* For tests of the device models without a program: one register access as the CPU would make it. */
uint32_t sh3_device_read(Machine *m, uint32_t address, int size) { return io_read(m, address, size); }
void sh3_device_write(Machine *m, uint32_t address, int size, uint32_t value) { io_write(m, address, size, value); }
int sh3_dvd(Machine *m, const char *path, int quiet) { m->ata.quiet = quiet; return ata_open(&m->ata, path); }
void sh3_most_ring(Machine *m, int on) { m->most.ring = on; }
int sh3_most_receive(Machine *m, const uint8_t *message)                                                 /* 20 bytes */
{
    int r = most_receive(&m->most, message);
    most_line(m);
    return r;
}
int sh3_most_sent(Machine *m, uint8_t *out) { return most_take(&m->most, out); }                        /* 21 bytes */
uint32_t sh3_most_register(Machine *m, uint32_t reg) { return m->most.reg[reg & 0x3FF]; }
/* The serial output as whole lines, one per console channel, as the command line prints them. */
void sh3_console_lines(Machine *m, void (*cb)(const char *line)) { m->line_cb = cb; }
int sh3_flash_load(Machine *m, uint32_t offset, const uint8_t *data, uint32_t length)
{
    if ((uint64_t)offset + length > FLASH_SIZE) return -1;
    memcpy(m->flash + offset, data, length);
    return 0;
}

/* ---------------------------------------------------------------- command line */

#ifndef SH3EMU_LIB

static int io_cmp(const void *a, const void *b)
{
    const IoLog *x = a, *y = b;
    if (x->addr != y->addr) return x->addr < y->addr ? -1 : 1;
    return (int)x->write - (int)y->write;
}

static void report(Machine *m, int stop, int io_summary)
{
    static const char *why[] = {"?", "instruction limit", "breakpoint", "fatal", "deadlock"};
    for (int port = 0; port < 3; port++)
        for (int k = 0; k < CON_CHANNELS; k++) con_flush(m, port, k);
    printf("\n== stop: %s%s%s\n", why[stop], m->fatal_msg[0] ? ": " : "", m->fatal_msg);
    printf("simulated time %.3f s\n", (double)m->cycles / (PCLK_HZ * m->cycles_per_pclk));
    printf("instructions %llu, idle cycles %llu, exceptions+interrupts %llu, console bytes %llu\n",
           (unsigned long long)(m->cycles - m->idle_cycles), (unsigned long long)m->idle_cycles,
           (unsigned long long)m->exceptions, (unsigned long long)m->con_bytes);
    printf("pc %08x pr %08x sr %08x vbr %08x gbr %08x spc %08x ssr %08x\n", m->pc, m->pr, get_sr(m), m->vbr, m->gbr,
           m->spc, m->ssr);
    for (int i = 0; i < 16; i++) printf("r%-2d %08x%s", i, m->r[i], i % 8 == 7 ? "\n" : "  ");
    printf("flash: %u words programmed, %u erases\n", m->flash_programs, m->flash_erases);
    printf("MOST: ring %s, %llu control messages sent, %llu received\n", m->most.ring ? "on" : "off",
           (unsigned long long)m->most.sent, (unsigned long long)m->most.received);
    printf("DMA transfers: %llu units; DVD drive: %llu commands, %llu sectors read\n", (unsigned long long)m->dma_units,
           (unsigned long long)m->ata.commands, (unsigned long long)m->ata.sectors_read);
    printf("interrupts taken: FPGA (IRL) %llu ", (unsigned long long)m->irl_taken);
    for (int i = 0; i < IRQ_COUNT; i++) if (m->irq_taken[i]) printf(" %s %llu", IRQS[i].name, (unsigned long long)m->irq_taken[i]);
    printf("\ntimers: TSTR %02x", m->tstr);
    for (int ch = 0; ch < 3; ch++) printf("  ch%d TCOR %08x TCNT %08x TCR %04x", ch, m->tmu[ch].tcor, m->tmu[ch].tcnt, m->tmu[ch].tcr);
    printf("\nlast branches (oldest first; a trailing 1 on the source marks an exception):\n");
    for (unsigned i = 0; i < BRANCH_RING; i++) {
        unsigned k = (m->ring_pos + i) % BRANCH_RING;
        if (m->ring_from[k] || m->ring_to[k]) printf("  %08x -> %08x%s", m->ring_from[k], m->ring_to[k], i % 4 == 3 ? "\n" : "");
    }
    printf("\n");
    if (io_summary) {
        static IoLog sorted[IOLOG_MAX];
        int k = 0;
        for (int i = 0; i < IOLOG_MAX; i++) if (m->iolog[i].count) sorted[k++] = m->iolog[i];
        qsort(sorted, (size_t)k, sizeof sorted[0], io_cmp);
        printf("device accesses (%d kinds): address size r/w count first-pc first-value last-value\n", k);
        for (int i = 0; i < k; i++)
            printf("  %08x %2d %s %10llu  pc %08x  %8x %8x\n", sorted[i].addr, sorted[i].size * 8, sorted[i].write ? "w" : "r",
                   (unsigned long long)sorted[i].count, sorted[i].first_pc, sorted[i].first_value, sorted[i].last_value);
    }
}

int main(int argc, char **argv)
{
    const char *path = NULL;
    uint64_t max = 200000000ull;
    const char *flash_out = NULL;
    int io_summary = 1, tap_n = 0, dump_n = 0, patch_n = 0;
    uint32_t taps[8], dump_at[8], dump_len[8], patch_at[16], patch_word[16];
    Machine *m = sh3_new();
    if (!m) { fprintf(stderr, "out of memory\n"); return 2; }
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--max") && i + 1 < argc) max = strtoull(argv[++i], NULL, 0);
        else if (!strcmp(argv[i], "--bp") && i + 1 < argc) sh3_breakpoint(m, (uint32_t)strtoul(argv[++i], NULL, 16));
        else if (!strcmp(argv[i], "--reg") && i + 1 < argc) {
            int reg; unsigned value;
            if (sscanf(argv[++i], "r%d=%x", &reg, &value) == 2 && reg >= 0 && reg < 16) m->r[reg] = value;
        } else if (!strcmp(argv[i], "--io") && i + 1 < argc) {
            unsigned address, value;
            if (sscanf(argv[++i], "%x=%x", &address, &value) == 2 && m->ov_n < OVERRIDE_MAX) {
                m->ov_addr[m->ov_n] = address; m->ov_val[m->ov_n++] = value;
            }
        } else if (!strcmp(argv[i], "--pclk") && i + 1 < argc) m->cycles_per_pclk = (uint32_t)strtoul(argv[++i], NULL, 0);
        else if (!strcmp(argv[i], "--dvd") && i + 1 < argc) {
            if (ata_open(&m->ata, argv[++i])) { perror(argv[i]); return 2; }
        } else if (!strcmp(argv[i], "--dvd-quiet")) m->ata.quiet = 1;
        else if (!strcmp(argv[i], "--most-on")) m->most.ring = 1;
        else if (!strcmp(argv[i], "--trace") && i + 1 < argc) {
            unsigned lo, hi;
            if (sscanf(argv[++i], "%x-%x", &lo, &hi) == 2) { m->trace_lo = lo; m->trace_hi = hi; }
        } else if (!strcmp(argv[i], "--dump") && i + 1 < argc && dump_n < 8) {
            unsigned at, len;
            if (sscanf(argv[++i], "%x:%x", &at, &len) == 2) { dump_at[dump_n] = at; dump_len[dump_n++] = len; }
        } else if (!strcmp(argv[i], "--flash") && i + 1 < argc) {   /* ADDRESS=FILE: put a file into the flash */
            unsigned at; char *eq = strchr(argv[++i], '=');
            FILE *ff = eq ? fopen(eq + 1, "rb") : NULL;
            if (!ff || sscanf(argv[i], "%x", &at) != 1) { fprintf(stderr, "--flash ADDRESS=FILE: cannot read %s\n", argv[i]); return 2; }
            at &= FLASH_SIZE - 1;
            size_t got = fread(m->flash + at, 1, FLASH_SIZE - at, ff);
            fclose(ff);
            printf("flash %08x: %zu bytes from %s\n", 0xA0000000u + at, got, eq + 1);
        } else if (!strcmp(argv[i], "--flash-out") && i + 1 < argc) flash_out = argv[++i];
        else if (!strcmp(argv[i], "--patch") && i + 1 < argc && patch_n < 16) {
            unsigned at, word;
            if (sscanf(argv[++i], "%x=%x", &at, &word) == 2) { patch_at[patch_n] = at; patch_word[patch_n++] = word; }
        } else if (!strcmp(argv[i], "--adc") && i + 1 < argc) {
            int input; unsigned value;
            if (sscanf(argv[++i], "%d=%x", &input, &value) == 2 && input >= 0 && input < 8) m->adc[input] = (uint16_t)(value & 0x3FF);
        } else if (!strcmp(argv[i], "--tap") && i + 1 < argc && tap_n < 8) {
            taps[tap_n] = (uint32_t)strtoul(argv[++i], NULL, 16);
            sh3_breakpoint(m, taps[tap_n++]);
        }
        else if (!strcmp(argv[i], "--no-io-summary")) io_summary = 0;
        else if (!strcmp(argv[i], "-v")) m->verbose = 1;
        else if (argv[i][0] != '-') path = argv[i];
        else { fprintf(stderr, "unknown option %s\n", argv[i]); return 2; }
    }
    if (!path) {
        fprintf(stderr, "usage: sh3emu IMAGE.decoded.bin [--max N] [--dvd DISC.iso] [--flash ADDR=FILE] [--flash-out FILE] [--patch ADDR=WORD]\n"
                        "              [--bp ADDR] [--reg rN=HEX] [--io ADDR=HEX] [--adc INPUT=HEX] [--tap ADDR]\n"
                        "              [--trace LO-HI] [--dump ADDR:LENGTH] [--dvd-quiet] [--pclk N] [-v]\n");
        return 2;
    }
    FILE *f = fopen(path, "rb");
    if (!f) { perror(path); return 2; }
    static uint8_t head[16];
    if (fread(head, 1, 16, f) != 16 || memcmp(head, "\xe5VK0", 4)) { fprintf(stderr, "%s: not a decoded package (no E5VK0 header)\n", path); return 2; }
    uint32_t load = be_get(head + 8, 4), entry = be_get(head + 12, 4);
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fseek(f, 0, SEEK_SET);
    uint8_t *image = malloc((size_t)size);
    if (!image || fread(image, 1, (size_t)size, f) != (size_t)size || sh3_load(m, load, image, (uint32_t)size)) {
        fprintf(stderr, "%s: cannot load at %08x\n", path, load);
        return 2;
    }
    fclose(f);
    free(image);
    m->pc = entry;
    printf("loaded %ld bytes at %08x, entry %08x\n", size, load, entry);
    for (int i = 0; i < patch_n; i++) {             /* replace one instruction word of the loaded image */
        printf("patch %08x: %04x -> %04x\n", patch_at[i], rd16(m, patch_at[i]), patch_word[i] & 0xFFFF);
        wr16(m, patch_at[i], patch_word[i] & 0xFFFF);
    }
    int stop;
    uint64_t end = max;
    for (;;) {
        stop = sh3_run(m, end - sh3_cycles(m));
        if (stop != STOP_BREAK) break;
        int tapped = 0;
        for (int i = 0; i < tap_n; i++)
            if (taps[i] == m->pc) {                 /* a write(fd, buffer, length) style entry */
                uint32_t length = m->r[6] > 2000 ? 2000 : m->r[6];
                printf("[fd %d] ", (int)m->r[4]);
                for (uint32_t k = 0; k < length; k++) {
                    int c = (int)rd8(m, m->r[5] + k);
                    if (c == '\n') { if (k + 1 < length) printf("\n[fd %d] ", (int)m->r[4]); }
                    else if (c >= 32 && c < 127) putchar(c);
                    else if (c != '\r') printf("\\x%02x", c);
                }
                printf("\n");
                tapped = 1;
            }
        if (!tapped || sh3_cycles(m) >= end) break;
    }
    report(m, stop, io_summary);
    if (flash_out) {                                /* the first 4 MB: all the box has */
        FILE *ff = fopen(flash_out, "wb");
        if (!ff || fwrite(m->flash, 1, 0x400000, ff) != 0x400000) perror(flash_out);
        if (ff) fclose(ff);
    }
    for (int i = 0; i < dump_n; i++)                /* memory at the stop, 16 bytes a line */
        for (uint32_t k = 0; k < dump_len[i]; k++) {
            if (k % 16 == 0) printf("%s%08x ", k ? "\n" : "", dump_at[i] + k);
            printf(" %02x", rd8(m, dump_at[i] + k));
            if (k + 1 == dump_len[i]) printf("\n");
        }
    return stop == STOP_LIMIT ? 0 : 1;
}

#endif
