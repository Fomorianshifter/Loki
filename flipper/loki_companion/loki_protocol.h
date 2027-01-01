// Loki Companion <-> Loki serial protocol: pure frame builders and parser.
// No Flipper SDK dependencies, so the same code can be unit-tested on a host.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define LOKI_APP_ID        "loki_companion"
#define LOKI_PROTO_PREFIX  "LOKI|"
#define LOKI_LINE_MAX      160u

#define LOKI_FW_MAX        24u
#define LOKI_ACTION_MAX    16u
#define LOKI_KIND_MAX      12u
#define LOKI_NAME_MAX      40u
#define LOKI_STATE_MAX     16u

typedef enum {
    LokiFrameUnknown = 0,
    LokiFrameHello,
    LokiFrameEvent,
    LokiFrameCmd,
    LokiFrameAck,
    LokiFrameStatus,
} LokiFrameType;

typedef struct {
    LokiFrameType type;
    char action[LOKI_ACTION_MAX]; // CMD: scan|subghz|nfc|ir|rfid|feed|play|sync|ping|status
    char kind[LOKI_KIND_MAX];     // EVENT: subghz|nfc|ir|rfid
    char name[LOKI_NAME_MAX];     // EVENT: human label, e.g. SubGHz-433
    char state[LOKI_STATE_MAX];   // STATUS: idle|scanning|subghz|nfc|ir|rfid|feed|play|sync|ping
    char app[24];                 // HELLO: loki_companion
    char fw[LOKI_FW_MAX];         // HELLO: Flipper firmware version
    unsigned id;                  // CMD / EVENT / ACK id
    bool has_id;
    int ok;                       // ACK: 1 ok, 0 not ok, -1 when the frame had no ok field
    int battery;                  // STATUS: 0..100, -1 when absent
} LokiFrame;

// Copy src into dst keeping only [A-Za-z0-9._-]; every other byte becomes '_'.
size_t loki_sanitize(char* dst, size_t dst_sz, const char* src);

// Frame builders. Every builder writes one complete newline-terminated frame
// (no trailing NUL counted) and returns the number of bytes written, or 0 when
// the buffer is too small (out[0] is then '').
size_t loki_build_hello(char* out, size_t out_sz, const char* fw);
size_t loki_build_event(char* out, size_t out_sz, const char* kind, const char* name, unsigned id);
size_t loki_build_cmd(char* out, size_t out_sz, const char* action, unsigned id);
size_t loki_build_ack(char* out, size_t out_sz, unsigned id, bool ok);
size_t loki_build_status(char* out, size_t out_sz, unsigned battery, const char* state);

// Parse one line (with or without the trailing newline). Accepts the canonical
// key=value fields in any order and, for leniency, positional forms such as
// "LOKI|CMD|7|scan|" and frames without the "LOKI|" prefix.
bool loki_parse_line(const char* line, LokiFrame* out);
