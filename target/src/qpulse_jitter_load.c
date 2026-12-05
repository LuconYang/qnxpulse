#include <errno.h>
#include <inttypes.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t g_stop = 0;

static void handle_sig(int sig) {
    (void)sig;
    g_stop = 1;
}

static void busy_wait_us(uint32_t us, uint64_t cps) {
    if (us == 0) {
        return;
    }
    uint64_t target = (cps / 1000000ULL) * (uint64_t)us;
    uint64_t start = ClockCycles();
    while (!g_stop && (ClockCycles() - start) < target) {
        __asm__ volatile("" ::: "memory");
    }
}

int main(int argc, char **argv) {
    int cpu = 1;
    int prio = 20;
    uint32_t busy_us = 1500;
    uint32_t sleep_us = 400;
    double duration_sec = 5.0;

    for (int i = 1; i < argc; ++i) {
        if (strncmp(argv[i], "--cpu=", 6) == 0) {
            cpu = atoi(argv[i] + 6);
        } else if (strncmp(argv[i], "--prio=", 7) == 0) {
            prio = atoi(argv[i] + 7);
        } else if (strncmp(argv[i], "--busy-us=", 10) == 0) {
            busy_us = (uint32_t)strtoul(argv[i] + 10, NULL, 10);
        } else if (strncmp(argv[i], "--sleep-us=", 11) == 0) {
            sleep_us = (uint32_t)strtoul(argv[i] + 11, NULL, 10);
        } else if (strncmp(argv[i], "--duration-sec=", 15) == 0) {
            duration_sec = atof(argv[i] + 15);
        } else if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
            fprintf(stderr,
                "Usage: %s [--cpu=1] [--prio=20] [--busy-us=1500] [--sleep-us=400] [--duration-sec=5]\n",
                argv[0]);
            return 0;
        }
    }

    if (duration_sec <= 0.0 || duration_sec > 120.0) {
        duration_sec = 10.0;
    }

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = handle_sig;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);

    pthread_setname_np(pthread_self(), "qp_ext_jitter");
    unsigned int num_cpu = _syspage_ptr->num_cpu;
    int target_cpu = (cpu >= 0 && (unsigned int)cpu < num_cpu) ? cpu : 0;
    uintptr_t mask = (uintptr_t)1U << target_cpu;
    (void)ThreadCtl(_NTO_TCTL_RUNMASK, (void *)mask);

    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    sp.sched_priority = prio;
    (void)SchedSet(0, 0, SCHED_FIFO, &sp);

    uint64_t cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    uint64_t t_start = ClockCycles();
    uint64_t max_cycles = (uint64_t)(duration_sec * (double)cps);
    uint64_t bursts = 0;

    while (!g_stop && (ClockCycles() - t_start) < max_cycles) {
        busy_wait_us(busy_us, cps);
        bursts++;
        if (sleep_us > 0 && !g_stop) {
            struct timespec ts = {sleep_us / 1000000U, (long)((sleep_us % 1000000U) * 1000U)};
            nanosleep(&ts, NULL);
        }
    }

    double elapsed_sec = (double)(ClockCycles() - t_start) / (double)cps;
    printf(
        "{\"tool\":\"qpulse_jitter_load\",\"pid\":%d,\"tid\":%d,\"pinned_cpu\":%d,"
        "\"prio\":%d,\"busy_us\":%u,\"sleep_us\":%u,\"bursts\":%" PRIu64 ",\"elapsed_sec\":%.3f}\n",
        (int)getpid(), gettid(), target_cpu, prio, busy_us, sleep_us, bursts, elapsed_sec);
    return 0;
}
