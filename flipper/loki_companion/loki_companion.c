// Loki Companion — Flipper Zero application entry point, UI and local radio probes.
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <furi.h>
#include <furi_hal_infrared.h>
#include <furi_hal_nfc.h>
#include <furi_hal_power.h>
#include <furi_hal_rfid.h>

#include <gui/canvas.h>
#include <gui/gui.h>
#include <gui/modules/submenu.h>
#include <gui/view.h>
#include <gui/view_dispatcher.h>
#include <input/input.h>
#include <notification/notification.h>
#include <notification/notification_messages.h>

#include <lib/subghz/devices/cc1101_int/cc1101_int_interconnect.h>
#include <lib/subghz/devices/devices.h>

#include "loki_link.h"
#include "loki_protocol.h"

#define LOKI_RADIO_WINDOW_MS   6000u
#define LOKI_PET_WINDOW_MS     1500u
#define LOKI_EVENT_COOLDOWN_MS 900u
#define LOKI_SUBGHZ_FREQ       433920000u
#define LOKI_SUBGHZ_RSSI_DBM   (-78.0f)
#define LOKI_BATTERY_MS        2000u
#define LOKI_UI_TICK_MS        200u
#define LOKI_IR_TIMEOUT_US     600000u

typedef enum {
    LokiViewIdStatus = 0,
    LokiViewIdMenu = 1,
} LokiViewId;

typedef enum {
    LokiMenuScan = 0,
    LokiMenuSubGhz,
    LokiMenuNfc,
    LokiMenuIr,
    LokiMenuRfid,
    LokiMenuFeed,
    LokiMenuPlay,
    LokiMenuSync,
    LokiMenuPing,
    LokiMenuBack,
} LokiMenuItem;

typedef enum {
    LokiProbeNone = 0,
    LokiProbeSubGhz = (1u << 0),
    LokiProbeNfc = (1u << 1),
    LokiProbeRfid = (1u << 2),
    LokiProbeIr = (1u << 3),
    LokiProbeScan = LokiProbeSubGhz | LokiProbeNfc | LokiProbeRfid,
} LokiProbeMask;

typedef struct {
    bool linked;
    bool host_ready;
    uint8_t battery;
    bool charging;
    char state[LOKI_STATE_MAX];
    uint32_t events;
    uint32_t rx_cmds;
    uint32_t tx_cmds;
    uint32_t acks_ok;
    uint32_t acks_err;
    char last_event[48];
    char last_cmd[48];
    char message[48];
    uint32_t message_until;
} LokiStatusModel;

typedef struct LokiApp LokiApp;

struct LokiApp {
    Gui* gui;
    ViewDispatcher* dispatcher;
    View* status_view;
    Submenu* submenu;
    NotificationApp* notifications;
    LokiLink* link;
    FuriMutex* mutex;
    LokiViewId current_view;

    // Shared between the UI thread and the link worker (guarded by mutex)
    bool linked;
    bool host_ready;
    uint8_t battery;
    bool charging;
    char state[LOKI_STATE_MAX];
    uint32_t event_count;
    uint32_t rx_cmd_count;
    uint32_t tx_cmd_count;
    uint32_t ack_ok_count;
    uint32_t ack_err_count;
    char last_event[48];
    char last_cmd[48];
    char message[48];
    uint32_t message_until;
    char request_kind[LOKI_ACTION_MAX];
    uint32_t request_serial;
    unsigned next_cmd_id;
    unsigned next_event_id;

    // Worker thread only
    uint32_t handled_serial;
    char activity_kind[LOKI_ACTION_MAX];
    uint32_t activity_until;
    LokiProbeMask probe_mask;
    const SubGhzDevice* subghz;
    bool subghz_up;
    bool nfc_up;
    bool rfid_up;
    bool ir_up;
    volatile uint32_t ir_edges;
    volatile bool ir_burst;
    uint32_t last_emit_subghz;
    uint32_t last_emit_nfc;
    uint32_t last_emit_rfid;
    uint32_t last_emit_ir;
    uint32_t last_battery_tick;
    bool subghz_inited;
};

/* ---------- small helpers ---------- */

