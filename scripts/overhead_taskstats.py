"""Linux taskstats exit accounting for the two workload CPUs (UAPI v12+, x86-64)."""
import errno
import os
import socket
import struct
import threading


def attr(kind, payload):
    size = 4 + len(payload)
    return struct.pack("=HH", size, kind) + payload + bytes(-size % 4)


def attrs(raw):
    offset = 0
    while offset < len(raw):
        size, kind = struct.unpack_from("=HH", raw, offset)
        if size < 4 or offset + size > len(raw):
            raise ValueError("malformed netlink attribute")
        yield kind & 0x3fff, raw[offset + 4:offset + size]
        offset += (size + 3) & ~3


class HookExits:
    """Keep only same-UID per-thread CPU fields in memory. Match to verified hooks before export."""
    def __init__(self, cpus, uid):
        self.mask = ",".join(map(str, cpus)).encode() + b"\0"
        self.uid, self.sequence = uid, 0
        self.sock = self.thread = None
        self.records = {}
        self.error = None
        self.stopping = threading.Event()

    def send(self, family, cmd, data, ack=False):
        self.sequence += 1
        payload = struct.pack("=BBH", cmd, 1, 0) + data
        hdr = struct.pack("=IHHII", 16 + len(payload), family, 5 if ack else 1, self.sequence, 0)
        self.sock.sendto(hdr + payload, (0, 0))

    def packets(self):
        packet, _, flags, address = self.sock.recvmsg(262144)
        if flags & socket.MSG_TRUNC or address[0] != 0:
            raise ValueError("truncated or non-kernel taskstats packet")
        pos = 0
        while pos < len(packet):
            size, kind, _, seq, _ = struct.unpack_from("=IHHII", packet, pos)
            if size < 16 or pos + size > len(packet):
                raise ValueError("malformed taskstats packet")
            body = packet[pos + 16:pos + size]
            if kind == 2:
                status, = struct.unpack_from("=i", body)
                if status:
                    raise OSError(-status, os.strerror(-status))
            yield kind, seq, body
            pos += (size + 3) & ~3

    def store(self, body):
        for kind, payload in attrs(body[4:]):
            if kind != 4:  # AGGR_PID only. A nested AGGR_TGID would count the same CPU twice.
                continue
            parts = dict(attrs(payload))
            raw = parts[3]
            if len(raw) < 372:
                raise ValueError("taskstats UAPI lacks thread group identity")
            uid, _, pid, ppid = struct.unpack_from("=4I", raw, 120)
            if uid != self.uid:
                continue
            tgid, = struct.unpack_from("=I", raw, 368)
            user_us, system_us = struct.unpack_from("=QQ", raw, 152)
            if pid != struct.unpack("=I", parts[1])[0]:
                raise ValueError("taskstats PID mismatch")
            self.records.setdefault(tgid, []).append((pid, ppid, user_us, system_us))

    def listen(self):
        try:
            while True:
                try:
                    for kind, _, body in self.packets():
                        if kind == self.family:
                            self.store(body)
                except socket.timeout:
                    if self.stopping.is_set():
                        break
        except (OSError, ValueError, struct.error, KeyError) as exc:
            self.error = type(exc).__name__

    def __enter__(self):
        self.sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 16)
        try:
            self.sock.bind((0, 0))
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
            self.sock.settimeout(2)
            self.send(16, 3, attr(2, b"TASKSTATS\0"))
            kind, seq, body = next(self.packets())
            if kind != 16 or seq != self.sequence:
                raise ValueError("generic netlink family lookup failed")
            self.family, = struct.unpack("=H", dict(attrs(body[4:]))[1])
            self.send(self.family, 1, attr(3, self.mask), ack=True)
            registered = False
            while not registered:
                for kind, seq, body in self.packets():
                    if kind == 2 and seq == self.sequence:
                        registered = True
                    elif kind == self.family:
                        self.store(body)
            self.sock.settimeout(.08)
            self.thread = threading.Thread(target=self.listen)
            self.thread.start()
        except BaseException:
            self.sock.close()
            raise
        return self

    def __exit__(self, *_):
        self.stopping.set()
        try:
            # Explicitly unsubscribe, then drain queued exits from the completed workload.
            self.send(self.family, 1, attr(4, self.mask))
        except OSError as exc:
            if exc.errno != errno.ENOENT:
                self.error = type(exc).__name__
        finally:
            self.thread.join(timeout=4)
            self.sock.close()
            if self.thread.is_alive():
                raise RuntimeError("taskstats listener did not drain")

    def usage(self, pid, ppid):
        rows = self.records.get(pid, [])
        if self.error or not any(tid == pid and parent == ppid for tid, parent, _, _ in rows):
            raise ValueError("missing lifetime CPU record for enrolled hook")
        if len({row[0] for row in rows}) != len(rows):
            raise ValueError("duplicate exit for hook thread")
        return sum(row[2] for row in rows), sum(row[3] for row in rows)
