# Troubleshooting

Start with the command line. It talks to the camera directly, without go2rtc, nginx or a browser:

```sh
sudo -u mipccam mipc-cam url p1                 # live: prints an rtmp:// URL
sudo -u mipccam mipc-cam days                   # recordings: lists days
sudo -u mipccam mipc-cam day 2026-12-11         # recorded spans that day
```

## `mipc-cam` can't log in

- `CAM_SERIAL` is the camera's **device ID** (on its label and in the vendor app), not its model number.
- The password file should hold only the password. A trailing newline is fine.
- The camera has to answer on the address in `CAM_HOSTS`. Try `curl http://<camera>/` from the same machine.

## The page loads but there's no video

- Look at go2rtc's log (`journalctl -u go2rtc`). If it mentions YAML errors, check the stream lists: `{output}`
  inside `[ … ]` breaks the whole file. Use block lists, as in the example.
- In the browser's developer tools, check that `/cam/api/ws?src=camera` isn't getting a 403 from nginx. The
  stream names in `go2rtc.yaml`, nginx's `map` and `STREAM_PREFIX` must all match.
- **MSE works, WebRTC never does:** the browser can't reach UDP/TCP 8555 on the server, or the `candidates`
  address in `go2rtc.yaml` is wrong. MSE is a fine fallback; it just adds about a second of delay.

## Settings or recordings say "Camera not answering"

- `mipc-cam serve` refuses requests whose `Origin` isn't exactly `VIEWER_ORIGIN`, including the scheme and any port.
- Check it's running: `systemctl status mipc-cam`.

## Recordings: "Nothing recorded after that time"

- Is recording on? The page's Camera card shows it, as does `mipc-cam days`.
- The camera labels recordings with its own clock. If the camera's clock is far from the server's, the timeline's
  "now" and the recordings won't line up. Set the camera's time zone and clock in the vendor app.

## Recordings: only the first part of the day plays

Older versions of `mipc-cam` decoded the segment IDs wrongly from the camera's second recording file of the day on,
so everything after it failed with "ccm_replay failed". Update `bin/mipc-cam` and restart `mipc-cam`.

## Recordings: the timeline has gaps

Gaps that look the same on every reload are missing on the card: the camera didn't record then. If they cluster at
night, around when the camera starts a new recording file, the card may be too slow or failing. A "High Endurance"
card, made for dashcams and security cameras, is the cheap fix. After swapping cards, reboot the camera (the page's
Camera card) so it notices the new one. Then format it in the camera, not on a computer: from the vendor app, or
with `control_storage('format')` from `mipc-camera-client-local`. A Vimtag F130 took a 64 GB card.

## Recordings play, then stop, or play slower than real time

- The camera's CPU is small. One download plus one or two viewers is comfortable; more than that may stutter.
- If the server's network to the camera is slow (weak Wi-Fi), playback can't stay ahead. Watch the
  `buffer` figure under the video.

## Picture in picture or Now Playing doesn't appear

- Now Playing needs the sound on: unmute with the player's own speaker button. That's the operating system's rule,
  not the page's.
- Picture in picture is in the player's own controls (Safari, Chrome, Edge) or its floating toggle (Firefox).

## Buffer ahead: a skip freezes, or playback goes black

- The page logs what its player does to the server's journal: `journalctl -u mipc-cam | grep page`. Each chunk
  shows as `get`, `res` (status and wait) and `end` (`whole`, `aborted` or an error), with the player's state, and
  `stuck` lines appear when playback should run but doesn't.
- `buffer chunk N … failed` lines mean the camera refused a replay; the server tries twice more. A part it can't
  play is skipped: the player jumps to the next recording.
- A chunk that waits long for its first byte usually means the camera is still busy with replays that were just
  stopped (it seems to keep serving them for a while). Fewer viewers and downloads at once help.

## Embedding the viewer in a dashboard

Set `EMBED_ORIGIN` in `camera.env` to your dashboard's origin (for example `https://dash.home.example`) and restart
`mipc-cam`. Then:

- The dashboard can show the viewer in an `<iframe src="https://cam.home.example/?embed=1">`, for example as a
  full-screen overlay. The page then shows a **Close** button; it and Esc post the message `cam-close` to the
  dashboard, which should check `event.origin` and remove the overlay.
- A camera tile can pan/tilt and flip the camera: `POST /api/dash/ptz?d=left|right|up|down` or
  `?flip=get|on|off`, sent from the dashboard's page with the header `X-Dash: 1`. Proxy that path from the
  dashboard's host to `mipc-cam serve`; the service refuses any other origin.