static void loki_strcpy(char* dst, size_t dst_sz, const char* src) {
    if(dst_sz == 0) return;
    size_t i = 0;
    if(src != NULL) {
        for(; src[i] != '\0' && i + 1 < dst_sz; i++) dst[i] = src[i];
    }
    dst[i] = '\0';
}

static void loki_lower(char* text) {
    for(; text != NULL && *text != '\0'; text++) {
        *text = (char)tolower((unsigned char)*text);
    }
}

static void loki_feedback(LokiApp* app, bool positive) {
    if(app->notifications == NULL) return;
    notification_message(
        app->notifications, positive ? &sequence_blink_green_100 : &sequence_blink_red_100);
    notification_message(app->notifications, &sequence_single_vibro);
}

/* ---------- shared state updates (any thread) ---------- */

static void loki_set_state(LokiApp* app, const char* state) {
    char snapshot[LOKI_STATE_MAX];
    uint8_t battery;
    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    loki_sanitize(app->state, sizeof(app->state), state);
    memcpy(snapshot, app->state, sizeof(snapshot));
    battery = app->battery;
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
    loki_link_publish_status(app->link, snapshot, battery);
}

static void loki_request_activity(LokiApp* app, const char* kind) {
    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    loki_sanitize(app->request_kind, sizeof(app->request_kind), kind);
    app->request_serial++;
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
    loki_link_wake(app->link);
}

static void loki_emit_event(LokiApp* app, const char* kind, const char* name) {
    unsigned id;
    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    id = app->next_event_id++;
    if(app->next_event_id == 0) app->next_event_id = 1;
    app->event_count++;
    snprintf(app->last_event, sizeof(app->last_event), "%s %s #%u", kind, name, id);
    app->message_until = furi_get_tick() + 1500;
    snprintf(app->message, sizeof(app->message), "evt %s #%u", kind, id);
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
    loki_link_send_event(app->link, kind, name, id);
    loki_feedback(app, true);
}

/* ---------- radio probes (worker thread only) ---------- */

static void loki_ir_capture_cb(void* context, bool level, uint32_t duration) {
    UNUSED(level);
    UNUSED(duration);
    LokiApp* app = context;
    app->ir_edges++;
}

static void loki_ir_timeout_cb(void* context) {
    LokiApp* app = context;
    if(app->ir_edges > 0) {
        app->ir_edges = 0;
        app->ir_burst = true;
    }
}

static bool loki_probe_subghz_start(LokiApp* app) {
    if(!app->subghz_inited) return false;
    app->subghz = subghz_devices_get_by_name(SUBGHZ_DEVICE_CC1101_INT_NAME);
    if(app->subghz == NULL) return false;
    // begin() is a no-op (NULL) for the internal CC1101; external boards need it.
    subghz_devices_begin(app->subghz);
    subghz_devices_reset(app->subghz);
    subghz_devices_idle(app->subghz);
    subghz_devices_load_preset(app->subghz, FuriHalSubGhzPresetOok650Async, NULL);
    subghz_devices_set_frequency(app->subghz, LOKI_SUBGHZ_FREQ);
    subghz_devices_set_rx(app->subghz);
    app->subghz_up = true;
    return true;
}

static bool loki_probe_nfc_start(LokiApp* app) {
    if(furi_hal_nfc_acquire() != FuriHalNfcErrorNone) return false;
    if(furi_hal_nfc_field_detect_start() != FuriHalNfcErrorNone) {
        furi_hal_nfc_release();
        return false;
    }
    app->nfc_up = true;
    return true;
}

static void loki_probe_rfid_start(LokiApp* app) {
    furi_hal_rfid_field_detect_start();
    app->rfid_up = true;
}

static void loki_probe_ir_start(LokiApp* app) {
    furi_hal_infrared_async_rx_set_capture_isr_callback(loki_ir_capture_cb, app);
    furi_hal_infrared_async_rx_set_timeout_isr_callback(loki_ir_timeout_cb, app);
    app->ir_edges = 0;
    app->ir_burst = false;
    furi_hal_infrared_async_rx_start();
    furi_hal_infrared_async_rx_set_timeout(LOKI_IR_TIMEOUT_US);
    app->ir_up = true;
}

