# Update Loki on the Raspberry Pi from this Windows PC.
# Run from PowerShell:  powershell -ExecutionPolicy Bypass -File .\tools\update_pi.ps1
# (ssh asks for the loki password; update.sh may ask for sudo's password.)
ssh -t loki@loki.local "cd /opt/loki && git pull --ff-only --autostash && ./update.sh"
