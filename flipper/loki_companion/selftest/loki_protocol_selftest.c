/* Host self-test for loki_protocol.c: exact contract frames + lenient parsing. */
#include <stdio.h>
#include <string.h>

#include "../loki_protocol.h"

static int failures = 0;

#define CHECK(cond)                                                     \
    do {                                                                \
        if(!(cond)) {                                                   \
            printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);     \
            failures++;                                                 \
        }                                                               \
    } while(0)

static void check_build(const char* want, size_t got, const char* buf) {
    if(got != strlen(want) || strcmp(buf, want) != 0) {
        printf("FAIL frame\n  want: %s\n  got : %s (len %u)\n", want, buf, (unsigned)got);
        failures++;
    }
}

int main(void) {
    char buf[96];
    size_t n;

    n = loki_build_hello(buf, sizeof(buf), "1.5.1");
    check_build("LOKI|HELLO|app=loki_companion|fw=1.5.1\n", n, buf);

    n = loki_build_hello(buf, sizeof(buf), "1.5.1 (dev)");
    check_build("LOKI|HELLO|app=loki_companion|fw=1.5.1__dev_\n", n, buf);

    n = loki_build_event(buf, sizeof(buf), "subghz", "SubGHz-433", 3);
    check_build("LOKI|EVENT|kind=subghz|name=SubGHz-433|id=3\n", n, buf);

    n = loki_build_event(buf, sizeof(buf), "rfid", "RFID 125kHz", 12);
    check_build("LOKI|EVENT|kind=rfid|name=RFID_125kHz|id=12\n", n, buf);

    n = loki_build_cmd(buf, sizeof(buf), "scan", 7);
    check_build("LOKI|CMD|action=scan|id=7\n", n, buf);

    n = loki_build_ack(buf, sizeof(buf), 7, true);
    check_build("LOKI|ACK|id=7|ok=1\n", n, buf);

    n = loki_build_ack(buf, sizeof(buf), 8, false);
    check_build("LOKI|ACK|id=8|ok=0\n", n, buf);

    n = loki_build_status(buf, sizeof(buf), 87, "scanning");
    check_build("LOKI|STATUS|battery=87|state=scanning\n", n, buf);

    n = loki_build_status(buf, sizeof(buf), 250, "idle");
    check_build("LOKI|STATUS|battery=100|state=idle\n", n, buf);

    // too-small buffers: return 0 and leave an empty string
    n = loki_build_status(buf, 8, 50, "idle");
    CHECK(n == 0 && buf[0] == '\0');

    // ---- parse canonical frames ----
    LokiFrame f;
    CHECK(loki_parse_line("LOKI|CMD|action=scan|id=41\n", &f));
    CHECK(f.type == LokiFrameCmd && f.has_id && f.id == 41 && strcmp(f.action, "scan") == 0);

    CHECK(loki_parse_line("LOKI|CMD|id=42|action=feed", &f));
    CHECK(f.type == LokiFrameCmd && f.id == 42 && strcmp(f.action, "feed") == 0);

    CHECK(loki_parse_line("LOKI|ACK|id=41|ok=1\r\n", &f));
    CHECK(f.type == LokiFrameAck && f.has_id && f.id == 41 && f.ok == 1);

    CHECK(loki_parse_line("LOKI|ACK|id=41|ok=0", &f));
    CHECK(f.type == LokiFrameAck && f.id == 41 && f.ok == 0);

    CHECK(loki_parse_line("LOKI|STATUS|battery=64|state=idle", &f));
    CHECK(
        f.type == LokiFrameStatus && f.battery == 64 && strcmp(f.state, "idle") == 0 && f.ok == -1);

    CHECK(loki_parse_line("LOKI|EVENT|kind=nfc|name=NFC-Field|id=9", &f));
    CHECK(
        f.type == LokiFrameEvent && f.has_id && f.id == 9 && strcmp(f.kind, "nfc") == 0 &&
        strcmp(f.name, "NFC-Field") == 0);

    CHECK(loki_parse_line("LOKI|HELLO|app=loki_companion|fw=1.5.1", &f));
    CHECK(f.type == LokiFrameHello && strcmp(f.app, "loki_companion") == 0 &&
          strcmp(f.fw, "1.5.1") == 0);

    // ---- lenient positional forms (other bridge revisions) ----
    CHECK(loki_parse_line("LOKI|CMD|9|play|{\"x\":1}", &f));
    CHECK(f.type == LokiFrameCmd && f.has_id && f.id == 9 && strcmp(f.action, "play") == 0);

    CHECK(loki_parse_line("LOKI|ACK|9|ok", &f));
    CHECK(f.type == LokiFrameAck && f.id == 9 && f.ok == 1);

    CHECK(loki_parse_line("LOKI|ACK|9|err", &f));
    CHECK(f.type == LokiFrameAck && f.id == 9 && f.ok == 0);

    CHECK(loki_parse_line("LOKI|STATUS|scanning|88", &f));
    CHECK(f.type == LokiFrameStatus && strcmp(f.state, "scanning") == 0 && f.battery == 88);

    CHECK(loki_parse_line("LOKI|HELLO|1|loki", &f));
    CHECK(f.type == LokiFrameHello && strcmp(f.app, "loki") == 0 && strcmp(f.fw, "1") == 0);

    // bare frame type without the LOKI| prefix
    CHECK(loki_parse_line("HELLO|1.5.1", &f));
    CHECK(f.type == LokiFrameHello && strcmp(f.fw, "1.5.1") == 0);

    // ---- junk ----
    CHECK(!loki_parse_line("", &f));
    CHECK(!loki_parse_line("hello world", &f));
    CHECK(!loki_parse_line("LOKI|BOGUS|id=1", &f));
    CHECK(!loki_parse_line(NULL, &f));

    // builder output round-trips through the parser
    n = loki_build_cmd(buf, sizeof(buf), "subghz", 123);
    CHECK(n > 0 && loki_parse_line(buf, &f));
    CHECK(f.type == LokiFrameCmd && f.id == 123 && strcmp(f.action, "subghz") == 0);

    n = loki_build_status(buf, sizeof(buf), 55, "play");
    CHECK(n > 0 && loki_parse_line(buf, &f));
    CHECK(f.type == LokiFrameStatus && f.battery == 55 && strcmp(f.state, "play") == 0);

    if(failures == 0) {
        printf("loki_protocol self-test: all checks passed\n");
        return 0;
    }
    printf("loki_protocol self-test: %d failure(s)\n", failures);
    return 1;
}
