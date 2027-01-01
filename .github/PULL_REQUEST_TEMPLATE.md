<!-- Thanks for sending a pull request to Loki! Keep it short and tick the boxes. -->

## What changed

<!-- One or two sentences: what it does and why. Link the issue if there is one. -->

## How it was tested

<!-- Commands you ran, board/Pi model, screen size, anything a reviewer should repeat. -->

## Checklist

- [ ] `python3 tools/repo_audit.py` exits 0 (no API keys, no local state, valid config.toml)
- [ ] `python3 -m unittest discover -s tests` is green (or the affected test modules)
- [ ] I did **not** commit `config.local.toml`, `.env`, `krawl.env`, handshakes, potfiles,
      state JSON files, logs or any real API key / password / SSID (see `docs/RELEASE.md`)
- [ ] New config keys ship with their placeholder value in `config.toml` (and, if secret, in `config.local.toml.example`)
- [ ] New plugins are in `plugins/`, listed in the README and have tests
- [ ] New BadUSB payloads are `.duck` files under `payloads/badusb/` with `REM` descriptions
- [ ] Screenshots/docs: no keys, tokens, terminal prompts or personal data

## Notes for reviewers

<!-- Optional: screenshots, risky areas, follow-ups. -->