static void loki_probe_stop(LokiApp* app) {
    if(app->nfc_up) {
        furi_hal_nfc_field_detect_stop();
        furi_hal_nfc_release();
        app->nfc_up = false;
    }
    if(app->rfid_up) {
        furi_hal_rfid_field_detect_stop();
        app->rfid_up = false;
    }
    if(app->ir_up) {
        furi_hal_infrared_async_rx_set_timeout_isr_callback(NULL, NULL);
        furi_hal_infrared_async_rx_set_capture_isr_callback(NULL, NULL);
        furi_hal_infrared_async_rx_stop();
        app->ir_up = false;
    }
    if(app->subghz_up) {
        if(app->subghz != NULL) {
            subghz_devices_idle(app->subghz);
            subghz_devices_sleep(app->subghz);
            subghz_devices_end(app->subghz);
        }
        app->subghz_up = false;
    }
    app->probe_mask = LokiProbeNone;
}

static void loki_probe_start(LokiApp* app, LokiProbeMask mask) {
    app->probe_mask = LokiProbeNone;
    if((mask & LokiProbeSubGhz) != 0 && loki_probe_subghz_start(app)) {
        app->probe_mask |= LokiProbeSubGhz;
    }
    if((mask & LokiProbeNfc) != 0 && loki_probe_nfc_start(app)) {
        app->probe_mask |= LokiProbeNfc;
    }
    if((mask & LokiProbeRfid) != 0) {
        loki_probe_rfid_start(app);
        app->probe_mask |= LokiProbeRfid;
    }
    if((mask & LokiProbeIr) != 0) {
        loki_probe_ir_start(app);
        app->probe_mask |= LokiProbeIr;
    }
}

static void loki_probe_sample(LokiApp* app, uint32_t now) {
    if((app->probe_mask & LokiProbeSubGhz) != 0 && app->subghz_up) {
        if(now - app->last_emit_subghz >= LOKI_EVENT_COOLDOWN_MS) {
            float rssi = subghz_devices_get_rssi(app->subghz);
            if(rssi > LOKI_SUBGHZ_RSSI_DBM) {
                app->last_emit_subghz = now;
                loki_emit_event(app, "subghz", "SubGHz-433");
            }
        }
    }
    if((app->probe_mask & LokiProbeNfc) != 0 && app->nfc_up) {
        if(now - app->last_emit_nfc >= LOKI_EVENT_COOLDOWN_MS && furi_hal_nfc_field_is_present()) {
            app->last_emit_nfc = now;
            loki_emit_event(app, "nfc", "NFC-Field");
        }
    }
    if((app->probe_mask & LokiProbeRfid) != 0 && app->rfid_up) {
        if(now - app->last_emit_rfid >= LOKI_EVENT_COOLDOWN_MS) {
            uint32_t freq = 0;
            if(furi_hal_rfid_field_is_present(&freq)) {
                char name[24];
                if(freq >= 1000u) {
                    snprintf(name, sizeof(name), "RFID-%lukHz", (unsigned long)(freq / 1000u));
                } else {
                    snprintf(name, sizeof(name), "RFID-%luHz", (unsigned long)freq);
                }
                app->last_emit_rfid = now;
                loki_emit_event(app, "rfid", name);
            }
        }
    }
    if((app->probe_mask & LokiProbeIr) != 0 && app->ir_up) {
        if(app->ir_burst) {
            app->ir_burst = false;
            if(now - app->last_emit_ir >= LOKI_EVENT_COOLDOWN_MS) {
                app->last_emit_ir = now;
                loki_emit_event(app, "ir", "IR-Signal");
            }
        }
    }
}

