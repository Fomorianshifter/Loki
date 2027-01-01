#!/usr/bin/env bash
# Build the Loki Companion Flipper Zero application (flipper/loki_companion).
#
#   tools/build_fap.sh           build dist/loki_companion.fap with ufbt when the
#                                SDK is available, otherwise syntax-check the C
#   tools/build_fap.sh --check   host syntax check + protocol self-test only
#   tools/build_fap.sh --clean   remove dist/ before building
#   tools/build_fap.sh --help
#
# Exit codes: 0 built / checks passed, 1 build or check failed, 2 usage error.
set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
APP="$ROOT/flipper/loki_companion"
FAP="$APP/dist/loki_companion.fap"

usage() {
    sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'
}

MODE=build
CLEAN=0
for arg in "$@"; do
    case "$arg" in
        --check) MODE=check ;;
        --clean) CLEAN=1 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "build_fap: unknown option: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

if [ "$MODE" = build ] && [ "$CLEAN" = 1 ]; then rm -rf "$APP/dist"; fi
if [ ! -f "$APP/application.fam" ]; then
    echo "build_fap: application.fam not found in $APP" >&2
    exit 1
fi

find_cc() {
    local c t
    for c in "${CC:-}" cc gcc clang; do
        [ -n "$c" ] || continue
        if command -v "$c" >/dev/null 2>&1; then command -v "$c"; return 0; fi
    done
    # Host compilers bundled with MSYS2/MinGW on Windows are often not on PATH.
    for t in /ucrt64/bin/gcc.exe /mingw64/bin/gcc.exe \
             /c/msys64/ucrt64/bin/gcc.exe /c/msys64/mingw64/bin/gcc.exe \
             /c/msys64/clang64/bin/clang.exe /c/msys64/usr/bin/gcc.exe \
             /c/msys2/ucrt64/bin/gcc.exe /c/msys2/mingw64/bin/gcc.exe; do
        if [ -x "$t" ]; then echo "$t"; return 0; fi
    done
    if command -v arm-none-eabi-gcc >/dev/null 2>&1; then
        command -v arm-none-eabi-gcc; return 0
    fi
    for t in "$HOME"/.ufbt/toolchain/current/bin/arm-none-eabi-gcc \
             "$HOME"/.ufbt/toolchain/*/bin/arm-none-eabi-gcc \
             "$HOME"/.ufbt/toolchain/*/bin/arm-none-eabi-gcc.exe; do
        if [ -x "$t" ]; then echo "$t"; return 0; fi
    done
    return 1
}

