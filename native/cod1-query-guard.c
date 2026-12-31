#define _GNU_SOURCE
#include <ctype.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#ifdef COD1_GUARD_TEST
#include <assert.h>
#endif

/* Bound connectionless requests before the original engine handles them. */
enum { TABLE_SIZE = 1024, SOURCE_RATE = 10, SOURCE_BURST = 20,
       GLOBAL_RATE = 80, GLOBAL_BURST = 160, MAX_DROPS = 16 };

typedef struct {
    uint64_t updated_ms;
    unsigned credits;
} bucket_t;

static bucket_t sources[TABLE_SIZE];
static bucket_t global;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_once_t lookup_once = PTHREAD_ONCE_INIT;
static int hide_discovery;
static ssize_t (*real_recvfrom)(int, void *, size_t, int, struct sockaddr *, socklen_t *);

static void lookup(void)
{
    real_recvfrom = dlsym(RTLD_NEXT, "recvfrom");
}

static void refill(bucket_t *bucket, uint64_t now, unsigned rate, unsigned burst)
{
    unsigned capacity = burst * 1000;
    if (!bucket->updated_ms || now - bucket->updated_ms >= 60000) {
        bucket->credits = capacity;
    } else {
        uint64_t credits = bucket->credits + (now - bucket->updated_ms) * rate;
        bucket->credits = credits > capacity ? capacity : (unsigned)credits;
    }
    bucket->updated_ms = now;
}

static int allow_query(uint32_t ip)
{
    struct timespec time;
    if (clock_gettime(CLOCK_MONOTONIC, &time) != 0)
        return 0;
    uint64_t now = (uint64_t)time.tv_sec * 1000 + time.tv_nsec / 1000000;
    pthread_mutex_lock(&lock);
    refill(&global, now, GLOBAL_RATE, GLOBAL_BURST);
    /* A fixed-size table keeps memory bounded. Collisions share a bucket. */
    uint32_t index = (ntohl(ip) * UINT32_C(2654435761)) >> 22;
    bucket_t *source = &sources[index];
    refill(source, now, SOURCE_RATE, SOURCE_BURST);
    int allowed = global.credits >= 1000 && source->credits >= 1000;
    if (allowed) {
        global.credits -= 1000;
        source->credits -= 1000;
    }
    pthread_mutex_unlock(&lock);
    return allowed;
}

/* Match complete connectionless discovery commands, preserving the direct-connect handshake. */
static int discovery_command(const void *buffer, size_t received)
{
    if (received <= 4 || memcmp(buffer, "\xff\xff\xff\xff", 4))
        return 0;
    const unsigned char *command = (const unsigned char *)buffer + 4;
    size_t length = received - 4;
    static const char *const names[] = { "getinfo", "getstatus" };
    for (size_t i = 0; i < sizeof(names) / sizeof(names[0]); ++i) {
        size_t size = strlen(names[i]);
        if (length >= size && !strncasecmp((const char *)command, names[i], size) &&
            (length == size || command[size] == '\0' || isspace(command[size])))
            return 1;
    }
    return 0;
}
ssize_t recvfrom(int socket, void *buffer, size_t length, int flags,
                 struct sockaddr *address, socklen_t *address_length)
{
    pthread_once(&lookup_once, lookup);
    if (!real_recvfrom) {
        errno = ENOSYS;
        return -1;
    }
    if ((flags & MSG_PEEK) || !address || !address_length ||
        *address_length < sizeof(struct sockaddr_in))
        return real_recvfrom(socket, buffer, length, flags, address, address_length);
    socklen_t capacity = *address_length;
    for (unsigned dropped = 0; dropped < MAX_DROPS; ++dropped) {
        *address_length = capacity;
        ssize_t received = real_recvfrom(socket, buffer, length,
            dropped ? flags | MSG_DONTWAIT : flags, address, address_length);
        if (received < 4 || length < 4 || *address_length < sizeof(struct sockaddr_in) ||
            address->sa_family != AF_INET || memcmp(buffer, "\xff\xff\xff\xff", 4))
            return received;
        if (hide_discovery && discovery_command(buffer, (size_t)received > length ? length : (size_t)received))
            continue;
        const struct sockaddr_in *source = (const struct sockaddr_in *)address;
        if (allow_query(source->sin_addr.s_addr))
            return received;
    }
    errno = EAGAIN;
    return -1;
}

/* A download name must be a client-referenced PK3 in a single game folder. */
enum { MAX_DOWNLOAD_NAME = 64 };