static void loki_begin_activity(LokiApp* app, const char* kind, uint32_t now) {
    loki_probe_stop(app);
    loki_strcpy(app->activity_kind, sizeof(app->activity_kind), kind);
    app->activity_until = 0;

    LokiProbeMask mask = LokiProbeNone;
    const char* state = "idle";
    uint32_t window = LOKI_PET_WINDOW_MS;

    if(strcmp(kind, "scan") == 0) {
        mask = LokiProbeScan;
        state = "scanning";
        window = LOKI_RADIO_WINDOW_MS;
    } else if(strcmp(kind, "subghz") == 0) {
        mask = LokiProbeSubGhz;
        state = "subghz";
        window = LOKI_RADIO_WINDOW_MS;
    } else if(strcmp(kind, "nfc") == 0) {
        mask = LokiProbeNfc;
        state = "nfc";
        window = LOKI_RADIO_WINDOW_MS;
    } else if(strcmp(kind, "rfid") == 0) {
        mask = LokiProbeRfid;
        state = "rfid";
        window = LOKI_RADIO_WINDOW_MS;
    } else if(strcmp(kind, "ir") == 0) {
        mask = LokiProbeIr;
        state = "ir";
        window = LOKI_RADIO_WINDOW_MS;
    } else if(strcmp(kind, "feed") == 0) {
        state = "feed";
    } else if(strcmp(kind, "play") == 0) {
        state = "play";
    } else if(strcmp(kind, "sync") == 0) {
        state = "sync";
    } else if(strcmp(kind, "ping") == 0 || strcmp(kind, "status") == 0) {
        state = "ping";
    } else {
        app->activity_kind[0] = '\0';
        return;
    }

    app->activity_until = now + window;
    if(mask != LokiProbeNone) loki_probe_start(app, mask);
    loki_set_state(app, state);
}

/* ---------- link callbacks (worker thread) ---------- */

static void loki_on_host_hello(void* context, const char* fw) {
    UNUSED(fw);
    LokiApp* app = context;
    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    app->linked = true;
    app->message_until = furi_get_tick() + 2000;
    snprintf(app->message, sizeof(app->message), "hello from loki");
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
    loki_feedback(app, true);
}

static void loki_on_host_ack(void* context, unsigned id, bool ok) {
    LokiApp* app = context;
    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    app->linked = true;
    if(ok) {
        app->ack_ok_count++;
    } else {
        app->ack_err_count++;
    }
    snprintf(app->last_cmd, sizeof(app->last_cmd), "ack #%u %s", id, ok ? "ok" : "err");
    app->message_until = furi_get_tick() + 2000;
    snprintf(app->message, sizeof(app->message), "ack #%u %s", id, ok ? "ok" : "err");
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
    loki_feedback(app, ok);
}

static void loki_on_host_link(void* context, bool host_ready) {
    LokiApp* app = context;
    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    app->host_ready = host_ready;
    app->message_until = furi_get_tick() + 2000;
    snprintf(app->message, sizeof(app->message), host_ready ? "host connected" : "host closed");
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
}

static bool loki_on_host_cmd(void* context, const char* action, unsigned id) {
    LokiApp* app = context;
    char act[LOKI_ACTION_MAX];
    loki_sanitize(act, sizeof(act), action);
    loki_lower(act);

    bool known = strcmp(act, "scan") == 0 || strcmp(act, "subghz") == 0 ||
                 strcmp(act, "nfc") == 0 || strcmp(act, "ir") == 0 || strcmp(act, "rfid") == 0 ||
                 strcmp(act, "feed") == 0 || strcmp(act, "play") == 0 || strcmp(act, "sync") == 0 ||
                 strcmp(act, "ping") == 0 || strcmp(act, "status") == 0;

    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    app->linked = true;
    app->rx_cmd_count++;
    snprintf(app->last_cmd, sizeof(app->last_cmd), "rx %s #%u", act, id);
    app->message_until = furi_get_tick() + 2000;
    snprintf(app->message, sizeof(app->message), known ? "cmd %s #%u" : "cmd %s #%u?", act, id);
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);

    if(!known) return false;

    if(strcmp(act, "sync") == 0) {
        loki_link_send_hello(app->link);
        loki_link_send_status(app->link);
    } else if(strcmp(act, "ping") == 0 || strcmp(act, "status") == 0) {
        loki_link_send_status(app->link);
    }
    loki_request_activity(app, act);
    loki_feedback(app, true);
    return true;
}

