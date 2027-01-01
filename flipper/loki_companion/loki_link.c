#include "loki_link.h"

#include <stdlib.h>
#include <string.h>

#include <cli/cli_vcp.h>
#include <furi_hal_usb.h>
#include <furi_hal_usb_cdc.h>
#include <toolbox/version.h>

#define LOKI_CDC_IF         0u
#define LOKI_CDC_CHUNK      64u
#define LOKI_TX_RING        1536u
#define LOKI_STATUS_PERIOD  3000u
#define LOKI_HELLO_RETRY    2000u
#define LOKI_WORKER_IDLE_MS 100u
#define LOKI_LINK_STACK     2560u

#define LokiEvtRx     (1u << 0)
#define LokiEvtTxDone (1u << 1)
#define LokiEvtCtrl   (1u << 2)
#define LokiEvtWake   (1u << 3)
#define LokiEvtStop   (1u << 4)
#define LokiEvtAll    (LokiEvtRx | LokiEvtTxDone | LokiEvtCtrl | LokiEvtWake | LokiEvtStop)

struct LokiLink {
    LokiLinkEvents events;
    FuriThread* thread;
    FuriThreadId thread_id;
    FuriMutex* tx_mutex;
    FuriMutex* state_mutex;

    volatile bool running;
    volatile bool dtr;
    volatile bool host_seen;
    volatile bool usb_connected;
    volatile uint8_t ctrl_lines;

    bool tx_busy; // worker thread only
    uint8_t tx_last_len; // worker thread only
    uint8_t tx_chunk[LOKI_CDC_CHUNK];
    uint8_t tx_buf[LOKI_TX_RING];
    size_t tx_len; // guarded by tx_mutex

    char rx_line[LOKI_LINE_MAX]; // worker thread only
    size_t rx_len;

    char state[LOKI_STATE_MAX]; // guarded by state_mutex
    uint8_t battery;
    bool status_dirty;

    uint32_t last_status_tick;
    uint32_t last_hello_tick;
};

static void loki_cdc_tx_done(void* context) {
    LokiLink* link = context;
    if(link->running) furi_thread_flags_set(link->thread_id, LokiEvtTxDone);
}

static void loki_cdc_rx(void* context) {
    LokiLink* link = context;
    if(link->running) furi_thread_flags_set(link->thread_id, LokiEvtRx);
}

static void loki_cdc_state(void* context, CdcState state) {
    LokiLink* link = context;
    link->usb_connected = (state == CdcStateConnected);
    if(link->running) furi_thread_flags_set(link->thread_id, LokiEvtCtrl);
}

static void loki_cdc_ctrl_line(void* context, CdcCtrlLine lines) {
    LokiLink* link = context;
    link->ctrl_lines = (uint8_t)lines;
    if(link->running) furi_thread_flags_set(link->thread_id, LokiEvtCtrl);
}

static CdcCallbacks loki_cdc_callbacks = {
    .tx_ep_callback = loki_cdc_tx_done,
    .rx_ep_callback = loki_cdc_rx,
    .state_callback = loki_cdc_state,
    .ctrl_line_callback = loki_cdc_ctrl_line,
    .config_callback = NULL,
};

static void loki_link_queue(LokiLink* link, const char* frame, size_t len) {
    if(frame == NULL || len == 0) return;
    furi_check(furi_mutex_acquire(link->tx_mutex, FuriWaitForever) == FuriStatusOk);
    if(link->tx_len + len <= sizeof(link->tx_buf)) {
        memcpy(&link->tx_buf[link->tx_len], frame, len);
        link->tx_len += len;
    }
    furi_check(furi_mutex_release(link->tx_mutex) == FuriStatusOk);
}

void loki_link_wake(LokiLink* link) {
    if(link != NULL && link->running) furi_thread_flags_set(link->thread_id, LokiEvtWake);
}

bool loki_link_host_ready(LokiLink* link) {
    return link != NULL && (link->dtr || link->host_seen);
}

void loki_link_send_hello(LokiLink* link) {
    if(link == NULL) return;
    const char* fw = version_get_version(NULL);
    char out[LOKI_NAME_MAX + LOKI_FW_MAX];
    size_t n = loki_build_hello(out, sizeof(out), fw);
    loki_link_queue(link, out, n);
    loki_link_wake(link);
}

void loki_link_send_status(LokiLink* link) {
    if(link == NULL) return;
    char state[LOKI_STATE_MAX];
    uint8_t battery = 0;
    furi_check(furi_mutex_acquire(link->state_mutex, FuriWaitForever) == FuriStatusOk);
    memcpy(state, link->state, sizeof(state));
    battery = link->battery;
    furi_check(furi_mutex_release(link->state_mutex) == FuriStatusOk);
    char out[64];
    size_t n = loki_build_status(out, sizeof(out), battery, state);
    loki_link_queue(link, out, n);
    loki_link_wake(link);
}

