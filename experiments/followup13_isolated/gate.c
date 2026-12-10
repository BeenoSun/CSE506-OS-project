/* FU13 isolation gate. Codex awaits this PID and owns the other ends of its
 * output pipes. Only its experiment guard forks; the final scheduler uses exec.
 * The gate never retains the native input or output on the filesystem. */
#define _GNU_SOURCE
#include <endian.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define MAX_INPUT (1u << 20)
#define MAX_REPLY 4096u

static int write_all(int fd, const void *data, size_t length)
{
    const char *bytes = data;
    while (length) {
        ssize_t written = write(fd, bytes, length);
        if (written < 0 && errno == EINTR) continue;
        if (written <= 0) return -1;
        bytes += written;
        length -= (size_t)written;
    }
    return 0;
}

static uint64_t clock_ns(clockid_t which)
{
    struct timespec now;
    return clock_gettime(which, &now) == 0
        ? (uint64_t)now.tv_sec * 1000000000ull + (uint64_t)now.tv_nsec : 0;
}

static uint64_t start_ticks(void)
{
    char data[4096], *end;
    FILE *stream = fopen("/proc/self/stat", "re");
    if (!stream) return 0;
    int ok = fgets(data, sizeof(data), stream) != NULL;
    fclose(stream);
    if (!ok || !(end = strrchr(data, ')'))) return 0;
    char *save = NULL, *field = strtok_r(end + 1, " ", &save);
    for (int number = 3; field && number < 22; ++number)
        field = strtok_r(NULL, " ", &save);
    if (!field) return 0;
    errno = 0;
    unsigned long long ticks = strtoull(field, &end, 10);
    return !errno && end != field && !*end ? ticks : 0;
}

static int owner_private(int fd, int directory)
{
    struct stat info;
    return fstat(fd, &info) == 0 && info.st_uid == geteuid() &&
        !(info.st_mode & 0077) &&
        (directory ? S_ISDIR(info.st_mode) : S_ISREG(info.st_mode));
}

/* Both readers see byte-for-byte native input. Ordinary memfd file offsets
 * are shared after fork; rewind only once the child is known to have exited. */
static int save_input(int fd)
{
    size_t total = 0;
    char block[16384];
    for (;;) {
        ssize_t size = read(STDIN_FILENO, block, sizeof(block));
        if (size < 0 && errno == EINTR) continue;
        if (size < 0) return -1;
        if (!size) return lseek(fd, 0, SEEK_SET) < 0 ? -1 : 0;
        total += (size_t)size;
        if (total > MAX_INPUT || write_all(fd, block, (size_t)size)) return -1;
    }
}

static int failed(int directory, const char *event, int already_denied)
{
    static const char reason[] = "isolated_hook_failed";
    static const char deny[] =
        "{\"hookSpecificOutput\":{\"hookEventName\":\"PreToolUse\","
        "\"permissionDecision\":\"deny\",\"permissionDecisionReason\":"
        "\"The local lifecycle hook failed.\"}}\n";
    int fd = openat(directory, "measurement-error", O_WRONLY | O_CREAT | O_EXCL |
                    O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd >= 0) {
        (void)write_all(fd, reason, sizeof(reason) - 1);
        close(fd);
    }
    if (!strcmp(event, "PreToolUse")) {
        if (!already_denied) (void)write_all(STDOUT_FILENO, deny, sizeof(deny) - 1);
        return 0;
    }
    return 1;
}

int main(int argc, char **argv)
{
    uint64_t cpu_entry = clock_ns(CLOCK_PROCESS_CPUTIME_ID);
    if (argc != 5 || !cpu_entry) return 1;
    char *event = argv[1], *run = argv[2], *guard_script = argv[3], *scheduler = argv[4];
    int dir = open(run, O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (dir < 0 || !owner_private(dir, 1)) return failed(-1, event, 0);
    int lock = openat(dir, "isolated-hook.lock", O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (lock < 0 || !owner_private(lock, 0) || flock(lock, LOCK_EX)) return failed(dir, event, 0);
    int input = memfd_create("native-input", MFD_CLOEXEC);
    int reply = memfd_create("guard-reply", MFD_CLOEXEC);
    if (input < 0 || reply < 0 || save_input(input)) return failed(dir, event, 0);
    pid_t parent = getpid();
    uint64_t birth = start_ticks();
    if (!birth) return failed(dir, event, 0);
    pid_t child = fork();
    if (child < 0) return failed(dir, event, 0);
    if (!child) {
        if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != parent) _exit(126);
        int sink = open("/dev/null", O_WRONLY | O_CLOEXEC);
        if (sink < 0 || dup2(input, 0) < 0 || dup2(reply, 1) < 0 || dup2(sink, 2) < 0)
            _exit(126);
        execl("/usr/bin/python3", "python3", "-IB", guard_script, "--hook", event,
              run, "native-tools-v3", (char *)NULL);
        _exit(126);
    }

    int status;
    pid_t reaped;
    do { reaped = waitpid(child, &status, 0); } while (reaped < 0 && errno == EINTR);
    uint64_t wait_ns = clock_ns(CLOCK_MONOTONIC);
    if (reaped != child || !wait_ns) return failed(dir, event, 0);
    char output[MAX_REPLY];
    ssize_t bytes = pread(reply, output, sizeof(output), 0);
    if (bytes < 0 || bytes == (ssize_t)sizeof(output)) return failed(dir, event, 0);
    int denied = !strcmp(event, "PreToolUse") && bytes > 0;
    int guard_ok = WIFEXITED(status) && WEXITSTATUS(status) == 0 && !denied;
    if (bytes && write_all(STDOUT_FILENO, output, (size_t)bytes)) return failed(dir, event, 0);
    if (lseek(input, 0, SEEK_SET) < 0 || dup2(input, STDIN_FILENO) < 0)
        return failed(dir, event, denied);

    /* Only the still-living scheduler needs this lock. All other gate FDs
     * close across exec; stdout/stderr retain Codex's actual output pipes. */
    if (fcntl(lock, F_SETFD, 0) < 0) return failed(dir, event, denied);
    char name[80];
    snprintf(name, sizeof(name), "isolated-gate-%ld.bin", (long)parent);
    int fd = openat(dir, name, O_RDWR | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    const size_t size = 8 * sizeof(uint64_t);
    if (fd < 0 || ftruncate(fd, (off_t)size)) return failed(dir, event, denied);
    volatile uint64_t *witness = mmap(NULL, size, PROT_WRITE, MAP_SHARED, fd, 0);
    if (witness == MAP_FAILED) return failed(dir, event, denied);
    witness[0] = htole64(1);
    witness[1] = htole64((uint64_t)parent);
    witness[2] = htole64((uint64_t)getppid());
    witness[3] = htole64((uint64_t)child);
    witness[4] = htole64(wait_ns);
    witness[7] = htole64(birth);
    uint64_t exec_ns = clock_ns(CLOCK_MONOTONIC);
    uint64_t cpu_end = clock_ns(CLOCK_PROCESS_CPUTIME_ID);
    if (!exec_ns || cpu_end < cpu_entry) return failed(dir, event, denied);
    witness[5] = htole64(exec_ns);
    witness[6] = htole64(cpu_end - cpu_entry);
    execl("/usr/bin/python3", "python3", "-IB", scheduler, event, run,
          guard_ok ? "accepted" : (denied ? "denied" : "failed"), (char *)NULL);
    return failed(dir, event, denied);
}
