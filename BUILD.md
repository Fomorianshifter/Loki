# Build & Development Guide for Loki

## Make targets

The Makefile at the repo root compiles every `*.c` file into
`build/<debug|release>/loki_app`. It only has two targets:

| Target | Effect |
|--------|--------|
| `make` / `make all` | Debug build (`DEBUG=1`, `-g -O0`, `LOG_LEVEL=4`) |
| `make DEBUG=0` | Release build (`-O3`, `LOG_LEVEL=2`, `-DNDEBUG`) |
| `make clean` | Remove `build/` |

The compiler is `arm-linux-gnueabihf-gcc` when present on PATH, otherwise
`gcc`; override with `make CC=...`. Pass `HAVE_LIBGPIOD=1` to add
`-DHAVE_LIBGPIOD` and link `-lgpiod`.

```bash
make                  # debug build -> build/debug/loki_app
make DEBUG=0          # release build -> build/release/loki_app
make clean
```

### Windows

Use `build.ps1` or `build.bat` — see [BUILD_WINDOWS.md](BUILD_WINDOWS.md).

```powershell
.\build.ps1 -Mode debug
.\build.ps1 -Mode release -Install -HostName raspberrypi.local -User pi
```

## Generated headers

`board_config.h`, `pinout.h` and `config.h` are generated from `config.toml`.
Regenerate after editing `[build.board]` or `[build.pinout]`:

```bash
python3 tools/gen_config.py
```

The Makefile does not run the generator itself; run it before `make`. See
[tools/README.md](tools/README.md).

## Logging

`log.h` / `log.c` provide five levels and automatic source location:

```c
#include "log.h"

LOG_DEBUG("probe frame %u", n);
LOG_INFO("display ready");
LOG_WARN("retry %d", attempt);
LOG_ERROR("spi transfer failed");
LOG_CRITICAL("out of memory: %zu bytes", size);
```

Levels: `LOG_DEBUG`, `LOG_INFO`, `LOG_WARN`, `LOG_ERROR`, `LOG_CRITICAL`.
`LOG_DEBUG` compiles out in release builds. Change the threshold at runtime
with `log_set_level(LOG_INFO)` (see `log.h` for `log_level_t`), and close
output with `log_flush()` / `log_deinit()`.

## Memory helpers

`memory.h` / `memory.c` track allocations in debug builds:

```c
#include "memory.h"

memory_init();
void *p = malloc(64);
size_t used = memory_get_usage();
free_safe(&p);          // nulls the pointer after freeing
memory_report();
memory_deinit();
```

## Retry logic

`retry.h` / `retry.c` retry bus operations with backoff. See `retry.h` for the
`retry_config_t` fields and the `retry_execute()` signature.

## Documentation and analysis

- API docs: `Doxyfile` is included; `doxygen` (if installed) reads it, though
  the Makefile has no `docs` target.
- Static analysis is manual: `cppcheck --enable=warning,style *.c` (or
  `gcc -Wall -Wextra` output from `make`).
- Binary size: `ls -lh build/release/loki_app` or `size build/release/loki_app`.

## Debug workflow

1. Build debug: `make` (symbols, `LOG_LEVEL=4`).
2. Run on the Pi with `sudo`, or under `gdb` for a local harness.
3. Watch `LOG_DEBUG` output; add `log_set_level()` calls where quiet is needed.
4. Release with `make DEBUG=0` and confirm no warnings from the `-Wall -Wextra` build.
