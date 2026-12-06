#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include <sys/resmgr.h>
#include <sys/slog2.h>
#include <sys/syspage.h>
#include <sys/utsname.h>
#include <time.h>
#include <unistd.h>

typedef struct {
    uint32_t seq;
    uint32_t work_us;
    int32_t server_base_prio;
    int32_t server_cur_prio;
    uint32_t server_cpu;
    uint32_t reserved;
    uint64_t service_ns;
    uint64_t total_requests;
} qpulse_ping_t;

#define DCMD_QPULSE_PING __DIOTF(_DCMD_MISC, 1, qpulse_ping_t)

typedef struct {
    char dev_path[128];
    bool fixed_priority;
    uint32_t default_work_us;
    int pinned_cpu;
    int base_prio;
    uint64_t cps;
    uint64_t start_cycles;
    uint64_t read_count;
    uint64_t devctl_count;
    uint64_t total_service_ns;
    int last_base_prio;
    int last_cur_prio;
    int min_cur_prio;
    int max_cur_prio;
} resmgr_state_t;

static resmgr_state_t g_state;
static slog2_buffer_t g_slog_buf = NULL;
static volatile sig_atomic_t g_stop = 0;

static void init_slog2(void) {
    slog2_buffer_set_config_t cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.buffer_set_name = "qpulse_resmgr";
    cfg.num_buffers = 1;
    cfg.verbosity_level = SLOG2_INFO;
    cfg.buffer_config[0].buffer_name = "telemetry";
    cfg.buffer_config[0].num_pages = 2;
    if (slog2_register(&cfg, &g_slog_buf, 0) != 0) {
        g_slog_buf = NULL;
    }
}

static void handle_signal(int sig) {
    (void)sig;
    g_stop = 1;
}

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

static int pin_and_sched(int cpu, int prio, const char *name) {
    if (name && name[0] != '\0') {
        pthread_setname_np(pthread_self(), name);
    }
    unsigned int num_cpu = _syspage_ptr->num_cpu;
    int target_cpu = (cpu >= 0 && (unsigned int)cpu < num_cpu) ? cpu : 0;
    uintptr_t mask = (uintptr_t)1U << target_cpu;
    (void)ThreadCtl(_NTO_TCTL_RUNMASK, (void *)mask);
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    sp.sched_priority = prio;
    (void)SchedSet(0, 0, SCHED_FIFO, &sp);
    return target_cpu;
}

static int io_read(resmgr_context_t *ctp, io_read_t *msg, iofunc_ocb_t *ocb) {
    int status = iofunc_read_verify(ctp, msg, ocb, NULL);
    if (status != EOK) {
        return status;
    }
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) {
        return ENOSYS;
    }

    char payload[512];
    double uptime_sec = (double)(ClockCycles() - g_state.start_cycles) / (double)g_state.cps;
    double avg_svc_us = g_state.devctl_count > 0
        ? ((double)g_state.total_service_ns / (double)g_state.devctl_count) / 1000.0
        : 0.0;

    int len = snprintf(
        payload, sizeof(payload),
        "{\"device\":\"%s\",\"pid\":%d,\"tid\":%d,\"channel_mode\":\"%s\","
        "\"pinned_cpu\":%d,\"base_prio\":%d,\"last_cur_prio\":%d,"
        "\"observed_cur_prio_min\":%d,\"observed_cur_prio_max\":%d,"
        "\"read_count\":%" PRIu64 ",\"devctl_count\":%" PRIu64 ","
        "\"avg_service_us\":%.3f,\"uptime_sec\":%.3f,\"cycles_per_sec\":%" PRIu64 "}\n",
        g_state.dev_path, (int)getpid(), gettid(),
        g_state.fixed_priority ? "fixed" : "inherit",
        g_state.pinned_cpu, g_state.base_prio, g_state.last_cur_prio,
        g_state.min_cur_prio == 999 ? g_state.base_prio : g_state.min_cur_prio,
        g_state.max_cur_prio < 0 ? g_state.base_prio : g_state.max_cur_prio,
        g_state.read_count + 1, g_state.devctl_count,
        avg_svc_us, uptime_sec, g_state.cps);

    if (len < 0) {
        return EIO;
    }
    if ((size_t)len >= sizeof(payload)) {
        len = (int)sizeof(payload) - 1;
    }

    if (ocb->offset >= len) {
        _IO_SET_READ_NBYTES(ctp, 0);
        return _RESMGR_NPARTS(0);
    }

    size_t remaining = (size_t)(len - ocb->offset);
    size_t nbytes = msg->i.nbytes < remaining ? (size_t)msg->i.nbytes : remaining;
    if (ocb->offset == 0) {
        g_state.read_count++;
    }

    resmgr_msgwrite(ctp, payload + ocb->offset, nbytes, 0);
    ocb->offset += (off_t)nbytes;
    _IO_SET_READ_NBYTES(ctp, (int)nbytes);
    return _RESMGR_NPARTS(0);
}

