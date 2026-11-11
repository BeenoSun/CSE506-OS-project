/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef AGENT_CONTROLLER_H
#define AGENT_CONTROLLER_H

#define AGENT_LEASE_NS 50000000ULL
#define AGENT_COOLDOWN_NS 100000000ULL

void controller_receive(int signal_map_fd, int socket_fd);

#endif
