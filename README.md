# Old Vimtag camera? Live view, settings and SD-card playback in any browser

You have an older **Vimtag** IP camera, or another camera built on the same **MIPC** platform (it was sold under
several names). Its built-in web page wants you to install a browser plugin or Flash, which no browser has run for
years. The vendor app still works, but only through the vendor's cloud. And the recordings on its SD card seem
unreachable without that app.

This project brings the camera back with no cloud and no plugin:

- **Live view in any browser:** iPhone, iPad, Mac, Windows, Android. It uses WebRTC, so the delay is a fraction of
  a second, and falls back to MSE where WebRTC can't connect. HD and SD streams, sound, snapshots, full screen and
  picture in picture.
- **A modern control page:** pan/tilt, day/night, picture settings, flip, on-screen clock and caption, microphone
  level, and a status card. Dangerous settings (password, Wi-Fi, firmware, factory reset, cloud pairing) are
  deliberately left out.
- **Playback of the camera's own SD-card recordings:** a day picker, the day as two strips of hours (AM and PM)
  that show at a glance what's recorded, a 1-hour timeline, skip and pause, and **Save** as MP4. The recordings
  come straight off the card in the camera. Nothing is re-recorded.
- **Buffer ahead (optional switch):** recordings load the way videos used to on a slow connection. The server
  pulls the hour from the camera in short chunks, faster than real time and starting with the part you're
  watching and the parts just before and after it. The player's own scrubber shows what has loaded, and skipping
  15 seconds either way is instant.
- **Optional activity markers:** a small detector on the server watches the live picture and marks people,
  vehicles, animals and other motion on the timelines, with a thumbnail of each and buttons to jump between them.
  It runs on the CPU and stays on your network.
- **Your OS's media controls:** Now Playing on the lock screen and in Control Center, keyboard media keys, AirPods,
  and the skip buttons in the picture-in-picture window.

> **Not affiliated with Vimtag or MIPC.** This is one owner's write-up, shared in case it helps. Tested with a
> Vimtag F130 on firmware v4.4.1.1704141742, served from a Raspberry Pi 5 with go2rtc 1.10 (December 2026). Other
> models on the same platform should behave the same way; reports are welcome.

**The bonus section, [How we broke through](docs/breakthrough.md),** tells how the SD-card playback was cracked:
the dead ends, the 2016 browser plugin, the Flash player the camera still serves, and the one undocumented command
that makes the camera start sending video.

## Is this your camera?

It's probably the same platform if most of these are true:

- The camera's own web page (`http://<camera-ip>/`) says you need a **plugin** called **mme** or **npmme**, or
  Adobe Flash, to see video.
- The page's requests go to paths starting with **`/ccm/`**.
- The camera listens on **TCP port 7010** (RTMP).
- The vendor app is **Vimtag**, or another app built on MIPC.

## What you need

- The camera on your **LAN**, with a fixed IP address (a DHCP reservation), its **device ID** (on the label under
  the camera, and in the app) and its **admin password**.
