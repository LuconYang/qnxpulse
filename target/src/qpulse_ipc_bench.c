#include <errno.h>
#include <inttypes.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>
#include <sys/utsname.h>
#include <time.h>
#include <unistd.h>

typedef struct {
    uint32_t seq;
    uint32_t work_us;
} bench_req_t;

typedef struct {
    uint32_t seq;
    int32_t server_base_prio;
    int32_t server_cur_prio;
    uint32_t server_cpu;
    uint64_t service_cycles;
} bench_resp_t;

typedef struct {
    int chid;
    int iterations;
    int cpu;
    int prio;
    uint64_t cps;
    int min_cur_prio;
    int max_cur_prio;
    int base_prio_seen;
    int tid;
} server_ctx_t;

typedef struct {
    int cpu;
    int prio;
    uint32_t busy_us;
    uint32_t sleep_us;
    uint64_t cps;
    atomic_int stop_flag;
    uint64_t bursts;
    int tid;
} spinner_ctx_t;

static int cmp_u64(const void *a, const void *b) {
    uint64_t va = *(const uint64_t *)a;
    uint64_t vb = *(const uint64_t *)b;
    return (va > vb) - (va < vb);
}

static double cycles_to_us(uint64_t cycles, uint64_t cps) {
    return ((double)cycles * 1e6) / (double)cps;
}

static void busy_wait_us(uint32_t us, uint64_t cps) {
    if (us == 0) {
        return;
    }
    uint64_t target = (cps / 1000000ULL) * (uint64_t)us;
    uint64_t start = ClockCycles();
    while ((ClockCycles() - start) < target) {
        __asm__ volatile("" ::: "memory");
    }
}

static void sleep_us(uint32_t us) {
    if (us == 0) {
        return;
    }
    struct timespec ts;
    ts.tv_sec = us / 1000000U;
    ts.tv_nsec = (long)((us % 1000000U) * 1000U);
    nanosleep(&ts, NULL);
}

static int pin_thread_and_sched(int cpu, int prio, const char *name) {
    if (name && name[0] != '\0') {
        pthread_setname_np(pthread_self(), name);
    }
    unsigned int num_cpu = _syspage_ptr->num_cpu;
    int target_cpu = (cpu >= 0 && (unsigned int)cpu < num_cpu) ? cpu : 0;
    uintptr_t runmask = (uintptr_t)1U << target_cpu;
    if (ThreadCtl(_NTO_TCTL_RUNMASK, (void *)runmask) == -1) {
        fprintf(stderr, "warn: ThreadCtl RUNMASK cpu=%d failed: %s\n", target_cpu, strerror(errno));
    }
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    sp.sched_priority = prio;
    if (SchedSet(0, 0, SCHED_FIFO, &sp) == -1) {
        fprintf(stderr, "warn: SchedSet SCHED_FIFO prio=%d failed: %s\n", prio, strerror(errno));
        return -1;
    }
    return target_cpu;
}

static void *server_thread(void *arg) {
    server_ctx_t *ctx = (server_ctx_t *)arg;
    ctx->tid = gettid();
    pin_thread_and_sched(ctx->cpu, ctx->prio, "qp_srv_low");
    ctx->min_cur_prio = 999;
    ctx->max_cur_prio = -1;
    ctx->base_prio_seen = -1;

    bench_req_t req;
    bench_resp_t resp;
    for (int i = 0; i < ctx->iterations; ++i) {
        int rcvid = MsgReceive(ctx->chid, &req, sizeof(req), NULL);
        if (rcvid <= 0) {
            --i;
            continue;
        }
        uint64_t t0 = ClockCycles();
        struct sched_param sp;
        memset(&sp, 0, sizeof(sp));
        SchedGet(0, 0, &sp);

        if (ctx->base_prio_seen < 0) {
            ctx->base_prio_seen = ctx->prio;
        }
        if (sp.sched_curpriority < ctx->min_cur_prio) {
            ctx->min_cur_prio = sp.sched_curpriority;
        }
        if (sp.sched_curpriority > ctx->max_cur_prio) {
            ctx->max_cur_prio = sp.sched_curpriority;
        }

        busy_wait_us(req.work_us, ctx->cps);
        uint64_t svc_cycles = ClockCycles() - t0;

        resp.seq = req.seq;
        resp.server_base_prio = ctx->prio;
        resp.server_cur_prio = sp.sched_curpriority;
        resp.server_cpu = SchedGetCpuNum();
        resp.service_cycles = svc_cycles;
        MsgReply(rcvid, EOK, &resp, sizeof(resp));
    }
    return NULL;
}

static void *spinner_thread(void *arg) {
    spinner_ctx_t *ctx = (spinner_ctx_t *)arg;
    ctx->tid = gettid();
    pin_thread_and_sched(ctx->cpu, ctx->prio, "qp_spin_mid");
    while (!atomic_load_explicit(&ctx->stop_flag, memory_order_relaxed)) {
        busy_wait_us(ctx->busy_us, ctx->cps);
        ctx->bursts++;
        sleep_us(ctx->sleep_us);
    }
    return NULL;
}