static int io_devctl(resmgr_context_t *ctp, io_devctl_t *msg, iofunc_ocb_t *ocb) {
    int status = iofunc_devctl_default(ctp, msg, ocb);
    if (status != _RESMGR_DEFAULT) {
        return status;
    }

    if (msg->i.dcmd != DCMD_QPULSE_PING) {
        return ENOSYS;
    }
    if (msg->i.nbytes < sizeof(qpulse_ping_t)) {
        return EINVAL;
    }

    uint64_t t0 = ClockCycles();
    qpulse_ping_t *ping = (qpulse_ping_t *)_DEVCTL_DATA(msg->i);

    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    SchedGet(0, 0, &sp);

    uint32_t work = ping->work_us > 0 ? ping->work_us : g_state.default_work_us;
    busy_wait_us(work, g_state.cps);

    uint64_t svc_cycles = ClockCycles() - t0;
    uint64_t svc_ns = (uint64_t)(((double)svc_cycles * 1e9) / (double)g_state.cps);

    g_state.devctl_count++;
    g_state.total_service_ns += svc_ns;
    g_state.last_base_prio = g_state.base_prio;
    g_state.last_cur_prio = sp.sched_curpriority;
    if (g_state.devctl_count == 1 && g_state.fixed_priority && g_slog_buf != NULL) {
        slog2c(
            g_slog_buf, 201, SLOG2_ERROR,
            "ERROR: /dev/qpulse running with _NTO_CHF_FIXED_PRIORITY (priority inheritance disabled)");
    }
    if (sp.sched_curpriority < g_state.min_cur_prio) {
        g_state.min_cur_prio = sp.sched_curpriority;
    }
    if (sp.sched_curpriority > g_state.max_cur_prio) {
        g_state.max_cur_prio = sp.sched_curpriority;
    }

    ping->server_base_prio = g_state.base_prio;
    ping->server_cur_prio = sp.sched_curpriority;
    ping->server_cpu = SchedGetCpuNum();
    ping->service_ns = svc_ns;
    ping->total_requests = g_state.devctl_count;

    memset(&msg->o, 0, sizeof(msg->o));
    msg->o.nbytes = sizeof(qpulse_ping_t);
    msg->o.ret_val = EOK;
    return _RESMGR_PTR(ctp, &msg->o, sizeof(msg->o) + sizeof(qpulse_ping_t));
}

