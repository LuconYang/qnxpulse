# QNXPulse -- Real-Time Microkernel Telemetry & Latency Regression Host Tool for QNX 8.0

ARCH ?= x86_64

.PHONY: target target-all clean test

target:
	$(MAKE) -C target ARCH=$(ARCH) all

target-all:
	$(MAKE) -C target all-arches

test:
	PYTHONPATH=host python3 -m unittest discover -s tests -v

clean:
	$(MAKE) -C target clean