static void loki_on_tick(void* context, uint32_t now) {
    LokiApp* app = context;

    // Pick up activity requests from the menu or from a host CMD.
    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    uint32_t serial = app->request_serial;
    char kind[LOKI_ACTION_MAX];
    memcpy(kind, app->request_kind, sizeof(kind));
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);

    if(serial != app->handled_serial) {
        app->handled_serial = serial;
        loki_begin_activity(app, kind, now);
    }

    // End the current activity when its window closes.
    if(app->activity_until != 0 && (int32_t)(now - app->activity_until) >= 0) {
        loki_probe_stop(app);
        app->activity_kind[0] = '\0';
        app->activity_until = 0;
        loki_set_state(app, "idle");
    }

    if(app->probe_mask != LokiProbeNone) loki_probe_sample(app, now);

    if(now - app->last_battery_tick >= LOKI_BATTERY_MS) {
        app->last_battery_tick = now;
        uint8_t pct = furi_hal_power_get_pct();
        bool charging = furi_hal_power_is_charging();
        char snapshot[LOKI_STATE_MAX];
        furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
        app->battery = pct;
        app->charging = charging;
        memcpy(snapshot, app->state, sizeof(snapshot));
        furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
        loki_link_publish_status(app->link, snapshot, pct);
    }
}

// Runs on the link worker thread as it exits: drop any radio probe the last
// activity left running so the NFC HAL lock, RFID/IR timers and the Sub-GHz
// radio are released before the app frees itself.
static void loki_on_link_stop(void* context) {
    LokiApp* app = context;
    loki_probe_stop(app);
    app->activity_kind[0] = '\0';
    app->activity_until = 0;
}

/* ---------- UI ---------- */

static void loki_app_refresh(LokiApp* app) {
    with_view_model(
        app->status_view,
        LokiStatusModel* model,
        {
            furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
            model->linked = app->linked;
            model->host_ready = app->host_ready;
            model->battery = app->battery;
            model->charging = app->charging;
            memcpy(model->state, app->state, sizeof(model->state));
            model->events = app->event_count;
            model->rx_cmds = app->rx_cmd_count;
            model->tx_cmds = app->tx_cmd_count;
            model->acks_ok = app->ack_ok_count;
            model->acks_err = app->ack_err_count;
            memcpy(model->last_event, app->last_event, sizeof(model->last_event));
            memcpy(model->last_cmd, app->last_cmd, sizeof(model->last_cmd));
            memcpy(model->message, app->message, sizeof(model->message));
            model->message_until = app->message_until;
            furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
        },
        true);
}

static void loki_status_draw(Canvas* canvas, void* view_model) {
    LokiStatusModel* model = view_model;
    char line[64];

    canvas_clear(canvas);
    canvas_set_color(canvas, ColorBlack);

    canvas_set_font(canvas, FontPrimary);
    canvas_draw_str(canvas, 2, 10, "LOKI");

    canvas_set_font(canvas, FontSecondary);
    if(model->linked) {
        canvas_draw_disc(canvas, 46, 6, 2);
        canvas_draw_str(canvas, 51, 10, "LINK");
    } else if(model->host_ready) {
        canvas_draw_circle(canvas, 46, 6, 2);
        canvas_draw_str(canvas, 51, 10, "WAIT");
    } else {
        canvas_draw_str(canvas, 44, 10, "unlinked");
    }

    snprintf(line, sizeof(line), "%u%%%s", (unsigned)model->battery, model->charging ? "+" : "");
    canvas_draw_str_aligned(canvas, 126, 10, AlignRight, AlignBottom, line);

    snprintf(line, sizeof(line), "state %s", model->state[0] ? model->state : "idle");
    canvas_draw_str(canvas, 2, 21, line);

    snprintf(
        line,
        sizeof(line),
        "e%lu c%lu a%lu/%lu",
        (unsigned long)model->events,
        (unsigned long)model->rx_cmds,
        (unsigned long)model->acks_ok,
        (unsigned long)model->acks_err);
    canvas_draw_str(canvas, 2, 31, line);

    snprintf(line, sizeof(line), "E %s", model->last_event[0] ? model->last_event : "-");
    canvas_draw_str(canvas, 2, 41, line);

    snprintf(line, sizeof(line), "C %s", model->last_cmd[0] ? model->last_cmd : "-");
    canvas_draw_str(canvas, 2, 51, line);

    if(furi_get_tick() < model->message_until && model->message[0] != '\0') {
        canvas_draw_str(canvas, 2, 61, model->message);
    } else {
        canvas_draw_str(canvas, 2, 61, "OK menu  BACK exit");
    }
}