void loki_link_send_event(LokiLink* link, const char* kind, const char* name, unsigned id) {
    if(link == NULL) return;
    char out[LOKI_NAME_MAX + LOKI_KIND_MAX + 32];
    size_t n = loki_build_event(out, sizeof(out), kind, name, id);
    loki_link_queue(link, out, n);
    loki_link_wake(link);
}

void loki_link_send_cmd(LokiLink* link, const char* action, unsigned id) {
    if(link == NULL) return;
    char out[LOKI_ACTION_MAX + 32];
    size_t n = loki_build_cmd(out, sizeof(out), action, id);
    loki_link_queue(link, out, n);
    loki_link_wake(link);
}

void loki_link_send_ack(LokiLink* link, unsigned id, bool ok) {
    if(link == NULL) return;
    char out[32];
    size_t n = loki_build_ack(out, sizeof(out), id, ok);
    loki_link_queue(link, out, n);
    loki_link_wake(link);
}

void loki_link_publish_status(LokiLink* link, const char* state, uint8_t battery) {
    if(link == NULL) return;
    char safe[LOKI_STATE_MAX];
    loki_sanitize(safe, sizeof(safe), (state != NULL && state[0] != '\0') ? state : "idle");
    furi_check(furi_mutex_acquire(link->state_mutex, FuriWaitForever) == FuriStatusOk);
    bool changed = strcmp(link->state, safe) != 0;
    memcpy(link->state, safe, sizeof(safe));
    link->battery = battery > 100u ? 100u : battery;
    if(changed) link->status_dirty = true;
    furi_check(furi_mutex_release(link->state_mutex) == FuriStatusOk);
    loki_link_wake(link);
}

static void loki_link_handle_line(LokiLink* link, const char* line) {
    LokiFrame frame;
    if(!loki_parse_line(line, &frame)) return;
    link->host_seen = true;

    switch(frame.type) {
    case LokiFrameHello: {
        if(link->events.on_hello != NULL) link->events.on_hello(link->events.context, frame.fw);
        loki_link_send_hello(link);
        loki_link_send_status(link);
        break;
    }
    case LokiFrameCmd: {
        bool ok = false;
        if(frame.action[0] != '\0' && link->events.on_cmd != NULL) {
            ok = link->events.on_cmd(link->events.context, frame.action, frame.id);
        }
        if(frame.has_id) loki_link_send_ack(link, frame.id, ok);
        break;
    }
    case LokiFrameAck:
        if(link->events.on_ack != NULL) {
            link->events.on_ack(link->events.context, frame.id, frame.ok != 0);
        }
        break;
    default:
        // STATUS / EVENT sent by the host: tolerated and ignored.
        break;
    }
}

static void loki_link_drain_rx(LokiLink* link) {
    uint8_t buf[LOKI_CDC_CHUNK];
    for(;;) {
        int32_t n = furi_hal_cdc_receive(LOKI_CDC_IF, buf, sizeof(buf));
        if(n <= 0) break;
        for(int32_t i = 0; i < n; i++) {
            char c = (char)buf[i];
            if(c == '\n' || c == '\r') {
                if(link->rx_len > 0) {
                    link->rx_line[link->rx_len] = '\0';
                    loki_link_handle_line(link, link->rx_line);
                    link->rx_len = 0;
                }
            } else if(link->rx_len + 1 < sizeof(link->rx_line)) {
                link->rx_line[link->rx_len++] = c;
            } else {
                link->rx_len = 0; // overlong line: drop it
            }
        }
    }
}

static void loki_link_tx_pump(LokiLink* link) {
    if(link->tx_busy) return;
    if(!link->dtr && !link->host_seen) return;

    size_t n = 0;
    furi_check(furi_mutex_acquire(link->tx_mutex, FuriWaitForever) == FuriStatusOk);
    if(link->tx_len > 0) {
        n = link->tx_len > LOKI_CDC_CHUNK ? LOKI_CDC_CHUNK : link->tx_len;
        memcpy(link->tx_chunk, link->tx_buf, n);
        memmove(link->tx_buf, link->tx_buf + n, link->tx_len - n);
        link->tx_len -= n;
    }
    furi_check(furi_mutex_release(link->tx_mutex) == FuriStatusOk);

    if(n == 0) {
        if(link->tx_last_len == LOKI_CDC_CHUNK) {
            // Zero-length packet terminates a transfer that ended on a full packet.
            link->tx_last_len = 0;
            link->tx_busy = true;
            furi_hal_cdc_send(LOKI_CDC_IF, link->tx_chunk, 0);
        }
        return;
    }
    link->tx_busy = true;
    link->tx_last_len = (uint8_t)n;
    furi_hal_cdc_send(LOKI_CDC_IF, link->tx_chunk, (uint16_t)n);
}

