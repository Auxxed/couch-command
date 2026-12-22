#!/usr/bin/env bash
set -euo pipefail

# Portable installer for Couch Command on any Linux desktop / HTPC with systemd.
REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PORT="${COUCH_PORT:-8787}"
BIN_DIR="${HOME}/.local/bin"
UNIT_DIR="${HOME}/.config/systemd/user"
UNIT_FILE="${UNIT_DIR}/couch-command.service"

mkdir -p "${BIN_DIR}" "${UNIT_DIR}"

cat > "${BIN_DIR}/couch-command" <<EOF
#!/usr/bin/env bash
export COUCH_PORT="\${COUCH_PORT:-${PORT}}"
exec /usr/bin/python3 -I "${REPO_DIR}/couchd.py" "\$@"
EOF
chmod +x "${BIN_DIR}/couch-command"

cat > "${UNIT_FILE}" <<EOF
[Unit]
Description=Couch Command (phone remote for Linux desktop & living room)
After=network-online.target graphical-session.target

[Service]
ExecStart=/usr/bin/python3 -I ${REPO_DIR}/couchd.py serve --port ${PORT}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now couch-command.service

echo ""
echo "Couch Command installed and started on port ${PORT}."
echo "PIN(s):"
/usr/bin/python3 -I "${REPO_DIR}/couchd.py" pin
echo ""
/usr/bin/python3 -I "${REPO_DIR}/couchd.py" doctor
echo ""
echo "Sign a phone in:"
COUCH_PORT="${PORT}" /usr/bin/python3 -I "${REPO_DIR}/couchd.py" pair || true
echo ""
echo "Tip: Allow LAN access to port ${PORT} in your firewall, e.g.:"
echo "  sudo ufw allow from 192.168.0.0/16 to any port ${PORT} proto tcp"
echo "  # or: sudo firewall-cmd --add-port=${PORT}/tcp --permanent && sudo firewall-cmd --reload"