write_shim() {
    local shim="$1"
    mkdir -p "$shim/gui/modules" "$shim/input" "$shim/notification" "$shim/cli" "$shim/toolbox" \
             "$shim/lib/subghz/devices/cc1101_int"
    cat > "$shim/loki_shim.h" <<'LOKI_SHIM_EOF'
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define UNUSED(x) ((void)(x))
#define furi_check(x) ((void)(x))

typedef enum { FuriStatusOk = 0 } FuriStatus;
typedef enum {
    FuriFlagWaitAny = 0x00000000U,
    FuriFlagError = 0x80000000U,
    FuriWaitForever = 0xFFFFFFFFU,
} FuriFlag;
typedef enum { FuriMutexTypeNormal = 0 } FuriMutexType;

typedef struct FuriThread FuriThread;
typedef struct FuriMutex FuriMutex;
typedef void* FuriThreadId;
typedef int32_t (*FuriThreadCallback)(void* context);

FuriThread* furi_thread_alloc_ex(
    const char* name,
    uint32_t stack_size,
    FuriThreadCallback callback,
    void* context);
void furi_thread_start(FuriThread* thread);
bool furi_thread_join(FuriThread* thread);
void furi_thread_free(FuriThread* thread);
FuriThreadId furi_thread_get_id(FuriThread* thread);
uint32_t furi_thread_flags_set(FuriThreadId thread_id, uint32_t flags);
uint32_t furi_thread_flags_wait(uint32_t flags, uint32_t options, uint32_t timeout);
uint32_t furi_get_tick(void);
FuriMutex* furi_mutex_alloc(FuriMutexType type);
void furi_mutex_free(FuriMutex* instance);
FuriStatus furi_mutex_acquire(FuriMutex* instance, uint32_t timeout);
FuriStatus furi_mutex_release(FuriMutex* instance);

void* furi_record_open(const char* name);
void furi_record_close(const char* name);
#define RECORD_GUI "gui"
#define RECORD_NOTIFICATION "notification"
#define RECORD_CLI_VCP "cli_vcp"

/* usb cdc */
typedef struct FuriHalUsbInterface FuriHalUsbInterface;
extern FuriHalUsbInterface usb_cdc_single;
typedef enum { CdcStateDisconnected = 0, CdcStateConnected = 1 } CdcState;
typedef enum { CdcCtrlLineDTR = (1 << 0), CdcCtrlLineRTS = (1 << 1) } CdcCtrlLine;
typedef struct usb_cdc_line_coding {
    uint32_t dwDTERate;
    uint8_t bCharFormat;
    uint8_t bParityType;
    uint8_t bDataBits;
} usb_cdc_line_coding;
typedef struct {
    void (*tx_ep_callback)(void* context);
    void (*rx_ep_callback)(void* context);
    void (*state_callback)(void* context, CdcState state);
    void (*ctrl_line_callback)(void* context, CdcCtrlLine lines);
    void (*config_callback)(void* context, struct usb_cdc_line_coding* config);
} CdcCallbacks;
void furi_hal_usb_unlock(void);
bool furi_hal_usb_set_config(FuriHalUsbInterface* new_if, void* ctx);
void furi_hal_cdc_set_callbacks(uint8_t if_num, CdcCallbacks* cb, void* context);
void furi_hal_cdc_send(uint8_t if_num, uint8_t* buf, uint16_t len);
int32_t furi_hal_cdc_receive(uint8_t if_num, uint8_t* buf, uint16_t max_len);

/* cli vcp */
typedef struct CliVcp CliVcp;
void cli_vcp_enable(CliVcp* cli_vcp);
void cli_vcp_disable(CliVcp* cli_vcp);

/* version / power */
const char* version_get_version(const void* v);
uint8_t furi_hal_power_get_pct(void);
bool furi_hal_power_is_charging(void);

/* nfc */
typedef enum { FuriHalNfcErrorNone = 0 } FuriHalNfcError;
FuriHalNfcError furi_hal_nfc_acquire(void);
FuriHalNfcError furi_hal_nfc_release(void);
FuriHalNfcError furi_hal_nfc_field_detect_start(void);
FuriHalNfcError furi_hal_nfc_field_detect_stop(void);
bool furi_hal_nfc_field_is_present(void);

/* rfid */
void furi_hal_rfid_field_detect_start(void);
void furi_hal_rfid_field_detect_stop(void);
bool furi_hal_rfid_field_is_present(uint32_t* frequency);

/* infrared */
typedef void (*FuriHalInfraredRxCaptureCallback)(void* ctx, bool level, uint32_t duration);
typedef void (*FuriHalInfraredRxTimeoutCallback)(void* ctx);
void furi_hal_infrared_async_rx_start(void);
void furi_hal_infrared_async_rx_stop(void);
void furi_hal_infrared_async_rx_set_timeout(uint32_t timeout_us);
void furi_hal_infrared_async_rx_set_capture_isr_callback(
    FuriHalInfraredRxCaptureCallback callback,
    void* ctx);
void furi_hal_infrared_async_rx_set_timeout_isr_callback(
    FuriHalInfraredRxTimeoutCallback callback,
    void* ctx);

/* subghz */
typedef enum { FuriHalSubGhzPresetOok650Async = 2 } FuriHalSubGhzPreset;
typedef struct SubGhzDevice SubGhzDevice;
#define SUBGHZ_DEVICE_CC1101_INT_NAME "cc1101_int"
void subghz_devices_init(void);
void subghz_devices_deinit(void);
const SubGhzDevice* subghz_devices_get_by_name(const char* device_name);
bool subghz_devices_begin(const SubGhzDevice* device);
void subghz_devices_end(const SubGhzDevice* device);
void subghz_devices_reset(const SubGhzDevice* device);
void subghz_devices_idle(const SubGhzDevice* device);
void subghz_devices_sleep(const SubGhzDevice* device);
void subghz_devices_load_preset(const SubGhzDevice* device, FuriHalSubGhzPreset preset, uint8_t* preset_data);
uint32_t subghz_devices_set_frequency(const SubGhzDevice* device, uint32_t frequency);
void subghz_devices_set_rx(const SubGhzDevice* device);
float subghz_devices_get_rssi(const SubGhzDevice* device);

/* gui / input / notification */
typedef struct Canvas Canvas;
typedef struct Gui Gui;
typedef struct View View;
typedef struct ViewDispatcher ViewDispatcher;
typedef struct Submenu Submenu;
typedef struct NotificationApp NotificationApp;
typedef struct NotificationSequence NotificationSequence;

typedef enum { ColorWhite = 0, ColorBlack = 1, ColorXOR = 2 } Color;
typedef enum { FontPrimary, FontSecondary, FontKeyboard, FontBigNumbers } Font;
typedef enum { AlignLeft, AlignRight, AlignTop, AlignBottom, AlignCenter } Align;
typedef enum { ViewModelTypeNone, ViewModelTypeLockFree, ViewModelTypeLocking } ViewModelType;
typedef enum { ViewDispatcherTypeDesktop, ViewDispatcherTypeWindow, ViewDispatcherTypeFullscreen } ViewDispatcherType;
typedef enum {
    InputKeyUp,
    InputKeyDown,
    InputKeyRight,
    InputKeyLeft,
    InputKeyOk,
    InputKeyBack,
} InputKey;
typedef enum { InputTypePress, InputTypeRelease, InputTypeShort, InputTypeLong, InputTypeRepeat } InputType;
typedef struct InputEvent {
    InputKey key;
    InputType type;
} InputEvent;

typedef void (*ViewDrawCallback)(Canvas* canvas, void* model);
typedef bool (*ViewInputCallback)(InputEvent* event, void* context);
typedef bool (*ViewDispatcherNavigationEventCallback)(void* context);
typedef void (*ViewDispatcherTickEventCallback)(void* context);
typedef void (*SubmenuItemCallback)(void* context, uint32_t index);

void canvas_clear(Canvas* canvas);
void canvas_set_color(Canvas* canvas, Color color);
void canvas_set_font(Canvas* canvas, Font font);
void canvas_draw_str(Canvas* canvas, int32_t x, int32_t y, const char* str);
void canvas_draw_str_aligned(
    Canvas* canvas,
    int32_t x,
    int32_t y,
    Align horizontal,
    Align vertical,
    const char* str);
void canvas_draw_disc(Canvas* canvas, int32_t x, int32_t y, size_t radius);
void canvas_draw_circle(Canvas* canvas, int32_t x, int32_t y, size_t radius);

ViewDispatcher* view_dispatcher_alloc(void);
void view_dispatcher_free(ViewDispatcher* view_dispatcher);
void view_dispatcher_set_event_callback_context(ViewDispatcher* view_dispatcher, void* context);
void view_dispatcher_set_navigation_event_callback(
    ViewDispatcher* view_dispatcher,
    ViewDispatcherNavigationEventCallback callback);
void view_dispatcher_set_tick_event_callback(
    ViewDispatcher* view_dispatcher,
    ViewDispatcherTickEventCallback callback,
    uint32_t tick_period);
void view_dispatcher_attach_to_gui(ViewDispatcher* view_dispatcher, Gui* gui, ViewDispatcherType type);
void view_dispatcher_add_view(ViewDispatcher* view_dispatcher, uint32_t view_id, View* view);
void view_dispatcher_remove_view(ViewDispatcher* view_dispatcher, uint32_t view_id);
void view_dispatcher_switch_to_view(ViewDispatcher* view_dispatcher, uint32_t view_id);
void view_dispatcher_run(ViewDispatcher* view_dispatcher);
void view_dispatcher_stop(ViewDispatcher* view_dispatcher);

View* view_alloc(void);
void view_free(View* view);
void view_set_context(View* view, void* context);
void view_allocate_model(View* view, ViewModelType type, size_t size);
void view_set_draw_callback(View* view, ViewDrawCallback callback);
void view_set_input_callback(View* view, ViewInputCallback callback);
void* view_get_model(View* view);
void view_commit_model(View* view, bool update);
#define with_view_model(view, type, code, update) \
    {                                             \
        type = view_get_model(view);              \
        {code};                                   \
        view_commit_model(view, update);          \
    }

Submenu* submenu_alloc(void);
void submenu_free(Submenu* submenu);
View* submenu_get_view(Submenu* submenu);
void submenu_set_header(Submenu* submenu, const char* header);
void submenu_add_item(
    Submenu* submenu,
    const char* label,
    uint32_t index,
    SubmenuItemCallback callback,
    void* callback_context);
void submenu_set_selected_item(Submenu* submenu, uint32_t index);

void notification_message(NotificationApp* app, const NotificationSequence* sequence);
extern const NotificationSequence sequence_blink_green_100;
extern const NotificationSequence sequence_blink_red_100;
extern const NotificationSequence sequence_single_vibro;
LOKI_SHIM_EOF
    local h
    for h in furi.h furi_hal_usb.h furi_hal_usb_cdc.h furi_hal_power.h furi_hal_nfc.h \
             furi_hal_rfid.h furi_hal_infrared.h gui/canvas.h gui/gui.h gui/view.h \
             gui/view_dispatcher.h gui/modules/submenu.h input/input.h \
             notification/notification.h notification/notification_messages.h \
             cli/cli_vcp.h toolbox/version.h lib/subghz/devices/devices.h \
             lib/subghz/devices/cc1101_int/cc1101_int_interconnect.h; do
        printf '#pragma once\n#include "loki_shim.h"\n' > "$shim/$h"
    done
}

