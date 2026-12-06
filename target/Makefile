# QNXPulse Target Build System (QNX SDP 8.0)
# Usage:
#   source ~/qnx800/qnxsdp-env.sh
#   make -C target ARCH=x86_64
#   make -C target ARCH=aarch64le
#   make -C target all-arches

ARCH ?= x86_64

ifeq ($(ARCH),x86_64)
  QCC_VARIANT := gcc_ntox86_64
else ifeq ($(ARCH),aarch64le)
  QCC_VARIANT := gcc_ntoaarch64le
else
  $(error Unsupported ARCH '$(ARCH)'. Supported: x86_64, aarch64le)
endif

CC      := qcc
CFLAGS  := -V$(QCC_VARIANT) -std=c11 -O2 -Wall -Wextra -Werror -D_QNX_SOURCE
LDFLAGS := -V$(QCC_VARIANT)

BUILD_DIR := build/$(ARCH)
BINS := \
	$(BUILD_DIR)/qpulse_ipc_bench \
	$(BUILD_DIR)/qpulse_resmgr \
	$(BUILD_DIR)/qpulse_jitter_load

.PHONY: all all-arches clean

all: $(BINS)

all-arches:
	$(MAKE) ARCH=x86_64 all
	$(MAKE) ARCH=aarch64le all

$(BUILD_DIR):
	mkdir -p $(BUILD_DIR)

$(BUILD_DIR)/qpulse_ipc_bench: src/qpulse_ipc_bench.c | $(BUILD_DIR)
	$(CC) $(CFLAGS) $< -o $@

$(BUILD_DIR)/qpulse_resmgr: src/qpulse_resmgr.c | $(BUILD_DIR)
	$(CC) $(CFLAGS) $< -o $@ -lslog2

$(BUILD_DIR)/qpulse_jitter_load: src/qpulse_jitter_load.c | $(BUILD_DIR)
	$(CC) $(CFLAGS) $< -o $@

clean:
	rm -rf build
