#include "loki_protocol.h"

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void copy_token(char* dst, size_t dst_sz, const char* src) {
    if(dst_sz == 0) return;
    size_t i = 0;
    if(src != NULL) {
        for(; src[i] != '\0' && i + 1 < dst_sz; i++) {
            dst[i] = src[i];
        }
    }
    dst[i] = '\0';
}

size_t loki_sanitize(char* dst, size_t dst_sz, const char* src) {
    if(dst_sz == 0) return 0;
    size_t i = 0;
    if(src != NULL) {
        for(; src[i] != '\0' && i + 1 < dst_sz; i++) {
            unsigned char c = (unsigned char)src[i];
            bool keep = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                        c == '.' || c == '_' || c == '-';
            dst[i] = keep ? (char)c : '_';
        }
    }
    dst[i] = '\0';
    return i;
}

static size_t loki_finish(char* out, size_t out_sz, int n) {
    if(out == NULL || out_sz == 0) return 0;
    if(n <= 0 || (size_t)n + 2 > out_sz) {
        out[0] = '\0';
        return 0;
    }
    out[n] = '\n';
    out[n + 1] = '\0';
    return (size_t)n + 1;
}

// Canonical frames built by this module (contract in PROTOCOL.md):
//   LOKI|HELLO|app=loki_companion|fw=<ver>
//   LOKI|EVENT|kind=subghz|name=<name>|id=<id>
//   LOKI|CMD|action=scan|id=<n>
//   LOKI|ACK|id=<n>|ok=1
//   LOKI|STATUS|battery=<pct>|state=<idle|scanning|...>
size_t loki_build_hello(char* out, size_t out_sz, const char* fw) {
    char safe[LOKI_FW_MAX];
    loki_sanitize(safe, sizeof(safe), (fw != NULL && fw[0] != '\0') ? fw : "unknown");
    int n = snprintf(out, out_sz, "LOKI|HELLO|app=loki_companion|fw=%s", safe);
    return loki_finish(out, out_sz, n);
}

size_t loki_build_event(char* out, size_t out_sz, const char* kind, const char* name, unsigned id) {
    char safe_kind[LOKI_KIND_MAX];
    char safe_name[LOKI_NAME_MAX];
    loki_sanitize(safe_kind, sizeof(safe_kind), (kind != NULL && kind[0] != '\0') ? kind : "event");
    loki_sanitize(safe_name, sizeof(safe_name), (name != NULL && name[0] != '\0') ? name : "capture");
    int n = snprintf(
        out, out_sz, "LOKI|EVENT|kind=%s|name=%s|id=%u", safe_kind, safe_name, (unsigned)id);
    return loki_finish(out, out_sz, n);
}

size_t loki_build_cmd(char* out, size_t out_sz, const char* action, unsigned id) {
    char safe_action[LOKI_ACTION_MAX];
    loki_sanitize(safe_action, sizeof(safe_action), (action != NULL && action[0] != '\0') ? action : "ping");
    int n = snprintf(out, out_sz, "LOKI|CMD|action=%s|id=%u", safe_action, (unsigned)id);
    return loki_finish(out, out_sz, n);
}

size_t loki_build_ack(char* out, size_t out_sz, unsigned id, bool ok) {
    int n = snprintf(out, out_sz, "LOKI|ACK|id=%u|ok=%d", (unsigned)id, ok ? 1 : 0);
    return loki_finish(out, out_sz, n);
}

size_t loki_build_status(char* out, size_t out_sz, unsigned battery, const char* state) {
    char safe_state[LOKI_STATE_MAX];
    if(battery > 100u) battery = 100u;
    loki_sanitize(safe_state, sizeof(safe_state), (state != NULL && state[0] != '\0') ? state : "idle");
    int n = snprintf(out, out_sz, "LOKI|STATUS|battery=%u|state=%s", (unsigned)battery, safe_state);
    return loki_finish(out, out_sz, n);
}

static bool ci_equal(const char* a, const char* b) {
    while(*a != '\0' && *b != '\0') {
        if(tolower((unsigned char)*a) != tolower((unsigned char)*b)) return false;
        a++;
        b++;
    }
    return *a == '\0' && *b == '\0';
}

static bool parse_uint(const char* text, unsigned* out) {
    if(text == NULL || *text == '\0' || !isdigit((unsigned char)text[0])) return false;
    char* end = NULL;
    unsigned long value = strtoul(text, &end, 10);
    if(end == text || *end != '\0') return false;
    *out = (unsigned)value;
    return true;
}

static int parse_ok(const char* text) {
    return (ci_equal(text, "1") || ci_equal(text, "ok") || ci_equal(text, "true") ||
            ci_equal(text, "yes"))
               ? 1
               : 0;
}