syntax_check() {
    local rc=0 cc shim src bin ccbase
    if ! cc=$(find_cc); then
        echo "build_fap: no C compiler found (tried CC, cc, gcc, clang, arm-none-eabi-gcc)." >&2
        echo "build_fap: install a C compiler or uFBT (pip install ufbt) to check the sources." >&2
        return 1
    fi
    # A compiler outside PATH (e.g. MSYS2) needs its bin directory on PATH for
    # its helper programs/DLLs and for running the protocol self-test.
    case "$cc" in
        */*)
            case ":$PATH:" in
                *":$(dirname "$cc"):"*) ;;
                *) PATH="$(dirname "$cc"):$PATH"; export PATH ;;
            esac
            ;;
    esac
    echo "build_fap: syntax-checking C sources with $cc"

    echo "  - loki_protocol.c (standalone, no SDK headers)"
    if "$cc" -std=gnu17 -fsyntax-only -Wall -Wextra -Werror "$APP/loki_protocol.c"; then
        echo "    ok"
    else
        rc=1
    fi

    shim=$(mktemp -d "${TMPDIR:-/tmp}/loki-fap-shim.XXXXXX") || return 1
    write_shim "$shim"

    for src in loki_link.c loki_companion.c; do
        echo "  - $src (against the SDK interface shim)"
        if "$cc" -std=gnu17 -fsyntax-only -Wall -Wextra -I"$shim" "$APP/$src"; then
            echo "    ok"
        else
            rc=1
        fi
    done

    ccbase=$(basename "$cc")
    if [ "${ccbase#arm-none-eabi}" = "$ccbase" ]; then
        echo "  - protocol self-test"
        bin="$shim/loki_protocol_selftest"
        case "$ccbase" in *.exe|*.EXE) bin="$bin.exe" ;; esac
        if "$cc" -std=gnu17 -Wall -Wextra -Werror "$APP/loki_protocol.c" \
                "$APP/selftest/loki_protocol_selftest.c" -o "$bin" && "$bin"; then
            echo "    ok"
        else
            rc=1
        fi
    else
        echo "  - protocol self-test: syntax only ($ccbase cannot run host binaries)"
        "$cc" -std=gnu17 -fsyntax-only -Wall -Wextra -Werror \
            "$APP/selftest/loki_protocol_selftest.c" || rc=1
    fi

    rm -rf "$shim"
    return $rc
}

UFBT_BIN=""
if command -v ufbt >/dev/null 2>&1; then UFBT_BIN=$(command -v ufbt); fi

if [ "$MODE" = build ]; then
    if [ -n "$UFBT_BIN" ]; then
        echo "build_fap: building $APP with $UFBT_BIN"
        if (cd "$APP" && "$UFBT_BIN"); then
            if [ -f "$FAP" ]; then
                echo "build_fap: built $FAP ($(wc -c < "$FAP" | tr -d ' ') bytes)"
                exit 0
            fi
            echo "build_fap: ufbt finished but $FAP is missing" >&2
            exit 1
        fi
        echo "build_fap: ufbt build failed - the SDK or toolchain is missing, or the C failed to compile (see above)." >&2
        echo "build_fap: install/refresh the SDK with 'ufbt update --channel=release' and retry." >&2
        echo "build_fap: falling back to the C syntax check for more detail..." >&2
        syntax_check
        exit 1
    fi
    echo "build_fap: ufbt was not found - cannot build a .fap on this machine."
    echo "build_fap: install uFBT (pip install ufbt, or pipx install ufbt), then run this script again."
    echo "build_fap: falling back to the C syntax check..."
    syntax_check
    exit $?
fi

syntax_check
exit $?