static int run_client_bench(const char *dev_path, int iterations, uint32_t work_us,
                            uint32_t period_us, int cpu, int prio, double deadline_us) {
    uint64_t cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    int pinned_cpu = pin_and_sched(cpu, prio, "qp_rm_cli");

    int fd = open(dev_path, O_RDWR);
    if (fd == -1) {
        fprintf(stderr, "open(%s) failed: %s\n", dev_path, strerror(errno));
        return 1;
    }

    uint64_t *lat = (uint64_t *)calloc((size_t)iterations, sizeof(uint64_t));
    if (!lat) {
        close(fd);
        return 1;
    }

    uint64_t sum = 0;
    int misses = 0;
    int obs_min_prio = 999;
    int obs_max_prio = -1;
    int srv_base_prio = -1;

    for (int i = 0; i < iterations; ++i) {
        qpulse_ping_t ping;
        memset(&ping, 0, sizeof(ping));
        ping.seq = (uint32_t)i;
        ping.work_us = work_us;

        int ret_val = 0;
        uint64_t t0 = ClockCycles();
        int rc = devctl(fd, DCMD_QPULSE_PING, &ping, sizeof(ping), &ret_val);
        uint64_t dt = ClockCycles() - t0;
        if (rc != EOK || ret_val != EOK) {
            fprintf(stderr, "devctl failed at %d: rc=%d ret=%d\n", i, rc, ret_val);
            free(lat);
            close(fd);
            return 1;
        }
        lat[i] = dt;
        sum += dt;
        if (cycles_to_us(dt, cps) > deadline_us) {
            misses++;
        }
        if (srv_base_prio < 0) {
            srv_base_prio = ping.server_base_prio;
        }
        if (ping.server_cur_prio < obs_min_prio) {
            obs_min_prio = ping.server_cur_prio;
        }
        if (ping.server_cur_prio > obs_max_prio) {
            obs_max_prio = ping.server_cur_prio;
        }
        if (period_us > 0) {
            struct timespec ts = {period_us / 1000000U, (long)((period_us % 1000000U) * 1000U)};
            nanosleep(&ts, NULL);
        }
    }

    close(fd);
    qsort(lat, (size_t)iterations, sizeof(uint64_t), cmp_u64);

    struct utsname uts;
    memset(&uts, 0, sizeof(uts));
    uname(&uts);

    printf(
        "{\"tool\":\"qpulse_resmgr_client\",\"device\":\"%s\",\"release\":\"%s\","
        "\"client_prio\":%d,\"pinned_cpu\":%d,\"iterations\":%d,\"work_us\":%u,"
        "\"server_base_prio\":%d,\"server_observed_cur_prio_min\":%d,\"server_observed_cur_prio_max\":%d,"
        "\"latency_us\":{\"min\":%.3f,\"p50\":%.3f,\"p95\":%.3f,\"p99\":%.3f,\"max\":%.3f,\"mean\":%.3f},"
        "\"deadline_us\":%.1f,\"deadline_misses\":%d,\"deadline_miss_rate_pct\":%.2f}\n",
        dev_path, uts.release, prio, pinned_cpu, iterations, work_us,
        srv_base_prio, obs_min_prio, obs_max_prio,
        cycles_to_us(lat[0], cps),
        cycles_to_us(lat[(size_t)(iterations * 0.50)], cps),
        cycles_to_us(lat[(size_t)(iterations * 0.95)], cps),
        cycles_to_us(lat[(size_t)(iterations * 0.99)], cps),
        cycles_to_us(lat[iterations - 1], cps),
        cycles_to_us(sum / (uint64_t)iterations, cps),
        deadline_us, misses, ((double)misses * 100.0) / (double)iterations);

    free(lat);
    return 0;
}

