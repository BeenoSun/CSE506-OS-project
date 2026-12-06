CLANG ?= clang
CC ?= cc
BPFTOOL ?= bpftool
PKG_CONFIG ?= pkg-config
BUILD := build
ARCH := $(shell uname -m | sed -e 's/x86_64/x86/' -e 's/aarch64/arm64/')
BPF_CFLAGS := -g -O2 -target bpf -mcpu=v3 -D__TARGET_ARCH_$(ARCH) -I$(BUILD) -Isrc
CFLAGS ?= -O2 -g
CFLAGS += -Wall -Wextra -Werror -std=gnu11
LIBBPF_CFLAGS = $(shell $(PKG_CONFIG) --cflags libbpf)
LIBBPF_LIBS = $(shell $(PKG_CONFIG) --libs libbpf)

.PHONY: all clean test preflight
all: $(BUILD)/scx_agent

$(BUILD):
	mkdir -p $@

$(BUILD)/vmlinux.h: /sys/kernel/btf/vmlinux | $(BUILD)
	$(BPFTOOL) btf dump file $< format c > $@.tmp
	mv $@.tmp $@

$(BUILD)/scx_agent.bpf.o: src/scx_agent.bpf.c src/agent_shared.h $(BUILD)/vmlinux.h
	$(CLANG) $(BPF_CFLAGS) $(LIBBPF_CFLAGS) -Wall -Werror -c $< -o $@

$(BUILD)/scx_agent.skel.h: $(BUILD)/scx_agent.bpf.o
	$(BPFTOOL) gen skeleton $< name scx_agent > $@.tmp
	mv $@.tmp $@

$(BUILD)/scx_agent: src/scx_agent.c src/controller.c src/controller.h src/runtime_control.c src/runtime_control.h src/agent_shared.h src/queue_depths.h $(BUILD)/scx_agent.skel.h
	$(CC) $(CFLAGS) -I$(BUILD) -Isrc $(LIBBPF_CFLAGS) src/scx_agent.c src/controller.c src/runtime_control.c -o $@ $(LIBBPF_LIBS) -lelf -lz

test:
	python3 -m unittest discover -s tests -v

preflight:
	python3 scripts/preflight.py

clean:
	rm -rf $(BUILD)