static void loki_app_show_status(LokiApp* app);

static void loki_app_show_menu(LokiApp* app) {
    app->current_view = LokiViewIdMenu;
    submenu_set_selected_item(app->submenu, LokiMenuScan);
    view_dispatcher_switch_to_view(app->dispatcher, LokiViewIdMenu);
}

static void loki_app_show_status(LokiApp* app) {
    app->current_view = LokiViewIdStatus;
    view_dispatcher_switch_to_view(app->dispatcher, LokiViewIdStatus);
    loki_app_refresh(app);
}

static void loki_menu_action(LokiApp* app, const char* action) {
    unsigned id;
    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    id = app->next_cmd_id++;
    if(app->next_cmd_id == 0) app->next_cmd_id = 1;
    app->tx_cmd_count++;
    snprintf(app->last_cmd, sizeof(app->last_cmd), "tx %s #%u", action, id);
    app->message_until = furi_get_tick() + 2000;
    snprintf(app->message, sizeof(app->message), "cmd %s #%u", action, id);
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);

    loki_link_send_cmd(app->link, action, id);
    if(strcmp(action, "sync") == 0) {
        loki_link_send_hello(app->link);
        loki_link_send_status(app->link);
    } else if(strcmp(action, "ping") == 0) {
        loki_link_send_status(app->link);
    }
    loki_request_activity(app, action);
    loki_feedback(app, true);
    loki_app_show_status(app);
}

static void loki_menu_cb(void* context, uint32_t index) {
    LokiApp* app = context;
    switch((LokiMenuItem)index) {
    case LokiMenuScan:
        loki_menu_action(app, "scan");
        break;
    case LokiMenuSubGhz:
        loki_menu_action(app, "subghz");
        break;
    case LokiMenuNfc:
        loki_menu_action(app, "nfc");
        break;
    case LokiMenuIr:
        loki_menu_action(app, "ir");
        break;
    case LokiMenuRfid:
        loki_menu_action(app, "rfid");
        break;
    case LokiMenuFeed:
        loki_menu_action(app, "feed");
        break;
    case LokiMenuPlay:
        loki_menu_action(app, "play");
        break;
    case LokiMenuSync:
        loki_menu_action(app, "sync");
        break;
    case LokiMenuPing:
        loki_menu_action(app, "ping");
        break;
    case LokiMenuBack:
        loki_app_show_status(app);
        break;
    default:
        break;
    }
}

static bool loki_status_input_cb(InputEvent* event, void* context) {
    LokiApp* app = context;
    if(event->type != InputTypeShort) return false;
    if(event->key == InputKeyOk) {
        loki_app_show_menu(app);
        return true;
    }
    if(event->key == InputKeyLeft) {
        loki_menu_action(app, "feed");
        return true;
    }
    if(event->key == InputKeyRight) {
        loki_menu_action(app, "play");
        return true;
    }
    return false;
}

static bool loki_navigation_cb(void* context) {
    LokiApp* app = context;
    if(app->current_view == LokiViewIdMenu) {
        loki_app_show_status(app);
        return true;
    }
    view_dispatcher_stop(app->dispatcher);
    return true;
}

static void loki_ui_tick_cb(void* context) {
    LokiApp* app = context;
    if(app->current_view == LokiViewIdStatus) loki_app_refresh(app);
}

/* ---------- app lifecycle ---------- */

