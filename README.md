# Couch Command

A phone remote for the living room, served from the PC on the home network.

- **Remote:** LG TV power, volume, inputs, d-pad and typing. Streamer app buttons.
  Everything goes through the `auxxed.tvremote` bar plugin (`omarchy-shell tv ...`),
  so the TV and Streamer each keep a single connection.
- **Games:** Steam games, Steam shortcuts (non-Steam games) and Lutris, newest played first.
  Each one plays on the TV or at the desk.
- **Game Night:** wakes the TV, turns on HDMI-A-1 as a display, switches the TV to the PC,
  moves sound to the TV and opens the game (or Big Picture) there.
  **Back to desk** reverses it and switches the TV back to the Streamer.

## Run

```sh
systemctl --user enable --now couch-command    # via ~/.config/systemd/user/couch-command.service
python3 couchd.py pin          # the PINs that sign in
python3 couchd.py pin --new    # new PIN; drops extra PINs, signs every phone out
python3 couchd.py pin --add 1234      # also accept another PIN (--remove to drop it)
```

Open `http://<pc-ip>:8787` on the phone and use "Add to Home screen".
The firewall needs the port open to the LAN:

```sh
sudo ufw allow from 10.0.0.0/24 to any port 8787 proto tcp
```

## Security

- Answers only private and loopback addresses.
- 4-digit PIN with lockout: 5 wrong per phone, or 20 in total, per 10 minutes.
- Sign-in gives an HttpOnly, SameSite=Strict cookie. Only its SHA-256 is stored, in
  `~/.local/state/couch-command/config.json` (mode 600).
- POSTs need an `X-Couch: 1` header. Every action is a fixed command; nothing from the phone reaches a shell.

## Config

In `~/.local/state/couch-command/config.json`:

- `pc_input`: the TV input the PC is on (`HDMI_2`).
- `streamer_input`: the TV input the Google TV Streamer is on (`HDMI_1`).

The display flag and audio profiles match `~/.local/bin/video-toggle-tv` and `audio-toggle-tv`.

## Test

```sh
python3 -I tests/test_couchd.py
```
