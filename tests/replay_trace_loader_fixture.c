/* Inspect the real loader's selected read-only configuration before BPF load. */
#include <errno.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include "agent_shared.h"
#include "scx_agent.skel.h"

int bpf_object__load_skeleton(struct bpf_object_skeleton *skel)
{
	for (int i = 0; i < skel->map_cnt; i++) {
		struct bpf_map_skeleton *map = (void *)((char *)skel->maps + i * skel->map_skel_sz);
		if (map->mmaped && strstr(map->name, ".rodata")) {
			const struct scx_agent__rodata *data = *map->mmaped;
			printf("%u %u %d\n", data->runtime_event_limit, data->real_policy,
			       data->classify_wakes);
			break;
		}
	}
	return -ECANCELED;
}