- An always-on **Linux machine** on the same network, such as a Raspberry Pi 4/5, a mini PC or a NAS that runs
  Linux. It needs Python 3.9 or newer, **ffmpeg** and **[go2rtc](https://github.com/AlexxIT/go2rtc)**.
- A **reverse proxy** with HTTPS that only your LAN (and VPN) can reach. The example uses nginx.

## How it fits together

```mermaid
flowchart LR
    B["Browser<br/>(viewer page)"] -- "HTTPS: page, /api/, /cam/ websocket" --> P["nginx<br/>(LAN only)"]
    B -. "WebRTC media, UDP 8555" .-> G
    P -- "/cam/ (whitelisted)" --> G["go2rtc"]
    P -- "/api/" --> M["mipc-cam serve"]
    G -- "runs: mipc-cam relay / replay" --> C["Camera"]
    M -- "ccm API: settings, recording lists" --> C
    M -- "buffer ahead: 2 replays at full speed" --> C
    M -- "~24 s chunks, nearest first" --> R[("RAM buffer<br/>(/tmp)")]
    R -. "chunk MP4s (/api/rec/buf.mp4)" .-> B
    G -- "sub stream" --> D["mipc-detect<br/>(optional)"]
    D -. "events, thumbnails" .-> M
```

- **go2rtc** turns the camera's streams into WebRTC and MSE for browsers. To get video, it runs `mipc-cam relay`
  (live) and `mipc-cam replay` (recordings), which talk to the camera.
- **`mipc-cam serve`** is a small API for the viewer page: settings, pan/tilt and recording lists. It also picks
  which playback slot plays which recording. With **Buffer ahead** on, it pulls the recording itself at full
  speed into a RAM buffer, chunk by chunk, and streams the chunks to the page instead, with no go2rtc involved.
- **`mipc-detect`** (optional) watches the sub stream and stores activity events that `mipc-cam serve` hands to
  the page.
- **nginx** serves the page and passes only a whitelisted part of go2rtc to browsers. go2rtc's full API can add
  streams and run programs, so a browser must never reach it.

## Set it up

### 1. Keep the camera on your LAN

Give the camera a DHCP reservation. If your router can block a device's internet access, block it for the camera.
Nothing here needs the cloud, and these cameras haven't had security updates in years.

### 2. Install mipc-cam

```sh
sudo useradd --system --home /nonexistent --shell /usr/sbin/nologin mipccam
sudo apt install ffmpeg python3-venv
sudo python3 -m venv /opt/mipc-cam
sudo /opt/mipc-cam/bin/pip install mipc-camera-client-local
sudo install -m 755 bin/mipc-cam /opt/mipc-cam/bin/mipc-cam
sudo sed -i '1s|.*|#!/opt/mipc-cam/bin/python -I|' /opt/mipc-cam/bin/mipc-cam
sudo ln -s /opt/mipc-cam/bin/mipc-cam /usr/local/bin/mipc-cam
git log -1 --format='%h %cs' | sudo tee /opt/mipc-cam/VERSION    # optional: the page shows which version runs
```

[`mipc-camera-client-local`](https://pypi.org/project/mipc-camera-client-local/) is an independent Python client
for the camera's local API. mipc-cam uses it to log in and change settings.

### 3. Configure it

```sh
sudo mkdir -p /etc/mipc-cam
sudo cp config/camera.env.example /etc/mipc-cam/camera.env    # then edit it
sudo sh -c 'printf %s "YOUR-CAMERA-PASSWORD" > /etc/mipc-cam/password'
sudo chown root:mipccam /etc/mipc-cam/camera.env /etc/mipc-cam/password
sudo chmod 640 /etc/mipc-cam/camera.env /etc/mipc-cam/password
```

`EMBED_ORIGIN` is optional. Set it if a dashboard of yours embeds the viewer or has a camera tile with arrows
(see [Troubleshooting](docs/troubleshooting.md#embedding-the-viewer-in-a-dashboard)).

Check that it can reach the camera:

```sh
sudo -u mipccam mipc-cam url p1     # prints rtmp://<camera>:7010/live/...
sudo -u mipccam mipc-cam days       # days with recordings on the SD card
```

### 4. Run go2rtc and the API

```sh
sudo cp config/go2rtc/go2rtc.yaml /etc/mipc-cam/go2rtc.yaml          # set your machine's LAN IP in it
sudo cp config/systemd/*.service config/systemd/*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mipc-cam go2rtc mipc-cam-clock.timer
```

`mipc-cam-clock.timer` sets the camera's clock from this machine's every hour. A camera kept off the internet
can't reach a time server, its clock drifts, and the recordings are indexed by it.

### 5. Serve the page

```sh
sudo mkdir -p /var/www/mipc-cam
sudo cp web/index.html web/archivo.woff2 /var/www/mipc-cam/
sudo cp config/nginx/mipc-cam.conf /etc/nginx/sites-available/     # set your host name, cert and LAN ranges
sudo ln -s ../sites-available/mipc-cam.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

Set `VIEWER_ORIGIN` in `camera.env` to the page's exact origin (for example `https://cam.home.example`), then
restart `mipc-cam`. The page needs HTTPS: browsers only allow WebRTC, the clipboard and media controls on secure
pages. A certificate from your usual ACME client works, or use your home CA.

### 6. Turn on SD-card recording

Turn on **Record to SD card** in the page's Camera card. That sets the camera to record continuously. (A weekly
schedule made in the vendor app also works; the page tells you if one is set.) The camera writes 8-second segments
to its card and overwrites the oldest when it's full. At about 9 MB a minute (1080p plus audio), a 32 GB card holds roughly two days.

### 7. Optional: activity markers

`mipc-detect` looks for motion in the sub stream (640x360, five frames a second). While something moves, it runs
[YOLOX-tiny](https://github.com/Megvii-BaseDetection/YOLOX) (Apache-2.0) to tell people, vehicles and animals
apart. On a Raspberry Pi 5 that's about 6% of one core while the scene is still, and about 0.2 s per check while
something moves. It marks what happens from the moment it runs; it doesn't scan old recordings.

```sh
sudo python3 -m venv /opt/mipc-detect/venv
sudo /opt/mipc-detect/venv/bin/pip install numpy opencv-python-headless onnxruntime
sudo curl -fL -o /opt/mipc-detect/yolox_tiny.onnx \
  https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_tiny.onnx
sha256sum /opt/mipc-detect/yolox_tiny.onnx
# 427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7
sudo install -m 755 bin/mipc-detect /usr/local/bin/mipc-detect
/opt/mipc-detect/venv/bin/python -I /usr/local/bin/mipc-detect --image any-photo-with-people.jpg
sudo systemctl enable --now mipc-detect      # its unit file came with step 4
```

It keeps the sub stream open all the time, so the camera serves one more stream than before. Events and
thumbnails are kept for 21 days. The service may only connect to this machine, which also stops the telemetry
that onnxruntime tries to send. Without it, the page simply has no Activity section.

## Using it

Open the page. **Live** shows the camera, with the pan/tilt pad below it. **Recordings** starts playing the last minute.

- Tap an hour in the **AM** or **PM** strip to play it. Each hour is a small timeline of its own: blue is recorded,
  dark is a gap, coloured ticks are activity. Tap or drag on the **hour** bar below for precision; ‹ and › step
  an hour. The hatched area is the future.
- With `mipc-detect`, **Activity** lists what it saw that day, newest first. Tap one to play from 3 seconds before
  it. **Prev** and **Next** (or the [ and ] keys) step through them, and the chips choose which kinds show.
- Nothing of the page's sits over the video: it uses the browser's own player controls, including full screen
  and, in Recordings, a scrubber across the selected hour. ← and → skip 30 seconds, Space pauses, F goes full screen.
- **Save clip** downloads 1, 5, 15 or 30 minutes from the current spot as an MP4. The camera sends about four times
  faster than real time, so a minute takes about 15 seconds. If the clip is already in the buffer (below), it's
  ready at once.
- **Buffer ahead**, the switch under the hour bar, loads the selected hour into the server's memory in chunks of
  about 24 seconds. Two fetches run at once (the camera's own limit is about 3.8 times real time in total), in
  order of need: the chunk you're watching, the ones just before and after it, then on to the end of the hour.
  A new spot starts playing at the camera's segment boundary just before it (up to 8 seconds early), as soon as
  the first second arrives; that takes about 3 to 6 seconds, mostly the camera starting a replay. Skips into
  loaded video are instant, and a seek elsewhere in the hour only changes what loads next: nothing loaded is
  thrown away. Fetching pauses when no page is watching. The buffer is deleted when you leave Recordings, switch
  it off, choose another hour, or after an hour unused, and a restart clears it. Recordings stay on the camera's
  card. The switch is saved on the server, so it's the same on every device. It needs Media Source Extensions
  (every current browser, including iPhone Safari). What the player does is logged to the server's journal
  (`journalctl -u mipc-cam | grep page`), which helps when playback misbehaves on a phone.
- Unmute with the player's speaker button and the OS shows the camera as Now Playing, with play/pause (live) or play/pause, skip and a
  scrubber across the selected hour (recordings).
- If playback catches up with the present, the page switches to live.

**Is this safe?** Everything stays on your network. The API answers only same-origin requests from your viewer
page. The proxy refuses everything of go2rtc's except video for the six known stream names. And settings that
could lock you out or brick the camera aren't exposed at all. `mipc-detect` can't reach anything
beyond this machine.

**15 fps?** That's the camera's firmware limit for the main stream (the sub stream is about 5 fps). Nothing here
re-encodes video.

## More detail

- [How it works: the camera's API, its recordings index and its replay protocol](docs/how-it-works.md)
- [How we broke through: the story of cracking SD-card playback](docs/breakthrough.md)
- [Troubleshooting](docs/troubleshooting.md)

## License

Code and configuration: [MIT](https://github.com/Freddicus/vimtag-mipc-camera-revival/blob/main/LICENSE). Text:
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Reports from other models and firmware versions are
welcome as issues or pull requests.
