/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef RUNTIME_CONTROL_H
#define RUNTIME_CONTROL_H
#include <sys/types.h>
void runtime_receive(int map_fd, int socket_fd, uid_t allowed_uid);
void runtime_receive_policy(int map_fd, int gate_fd, int epoch_fd, int socket_fd, uid_t allowed_uid);
void runtime_policy_reap(int map_fd, int gate_fd);
#endif