static LokiApp* loki_app_alloc(void) {
    LokiApp* app = calloc(1, sizeof(LokiApp));
    furi_check(app != NULL);
    app->mutex = furi_mutex_alloc(FuriMutexTypeNormal);
    furi_check(app->mutex != NULL);
    loki_sanitize(app->state, sizeof(app->state), "idle");
    app->battery = furi_hal_power_get_pct();
    app->next_cmd_id = 1;
    app->next_event_id = 1;
    app->last_battery_tick = furi_get_tick();
    app->current_view = LokiViewIdStatus;

    app->notifications = furi_record_open(RECORD_NOTIFICATION);
    app->gui = furi_record_open(RECORD_GUI);

    app->dispatcher = view_dispatcher_alloc();
    view_dispatcher_set_event_callback_context(app->dispatcher, app);
    view_dispatcher_set_navigation_event_callback(app->dispatcher, loki_navigation_cb);
    view_dispatcher_set_tick_event_callback(app->dispatcher, loki_ui_tick_cb, LOKI_UI_TICK_MS);

    app->status_view = view_alloc();
    view_set_context(app->status_view, app);
    view_allocate_model(app->status_view, ViewModelTypeLocking, sizeof(LokiStatusModel));
    view_set_draw_callback(app->status_view, loki_status_draw);
    view_set_input_callback(app->status_view, loki_status_input_cb);
    view_dispatcher_add_view(app->dispatcher, LokiViewIdStatus, app->status_view);

    app->submenu = submenu_alloc();
    submenu_set_header(app->submenu, "Loki Companion");
    submenu_add_item(app->submenu, "Scan", LokiMenuScan, loki_menu_cb, app);
    submenu_add_item(app->submenu, "Sub-GHz", LokiMenuSubGhz, loki_menu_cb, app);
    submenu_add_item(app->submenu, "NFC", LokiMenuNfc, loki_menu_cb, app);
    submenu_add_item(app->submenu, "IR", LokiMenuIr, loki_menu_cb, app);
    submenu_add_item(app->submenu, "RFID", LokiMenuRfid, loki_menu_cb, app);
    submenu_add_item(app->submenu, "Feed", LokiMenuFeed, loki_menu_cb, app);
    submenu_add_item(app->submenu, "Play", LokiMenuPlay, loki_menu_cb, app);
    submenu_add_item(app->submenu, "Sync", LokiMenuSync, loki_menu_cb, app);
    submenu_add_item(app->submenu, "Status / Ping", LokiMenuPing, loki_menu_cb, app);
    submenu_add_item(app->submenu, "Back", LokiMenuBack, loki_menu_cb, app);
    view_dispatcher_add_view(app->dispatcher, LokiViewIdMenu, submenu_get_view(app->submenu));
    view_dispatcher_attach_to_gui(app->dispatcher, app->gui, ViewDispatcherTypeFullscreen);

    subghz_devices_init();
    app->subghz_inited = true;

    LokiLinkEvents events = {
        .context = app,
        .on_cmd = loki_on_host_cmd,
        .on_ack = loki_on_host_ack,
        .on_hello = loki_on_host_hello,
        .on_link = loki_on_host_link,
        .on_stop = loki_on_link_stop,
        .on_tick = loki_on_tick,
    };
    app->link = loki_link_alloc(&events);
    furi_check(app->link != NULL);
    return app;
}

static void loki_app_free(LokiApp* app) {
    if(app == NULL) return;
    loki_link_free(app->link);
    if(app->subghz_inited) subghz_devices_deinit();
    view_dispatcher_remove_view(app->dispatcher, LokiViewIdStatus);
    view_dispatcher_remove_view(app->dispatcher, LokiViewIdMenu);
    view_dispatcher_free(app->dispatcher);
    view_free(app->status_view);
    submenu_free(app->submenu);
    furi_record_close(RECORD_GUI);
    furi_record_close(RECORD_NOTIFICATION);
    furi_mutex_free(app->mutex);
    free(app);
}

int32_t loki_companion_app(void* p) {
    UNUSED(p);
    LokiApp* app = loki_app_alloc();

    loki_link_start(app->link);
    loki_link_publish_status(app->link, "idle", app->battery);
    loki_app_show_status(app);
    view_dispatcher_run(app->dispatcher);

    loki_link_stop(app->link);
    loki_app_free(app);
    return 0;
}
