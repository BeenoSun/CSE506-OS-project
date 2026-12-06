/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef CSE506_QUEUE_DEPTHS_H
#define CSE506_QUEUE_DEPTHS_H
#include <bpf/bpf.h>
#include <stdio.h>
#include <stdlib.h>
#include "agent_shared.h"

static void merge_depth_pair(struct depth_pair *sum, const struct depth_pair *part)
{
	for (unsigned int i = 0; i <= QUEUE_DEPTH_LAST_BIN; i++) {
		sum->normal[i] += part->normal[i];
		sum->preferred[i] += part->preferred[i];
	}
	if (part->normal_max > sum->normal_max) sum->normal_max = part->normal_max;
	if (part->preferred_max > sum->preferred_max) sum->preferred_max = part->preferred_max;
}

static void print_depth_bins(const __u64 *bins)
{
	putchar('[');
	for (unsigned int i = 0; i <= QUEUE_DEPTH_LAST_BIN; i++)
		printf("%s%llu", i ? "," : "", bins[i]);
	putchar(']');
}

static void print_depth_pair(const struct depth_pair *pair)
{
	fputs("{\"normal\":", stdout);
	print_depth_bins(pair->normal);
	fputs(",\"preferred\":", stdout);
	print_depth_bins(pair->preferred);
	putchar('}');
}

/* A negative CPU denotes the aggregate across all per-CPU maps. */
static void print_depth_record(const struct dispatch_depths *row, int cpu, __u64 expected_timed)
{
	if (cpu < 0) fputs("{\"type\":\"queue_depths\"", stdout);
	else printf("{\"type\":\"queue_depth_cpu\",\"cpu\":%d", cpu);
	printf(",\"samples\":%llu,\"both_nonempty\":%llu,\"read_errors\":%llu,\"last_bin\":%u,\"all\":",
	       row->samples, row->both_nonempty, row->read_errors, QUEUE_DEPTH_LAST_BIN);
	print_depth_pair(&row->all);
	fputs(",\"both\":", stdout);
	print_depth_pair(&row->both);
	printf(",\"max\":{\"all\":{\"normal\":%u,\"preferred\":%u},"
	       "\"both\":{\"normal\":%u,\"preferred\":%u}},"
	       "\"timing\":{\"stride\":%u,\"samples\":%llu,\"expected_samples\":%llu,"
	       "\"total_ns\":%llu,\"max_ns\":%llu}}\n",
	       row->all.normal_max, row->all.preferred_max, row->both.normal_max, row->both.preferred_max,
	       QUEUE_DEPTH_TIMING_STRIDE, row->timed_samples, expected_timed, row->elapsed_ns,
	       row->max_elapsed_ns);
}

/* Read only after detach, so all per-CPU values are stable. */
static int emit_queue_depths(int fd, int ncpu)
{
	struct dispatch_depths sum = {0};
	__u32 key = 0;
	__u64 expected_timed = 0;
	if (ncpu <= 0) return -1;
	struct dispatch_depths *rows = calloc((size_t)ncpu, sizeof(*rows));
	if (!rows) return -1;
	if (bpf_map_lookup_elem(fd, &key, rows)) {
		perror("read queue depths");
		free(rows);
		return -1;
	}
	for (int i = 0; i < ncpu; i++) {
		const struct dispatch_depths *cpu = &rows[i];
		__u64 calls = cpu->samples + cpu->read_errors;
		if (!calls) continue;
		__u64 cpu_expected = calls / QUEUE_DEPTH_TIMING_STRIDE + (calls % QUEUE_DEPTH_TIMING_STRIDE != 0);
		print_depth_record(cpu, i, cpu_expected);
		expected_timed += cpu_expected;
		merge_depth_pair(&sum.all, &cpu->all);
		merge_depth_pair(&sum.both, &cpu->both);
		sum.samples += cpu->samples;
		sum.both_nonempty += cpu->both_nonempty;
		sum.read_errors += cpu->read_errors;
		sum.timed_samples += cpu->timed_samples;
		sum.elapsed_ns += cpu->elapsed_ns;
		if (cpu->max_elapsed_ns > sum.max_elapsed_ns) sum.max_elapsed_ns = cpu->max_elapsed_ns;
	}
	free(rows);
	print_depth_record(&sum, -1, expected_timed);
	return sum.read_errors || sum.timed_samples != expected_timed ? -1 : 0;
}
#endif
