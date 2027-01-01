// USB CDC transport and worker for the Loki Companion FAP.
#pragma once

#include <furi.h>
#include <stdbool.h>
#include <stdint.h>

#include "loki_protocol.h"

typedef struct LokiLink LokiLink;

typedef struct {
    void* context;
    // Host (Loki) sent LOKI|CMD. Return true when the action was accepted (ACK ok=1).
    bool (*on_cmd)(void* context, const char* action, unsigned id);
    // Host answered one of our LOKI|CMD frames with LOKI|ACK.
    void (*on_ack)(void* context, unsigned id, bool ok);
    // Host greeted us (LOKI|HELLO). A HELLO reply is queued by the link itself.
    void (*on_hello)(void* context, const char* fw);
    // Host serial port opened (DTR) or closed.
    void (*on_link)(void* context, bool host_ready);
    // Called on the link worker thread just before it exits (loki_link_stop).
    // Radio probes are released here: the NFC HAL must be released on the
    // thread that acquired it, and the worker is about to end.
    void (*on_stop)(void* context);
    // Called about every 100 ms on the link worker thread (radio probes, timers).
    void (*on_tick)(void* context, uint32_t now_ms);
} LokiLinkEvents;

LokiLink* loki_link_alloc(const LokiLinkEvents* events);
void loki_link_free(LokiLink* link);

// Take the USB CDC VCP away from the CLI shell, install the protocol callbacks
// and start the worker thread.
bool loki_link_start(LokiLink* link);
// Stop the worker thread, remove the callbacks and give the VCP back to the CLI.
void loki_link_stop(LokiLink* link);

// Queue frames. Every call appends one complete newline-terminated frame.
void loki_link_send_hello(LokiLink* link);
void loki_link_send_status(LokiLink* link);
void loki_link_send_event(LokiLink* link, const char* kind, const char* name, unsigned id);
void loki_link_send_cmd(LokiLink* link, const char* action, unsigned id);
void loki_link_send_ack(LokiLink* link, unsigned id, bool ok);

// Update the state/battery reported by LOKI|STATUS. A state change pushes a
// STATUS frame out on the next worker tick; otherwise STATUS goes out every 3 s.
void loki_link_publish_status(LokiLink* link, const char* state, uint8_t battery);
void loki_link_wake(LokiLink* link);
bool loki_link_host_ready(LokiLink* link);