static int filename_character(unsigned char ch)
{
    return (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') ||
           (ch >= '0' && ch <= '9') || ch == '_' || ch == '-' || ch == '.';
}

static int download_allowed(const char *request, const char *referenced)
{
    if (!request || !referenced)
        return 0;
    size_t length = strnlen(request, MAX_DOWNLOAD_NAME);
    if (length < 7 || length == MAX_DOWNLOAD_NAME || strcmp(request + length - 4, ".pk3"))
        return 0;
    const char *separator = strchr(request, '/');
    if (!separator || separator == request || separator[1] == '.' ||
        separator + 1 >= request + length - 4 || request[0] == '.' || strstr(request, ".."))
        return 0;
    for (const char *p = request; p < request + length; ++p) {
        if (p != separator && !filename_character((unsigned char)*p))
            return 0;
    }
    if (strcasestr(separator + 1, "_svr_"))
        return 0;

    /* The engine supplies the same package names it advertises to clients, without extensions. */
    size_t stem_length = length - 4;
    for (const char *token = referenced; *token;) {
        token += strspn(token, " \t\r\n");
        size_t token_length = strcspn(token, " \t\r\n");
        if (token_length == stem_length && !memcmp(token, request, stem_length))
            return 1;
        token += token_length;
    }
    return 0;
}

#ifndef COD1_GUARD_TEST
/* These locations are verified against the exact native Linux 1.5b executable. */
typedef void (*download_handler_t)(void *client);
typedef struct {
    const char *name;
    download_handler_t handler;
} command_entry_t;

static const download_handler_t original_download = (download_handler_t)0x0808B456;
static int (*const command_argc)(void) = (void *)0x080600EA;
static const char *(*const command_argv)(int) = (void *)0x080600F4;
static const char *(*const referenced_packages)(void) = (void *)0x08075D9E;
static command_entry_t *const download_entry = (void *)0x080EE6A0;

static int compatible_executable(void)
{
    /* The fingerprint detects incompatible builds; AMP separately pins the extension's SHA-256. */
    int file = open("/proc/self/exe", O_RDONLY | O_CLOEXEC);
    if (file < 0)
        return 0;
    uint64_t fingerprint = UINT64_C(0xcbf29ce484222325);
    size_t total = 0;
    unsigned char buffer[8192];
    ssize_t count;
    while ((count = read(file, buffer, sizeof(buffer))) > 0) {
        total += (size_t)count;
        for (ssize_t i = 0; i < count; ++i)
            fingerprint = (fingerprint ^ buffer[i]) * UINT64_C(0x100000001b3);
    }
    close(file);
    return count == 0 && total == 713128 && fingerprint == UINT64_C(0x3ee0fe2248ca215a);
}

static void guarded_download(void *client)
{
    if (command_argc() == 2 && download_allowed(command_argv(1), referenced_packages())) {
        original_download(client);
        return;
    }
    /* Log at a bounded rate without echoing untrusted request strings. */
    static time_t last_report;
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) == 0 &&
        (!last_report || now.tv_sec - last_report >= 5)) {
        fputs("AMP download guard rejected an unauthorized package request.\n", stderr);
        last_report = now.tv_sec;
    }
}

__attribute__((constructor)) static void install_download_guard(void)
{
    if (!compatible_executable() || strcmp(download_entry->name, "download") ||
        download_entry->handler != original_download) {
        fputs("AMP download guard: incompatible native executable; refusing to start.\n", stderr);
        _exit(125);
    }
    download_entry->handler = guarded_download;
    const char *hide = getenv("COD1_HIDE_DISCOVERY");
    hide_discovery = hide && !strcmp(hide, "1");
    if (hide_discovery)
        fputs("AMP query guard: server-browser discovery disabled.\n", stderr);
    unsetenv("LD_PRELOAD");
    fputs("AMP download guard: verified 1.5b handler installed.\n", stderr);
}
#else
int main(void)
{
    const char *names = "main/pak0 rifle_probe/custom-pak rifle_probe/z_svr_private  rifle_probe/other";
    assert(download_allowed("rifle_probe/custom-pak.pk3", names));
    assert(download_allowed("rifle_probe/other.pk3", names));
    assert(!download_allowed("rifle_probe/unreferenced.pk3", names));
    assert(!download_allowed("rifle_probe/z_svr_private.pk3", names));
    assert(!download_allowed("rifle_probe/other.txt", names));
    assert(!download_allowed("rifle_probe/sub/other.pk3", names));
    assert(!download_allowed("rifle_probe/../other.pk3", names));
    assert(!download_allowed("/rifle_probe/other.pk3", names));
    assert(!download_allowed("rifle_probe\\other.pk3", names));
    assert(!download_allowed("rifle_probe/oth.pk3", names));
    assert(!download_allowed("rifle_probe/other.pk3.extra", names));
    assert(!download_allowed("rifle_probe/other.pk3", "rifle_probe/otherlong"));
    assert(!download_allowed("rifle_probe/other.pk3", NULL));
    assert(discovery_command("\xff\xff\xff\xffgetinfo abc", 15));
    assert(discovery_command("\xff\xff\xff\xffGETSTATUS\n", 14));
    assert(discovery_command("\xff\xff\xff\xffgetinfo", 11));
    assert(!discovery_command("\xff\xff\xff\xffgetchallenge", 16));
    assert(!discovery_command("\xff\xff\xff\xff" "connect", 11));
    assert(!discovery_command("\xff\xff\xff\xffgetinfoextra", 16));
    puts("Download request allow-list and discovery command tests passed.");
    return 0;
}
#endif