static int32_t loki_link_worker(void* context) {
    LokiLink* link = context;
    bool was_allowed = false;

    uint32_t now = furi_get_tick();
    link->last_status_tick = now;
    link->last_hello_tick = now;
    link->tx_busy = false;
    link->tx_last_len = 0;

    while(true) {
        uint32_t flags = furi_thread_flags_wait(LokiEvtAll, FuriFlagWaitAny, LOKI_WORKER_IDLE_MS);
        if((flags & FuriFlagError) != 0) flags = 0;
        if((flags & LokiEvtStop) != 0) {
            if(link->events.on_stop != NULL) link->events.on_stop(link->events.context);
            break;
        }

        now = furi_get_tick();

        if((flags & LokiEvtRx) != 0) loki_link_drain_rx(link);
        if((flags & LokiEvtTxDone) != 0) link->tx_busy = false;
        if((flags & LokiEvtCtrl) != 0) {
            bool dtr_now = (link->ctrl_lines & (uint8_t)CdcCtrlLineDTR) != 0;
            bool was_dtr = link->dtr;
            link->dtr = dtr_now;
            if(dtr_now && !was_dtr) {
                link->tx_busy = false; // a send from the previous session will never complete
                link->tx_last_len = 0;
                link->last_hello_tick = now;
                link->last_status_tick = now;
                loki_link_send_hello(link);
                loki_link_send_status(link);
            }
            if(link->events.on_link != NULL && dtr_now != was_dtr) {
                link->events.on_link(link->events.context, dtr_now);
            }
        }

        bool allowed = link->dtr || link->host_seen;
        if(allowed && !was_allowed) {
            link->tx_busy = false;
            link->tx_last_len = 0;
        }
        was_allowed = allowed;

        if(allowed && !link->host_seen && (now - link->last_hello_tick >= LOKI_HELLO_RETRY)) {
            link->last_hello_tick = now;
            loki_link_send_hello(link);
        }
        if(allowed &&
           (link->status_dirty || (now - link->last_status_tick >= LOKI_STATUS_PERIOD))) {
            link->last_status_tick = now;
            link->status_dirty = false;
            loki_link_send_status(link);
        }
        if(link->events.on_tick != NULL) link->events.on_tick(link->events.context, now);

        loki_link_tx_pump(link);
    }
    return 0;
}

LokiLink* loki_link_alloc(const LokiLinkEvents* events) {
    LokiLink* link = calloc(1, sizeof(LokiLink));
    furi_check(link != NULL);
    if(events != NULL) link->events = *events;
    link->tx_mutex = furi_mutex_alloc(FuriMutexTypeNormal);
    link->state_mutex = furi_mutex_alloc(FuriMutexTypeNormal);
    furi_check(link->tx_mutex != NULL);
    furi_check(link->state_mutex != NULL);
    loki_sanitize(link->state, sizeof(link->state), "idle");
    link->thread = furi_thread_alloc_ex("LokiLink", LOKI_LINK_STACK, loki_link_worker, link);
    furi_check(link->thread != NULL);
    return link;
}

void loki_link_free(LokiLink* link) {
    if(link == NULL) return;
    loki_link_stop(link);
    if(link->thread != NULL) furi_thread_free(link->thread);
    if(link->tx_mutex != NULL) furi_mutex_free(link->tx_mutex);
    if(link->state_mutex != NULL) furi_mutex_free(link->state_mutex);
    free(link);
}

bool loki_link_start(LokiLink* link) {
    if(link == NULL) return false;
    if(link->running) return true;

    link->thread_id = furi_thread_get_id(link->thread);
    link->dtr = false;
    link->host_seen = false;
    link->usb_connected = false;
    link->ctrl_lines = 0;
    link->tx_busy = false;
    link->tx_last_len = 0;
    link->tx_len = 0;
    link->rx_len = 0;
    link->status_dirty = true;

    furi_hal_usb_unlock();

    // Detach the CLI VCP service so the raw CDC stream is ours.
    CliVcp* vcp = furi_record_open(RECORD_CLI_VCP);
    if(vcp != NULL) {
        cli_vcp_disable(vcp);
        furi_record_close(RECORD_CLI_VCP);
    }

    furi_hal_usb_set_config(&usb_cdc_single, NULL);

    // Start the worker before installing the callbacks: furi_hal_cdc_set_callbacks
    // invokes the state/control-line callbacks synchronously.
    link->running = true;
    furi_thread_start(link->thread);
    furi_hal_cdc_set_callbacks(LOKI_CDC_IF, &loki_cdc_callbacks, link);
    return true;
}

void loki_link_stop(LokiLink* link) {
    if(link == NULL || !link->running) return;
    furi_thread_flags_set(link->thread_id, LokiEvtStop);
    furi_thread_join(link->thread);
    link->running = false;

    furi_hal_cdc_set_callbacks(LOKI_CDC_IF, NULL, NULL);
    furi_hal_usb_set_config(&usb_cdc_single, NULL);

    // Give the VCP back to the CLI shell.
    CliVcp* vcp = furi_record_open(RECORD_CLI_VCP);
    if(vcp != NULL) {
        cli_vcp_enable(vcp);
        furi_record_close(RECORD_CLI_VCP);
    }
}