int main(int argc, char **argv) {
    const char *dev_path = "/dev/qpulse";
    bool fixed_priority = false;
    bool client_mode = false;
    int iterations = 200;
    uint32_t work_us = 100;
    uint32_t period_us = 0;
    int cpu = 1;
    int prio = 12;
    double deadline_us = 500.0;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--fixed-priority") == 0) {
            fixed_priority = true;
        } else if (strncmp(argv[i], "--path=", 7) == 0) {
            dev_path = argv[i] + 7;
        } else if (strncmp(argv[i], "--work-us=", 10) == 0) {
            work_us = (uint32_t)strtoul(argv[i] + 10, NULL, 10);
        } else if (strncmp(argv[i], "--period-us=", 12) == 0) {
            period_us = (uint32_t)strtoul(argv[i] + 12, NULL, 10);
        } else if (strncmp(argv[i], "--cpu=", 6) == 0) {
            cpu = atoi(argv[i] + 6);
        } else if (strncmp(argv[i], "--prio=", 7) == 0) {
            prio = atoi(argv[i] + 7);
        } else if (strncmp(argv[i], "--deadline-us=", 14) == 0) {
            deadline_us = atof(argv[i] + 14);
        } else if (strncmp(argv[i], "--client-bench=", 15) == 0) {
            client_mode = true;
            iterations = atoi(argv[i] + 15);
            if (prio == 12) {
                prio = 30;
            }
        } else if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
            fprintf(stderr,
                "Usage:\n"
                "  Server: %s [--path=/dev/qpulse] [--fixed-priority] [--work-us=100] [--cpu=1] [--prio=12]\n"
                "  Client: %s --client-bench=200 [--path=/dev/qpulse] [--work-us=100] [--period-us=500] [--cpu=1] [--prio=30]\n",
                argv[0], argv[0]);
            return 0;
        }
    }

    if (client_mode) {
        if (iterations < 1 || iterations > 100000) {
            fprintf(stderr, "Invalid --client-bench=%d\n", iterations);
            return 2;
        }
        return run_client_bench(dev_path, iterations, work_us, period_us, cpu, prio, deadline_us);
    }

    memset(&g_state, 0, sizeof(g_state));
    snprintf(g_state.dev_path, sizeof(g_state.dev_path), "%s", dev_path);
    g_state.fixed_priority = fixed_priority;
    g_state.default_work_us = work_us;
    g_state.base_prio = prio;
    g_state.last_base_prio = prio;
    g_state.last_cur_prio = prio;
    g_state.min_cur_prio = 999;
    g_state.max_cur_prio = -1;
    g_state.cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    g_state.start_cycles = ClockCycles();
    g_state.pinned_cpu = pin_and_sched(cpu, prio, "qp_resmgr");

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = handle_signal;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);

    unsigned int ch_flags = fixed_priority ? _NTO_CHF_FIXED_PRIORITY : 0U;
    int chid = ChannelCreate(ch_flags);
    if (chid == -1) {
        fprintf(stderr, "ChannelCreate failed: %s\n", strerror(errno));
        return 1;
    }

    dispatch_t *dpp = dispatch_create_channel(chid, 0);
    if (!dpp) {
        fprintf(stderr, "dispatch_create_channel failed: %s\n", strerror(errno));
        ChannelDestroy(chid);
        return 1;
    }

    resmgr_attr_t resmgr_attr;
    memset(&resmgr_attr, 0, sizeof(resmgr_attr));
    resmgr_attr.nparts_max = 1;
    resmgr_attr.msg_max_size = 2048;

    resmgr_connect_funcs_t connect_funcs;
    resmgr_io_funcs_t io_funcs;
    iofunc_attr_t io_attr;

    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect_funcs, _RESMGR_IO_NFUNCS, &io_funcs);
    io_funcs.read = io_read;
    io_funcs.devctl = io_devctl;
    iofunc_attr_init(&io_attr, S_IFNAM | 0666, NULL, NULL);

    int id = resmgr_attach(dpp, &resmgr_attr, dev_path, _FTYPE_ANY, 0,
                           &connect_funcs, &io_funcs, &io_attr);
    if (id == -1) {
        fprintf(stderr, "resmgr_attach(%s) failed: %s\n", dev_path, strerror(errno));
        dispatch_destroy(dpp);
        return 1;
    }

    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    if (!ctp) {
        fprintf(stderr, "dispatch_context_alloc failed\n");
        resmgr_detach(dpp, id, _RESMGR_DETACH_ALL);
        dispatch_destroy(dpp);
        return 1;
    }

    init_slog2();
    if (g_slog_buf != NULL) {
        slog2c(
            g_slog_buf, 100, SLOG2_INFO,
            fixed_priority
                ? "qpulse_resmgr attached /dev/qpulse (mode=fixed)"
                : "qpulse_resmgr attached /dev/qpulse (mode=inherit)");
    }

    fprintf(stdout,
            "{\"event\":\"resmgr_started\",\"device\":\"%s\",\"pid\":%d,\"mode\":\"%s\",\"cpu\":%d,\"prio\":%d,\"slog2\":%s}\n",
            dev_path, (int)getpid(), fixed_priority ? "fixed" : "inherit", g_state.pinned_cpu, prio,
            g_slog_buf != NULL ? "true" : "false");
    fflush(stdout);

    while (!g_stop) {
        if (dispatch_block(ctp) == NULL) {
            if (errno == EINTR) {
                continue;
            }
            break;
        }
        dispatch_handler(ctp);
    }

    dispatch_context_free(ctp);
    resmgr_detach(dpp, id, _RESMGR_DETACH_ALL);
    dispatch_destroy(dpp);
    return 0;
}