bool loki_parse_line(const char* line, LokiFrame* out) {
    if(out == NULL) return false;
    memset(out, 0, sizeof(*out));
    out->ok = -1;
    out->battery = -1;
    out->type = LokiFrameUnknown;
    if(line == NULL) return false;

    char buf[LOKI_LINE_MAX];
    size_t len = strlen(line);
    if(len >= sizeof(buf)) len = sizeof(buf) - 1;
    memcpy(buf, line, len);
    buf[len] = '\0';
    while(len > 0 && (buf[len - 1] == '\n' || buf[len - 1] == '\r' || buf[len - 1] == ' ' ||
                      buf[len - 1] == '\t')) {
        buf[--len] = '\0';
    }
    if(len == 0) return false;

    char* p = buf;
    if(strncmp(p, LOKI_PROTO_PREFIX, 5) == 0) p += 5;

    char* bar = strchr(p, '|');
    if(bar != NULL) *bar = '\0';
    if(ci_equal(p, "HELLO")) {
        out->type = LokiFrameHello;
    } else if(ci_equal(p, "EVENT")) {
        out->type = LokiFrameEvent;
    } else if(ci_equal(p, "CMD")) {
        out->type = LokiFrameCmd;
    } else if(ci_equal(p, "ACK")) {
        out->type = LokiFrameAck;
    } else if(ci_equal(p, "STATUS")) {
        out->type = LokiFrameStatus;
    } else {
        return false;
    }

    bool pos_id_done = false;
    bool pos_action_done = false;
    bool pos_state_done = false;

    char* tok = (bar != NULL) ? bar + 1 : NULL;
    while(tok != NULL) {
        char* next = strchr(tok, '|');
        if(next != NULL) *next = '\0';
        while(*tok == ' ') tok++;
        if(*tok != '\0') {
            char* eq = strchr(tok, '=');
            if(eq != NULL) {
                *eq = '\0';
                const char* key = tok;
                const char* val = eq + 1;
                if(ci_equal(key, "action")) {
                    copy_token(out->action, sizeof(out->action), val);
                } else if(ci_equal(key, "id")) {
                    unsigned id = 0;
                    if(parse_uint(val, &id)) {
                        out->id = id;
                        out->has_id = true;
                    }
                } else if(ci_equal(key, "ok")) {
                    out->ok = parse_ok(val);
                } else if(ci_equal(key, "kind")) {
                    copy_token(out->kind, sizeof(out->kind), val);
                } else if(ci_equal(key, "name")) {
                    copy_token(out->name, sizeof(out->name), val);
                } else if(ci_equal(key, "state")) {
                    copy_token(out->state, sizeof(out->state), val);
                } else if(ci_equal(key, "battery")) {
                    unsigned battery = 0;
                    if(parse_uint(val, &battery) && battery <= 100u) out->battery = (int)battery;
                } else if(ci_equal(key, "app")) {
                    copy_token(out->app, sizeof(out->app), val);
                } else if(ci_equal(key, "fw")) {
                    copy_token(out->fw, sizeof(out->fw), val);
                }
            } else {
                switch(out->type) {
                case LokiFrameCmd:
                    if(!pos_id_done) {
                        unsigned id = 0;
                        if(parse_uint(tok, &id)) {
                            out->id = id;
                            out->has_id = true;
                            pos_id_done = true;
                        }
                    } else if(!pos_action_done) {
                        copy_token(out->action, sizeof(out->action), tok);
                        pos_action_done = true;
                    }
                    break;
                case LokiFrameAck:
                    if(!pos_id_done) {
                        unsigned id = 0;
                        if(parse_uint(tok, &id)) {
                            out->id = id;
                            out->has_id = true;
                            pos_id_done = true;
                        }
                    } else if(out->ok < 0) {
                        out->ok = parse_ok(tok);
                    }
                    break;
                case LokiFrameStatus:
                    if(!pos_state_done) {
                        copy_token(out->state, sizeof(out->state), tok);
                        pos_state_done = true;
                    } else if(out->battery < 0) {
                        unsigned battery = 0;
                        if(parse_uint(tok, &battery) && battery <= 100u) out->battery = (int)battery;
                    }
                    break;
                case LokiFrameEvent:
                    if(out->kind[0] == '\0') {
                        copy_token(out->kind, sizeof(out->kind), tok);
                    } else if(out->name[0] == '\0') {
                        copy_token(out->name, sizeof(out->name), tok);
                    }
                    break;
                case LokiFrameHello:
                    if(out->fw[0] == '\0' && (strchr(tok, '.') != NULL || isdigit((unsigned char)tok[0]))) {
                        copy_token(out->fw, sizeof(out->fw), tok);
                    } else if(out->app[0] == '\0') {
                        copy_token(out->app, sizeof(out->app), tok);
                    }
                    break;
                default:
                    break;
                }
            }
        }
        tok = (next != NULL) ? next + 1 : NULL;
    }
    return true;
}