static void print_usage(const char *prog) {
    fprintf(stderr,
        "Usage: %s [options]\n"
        "  --mode=inherit|fixed    QNX channel priority mode (default: inherit)\n"
        "  --iterations=N          Number of MsgSend/MsgReply cycles (default: 200)\n"
        "  --work-us=U             Server busy work per message in us (default: 150)\n"
        "  --period-us=P           Client inter-request sleep in us (default: 600)\n"
        "  --interference          Enable mid-priority CPU spinner on same core\n"
        "  --spinner-busy-us=B     Spinner busy burst in us (default: 1500)\n"
        "  --spinner-sleep-us=S    Spinner sleep gap in us (default: 400)\n"
        "  --cpu=C                 Target CPU core for affinity pinning (default: 1)\n"
        "  --prio-low=N            Server base priority (default: 12)\n"
        "  --prio-mid=N            Interference spinner priority (default: 20)\n"
        "  --prio-high=N           Real-time client priority (default: 30)\n"
        "  --deadline-us=D         Real-time latency deadline in us (default: 500)\n"
        "  --raw-samples           Include sample_us array in JSON output\n",
        prog);
}

int main(int argc, char **argv) {
    bool fixed_mode = false;
    bool interference = false;
    bool raw_samples = false;
    int iterations = 200;
    uint32_t work_us = 150;
    uint32_t period_us = 600;
    uint32_t spin_busy_us = 1500;
    uint32_t spin_sleep_us = 400;
    int cpu = 1;
    int prio_low = 12;
    int prio_mid = 20;
    int prio_high = 30;
    double deadline_us = 500.0;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
            print_usage(argv[0]);
            return 0;
        } else if (strcmp(argv[i], "--mode=fixed") == 0) {
            fixed_mode = true;
        } else if (strcmp(argv[i], "--mode=inherit") == 0) {
            fixed_mode = false;
        } else if (strcmp(argv[i], "--interference") == 0) {
            interference = true;
        } else if (strcmp(argv[i], "--raw-samples") == 0) {
            raw_samples = true;
        } else if (strncmp(argv[i], "--iterations=", 13) == 0) {
            iterations = atoi(argv[i] + 13);
        } else if (strncmp(argv[i], "--work-us=", 10) == 0) {
            work_us = (uint32_t)strtoul(argv[i] + 10, NULL, 10);
        } else if (strncmp(argv[i], "--period-us=", 12) == 0) {
            period_us = (uint32_t)strtoul(argv[i] + 12, NULL, 10);
        } else if (strncmp(argv[i], "--spinner-busy-us=", 18) == 0) {
            spin_busy_us = (uint32_t)strtoul(argv[i] + 18, NULL, 10);
        } else if (strncmp(argv[i], "--spinner-sleep-us=", 19) == 0) {
            spin_sleep_us = (uint32_t)strtoul(argv[i] + 19, NULL, 10);
        } else if (strncmp(argv[i], "--cpu=", 6) == 0) {
            cpu = atoi(argv[i] + 6);
        } else if (strncmp(argv[i], "--prio-low=", 11) == 0) {
            prio_low = atoi(argv[i] + 11);
        } else if (strncmp(argv[i], "--prio-mid=", 11) == 0) {
            prio_mid = atoi(argv[i] + 11);
        } else if (strncmp(argv[i], "--prio-high=", 12) == 0) {
            prio_high = atoi(argv[i] + 12);
        } else if (strncmp(argv[i], "--deadline-us=", 14) == 0) {
            deadline_us = atof(argv[i] + 14);
        } else {
            fprintf(stderr, "Unknown option: %s\n", argv[i]);
            print_usage(argv[0]);
            return 2;
        }
    }

    if (iterations < 1 || iterations > 100000) {
        fprintf(stderr, "Invalid iterations=%d (must be 1..100000)\n", iterations);
        return 2;
    }

    uint64_t cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    unsigned int ch_flags = fixed_mode ? _NTO_CHF_FIXED_PRIORITY : 0U;
    int chid = ChannelCreate(ch_flags);
    if (chid == -1) {
        fprintf(stderr, "ChannelCreate failed: %s\n", strerror(errno));
        return 1;
    }

    server_ctx_t sctx;
    memset(&sctx, 0, sizeof(sctx));
    sctx.chid = chid;
    sctx.iterations = iterations;
    sctx.cpu = cpu;
    sctx.prio = prio_low;
    sctx.cps = cps;

    pthread_t srv_th;
    if (pthread_create(&srv_th, NULL, server_thread, &sctx) != 0) {
        fprintf(stderr, "pthread_create(server) failed\n");
        ChannelDestroy(chid);
        return 1;
    }

    spinner_ctx_t spctx;
    memset(&spctx, 0, sizeof(spctx));
    pthread_t spin_th;
    bool spin_started = false;
    if (interference) {
        spctx.cpu = cpu;
        spctx.prio = prio_mid;
        spctx.busy_us = spin_busy_us;
        spctx.sleep_us = spin_sleep_us;
        spctx.cps = cps;
        atomic_init(&spctx.stop_flag, 0);
        if (pthread_create(&spin_th, NULL, spinner_thread, &spctx) == 0) {
            spin_started = true;
        }
    }

    int pinned_cpu = pin_thread_and_sched(cpu, prio_high, "qp_cli_high");
    sleep_us(20000); /* 20ms warmup so server & spinner are pinned and ready */

    int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) {
        fprintf(stderr, "ConnectAttach failed: %s\n", strerror(errno));
        if (spin_started) {
            atomic_store(&spctx.stop_flag, 1);
            pthread_join(spin_th, NULL);
        }
        ChannelDestroy(chid);
        return 1;
    }

    uint64_t *raw_cycles = (uint64_t *)calloc((size_t)iterations, sizeof(uint64_t));
    uint64_t *sorted_cycles = (uint64_t *)calloc((size_t)iterations, sizeof(uint64_t));
    if (!raw_cycles || !sorted_cycles) {
        fprintf(stderr, "calloc failed\n");
        free(raw_cycles);
        free(sorted_cycles);
        ConnectDetach(coid);
        ChannelDestroy(chid);
        return 1;
    }

    uint64_t sum_cycles = 0;
    int deadline_misses = 0;
    bench_req_t req;
    bench_resp_t resp;

    for (int i = 0; i < iterations; ++i) {
        req.seq = (uint32_t)i;
        req.work_us = work_us;
        uint64_t t0 = ClockCycles();
        if (MsgSend(coid, &req, sizeof(req), &resp, sizeof(resp)) == -1) {
            fprintf(stderr, "MsgSend failed at %d: %s\n", i, strerror(errno));
            break;
        }
        uint64_t dt = ClockCycles() - t0;
        raw_cycles[i] = dt;
        sorted_cycles[i] = dt;
        sum_cycles += dt;
        if (cycles_to_us(dt, cps) > deadline_us) {
            deadline_misses++;
        }
        sleep_us(period_us);
    }

    if (spin_started) {
        atomic_store(&spctx.stop_flag, 1);
        pthread_join(spin_th, NULL);
    }
    pthread_join(srv_th, NULL);
    ConnectDetach(coid);
    ChannelDestroy(chid);

    qsort(sorted_cycles, (size_t)iterations, sizeof(uint64_t), cmp_u64);

    struct utsname uts;
    memset(&uts, 0, sizeof(uts));
    uname(&uts);

    double min_us = cycles_to_us(sorted_cycles[0], cps);
    double p50_us = cycles_to_us(sorted_cycles[(size_t)(iterations * 0.50)], cps);
    double p95_us = cycles_to_us(sorted_cycles[(size_t)(iterations * 0.95)], cps);
    double p99_us = cycles_to_us(sorted_cycles[(size_t)(iterations * 0.99)], cps);
    double max_us = cycles_to_us(sorted_cycles[iterations - 1], cps);
    double mean_us = cycles_to_us(sum_cycles / (uint64_t)iterations, cps);
    double miss_pct = ((double)deadline_misses * 100.0) / (double)iterations;

    printf(
        "{\"tool\":\"qpulse_ipc_bench\",\"sysname\":\"%s\",\"release\":\"%s\",\"machine\":\"%s\","
        "\"pid\":%d,\"client_tid\":%d,\"server_tid\":%d,\"spinner_tid\":%d,"
        "\"mode\":\"%s\",\"channel_flags\":%u,\"interference\":%s,\"pinned_cpu\":%d,"
        "\"priorities\":{\"server_base\":%d,\"server_observed_min\":%d,\"server_observed_max\":%d,"
        "\"spinner_mid\":%d,\"client_high\":%d},"
        "\"config\":{\"iterations\":%d,\"work_us\":%u,\"period_us\":%u,"
        "\"spinner_busy_us\":%u,\"spinner_sleep_us\":%u,\"deadline_us\":%.1f},"
        "\"spinner_bursts\":%" PRIu64 ",\"cycles_per_sec\":%" PRIu64 ","
        "\"latency_us\":{\"min\":%.3f,\"p50\":%.3f,\"p95\":%.3f,\"p99\":%.3f,\"max\":%.3f,\"mean\":%.3f},"
        "\"deadline_misses\":%d,\"deadline_miss_rate_pct\":%.2f",
        uts.sysname, uts.release, uts.machine,
        (int)getpid(), gettid(), sctx.tid, spctx.tid,
        fixed_mode ? "fixed" : "inherit", ch_flags, interference ? "true" : "false", pinned_cpu,
        sctx.base_prio_seen, sctx.min_cur_prio, sctx.max_cur_prio,
        interference ? prio_mid : 0, prio_high,
        iterations, work_us, period_us, spin_busy_us, spin_sleep_us, deadline_us,
        spctx.bursts, cps,
        min_us, p50_us, p95_us, p99_us, max_us, mean_us,
        deadline_misses, miss_pct);

    if (raw_samples) {
        printf(",\"samples_us\":[");
        for (int i = 0; i < iterations; ++i) {
            printf("%s%.2f", i > 0 ? "," : "", cycles_to_us(raw_cycles[i], cps));
        }
        printf("]");
    }
    printf("}\n");

    free(raw_cycles);
    free(sorted_cycles);
    return 0;
}
