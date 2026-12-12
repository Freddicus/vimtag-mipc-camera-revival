# CLAUDE.md

Notes for AI coding assistants (and people) working on this repo. The README is the user guide, and
`docs/how-it-works.md` explains the protocol. This file is the map: where things live and what must stay true.

## What this is

A local-only replacement for the dead web UI of MIPC/Vimtag cameras (e.g. Vimtag F130). There are three parts:

| File | Role |
|---|---|
| `bin/mipc-cam` | One Python file, two jobs. `mipc-cam serve` is the HTTP API (settings, pan/tilt, SD-card recordings, detector events) behind a reverse proxy. `mipc-cam replay …` is the go2rtc exec source that plays a recording from the camera's card. |
| `bin/mipc-detect` | Optional detector. Reads the `<prefix>_sub` stream at 5 fps, runs OpenCV MOG2 motion detection and YOLOX-tiny (ONNX), and writes SQLite events + JPEG thumbnails. |
| `web/index.html` | The whole viewer: one static page with no build step. It uses go2rtc's `<video-stream>` player, and its fonts are local (`web/archivo.woff2`). |
| `config/` | Example `camera.env`, go2rtc, nginx and systemd units. |

## Map of `bin/mipc-cam`

- Config: `_load_cfg()` reads `/etc/mipc-cam/camera.env` (see `config/camera.env.example`). The password lives in a separate file and is never logged.
- Recording index: `_mb64`, `_num`, `_column`, `segments`, `list_days` and `list_day`. These decode `ccm_box_get flag=8` (`segs_sdc`). The deltas are uint64 and must wrap (`& (2**64-1)`), or every recording file after the first fails to play.
- Playback over RTMP: `_chunk`, `_Reader`, `replay_flv` and `_pipe`. The camera sends nothing until the client sends `ctrl {sub_type: "play"}` after `NetStream.Play.Start`, which plain ffmpeg can't do. `paced=True` is real-time playback through go2rtc. `paced=False` runs as fast as the camera sends (~4–5× real time) and is used for downloads.
- API: the `Handler` class. `rec_play` points one of four go2rtc slots (`<prefix>_rec1..4`) at a recording. Download is a plain link that streams an MP4.
- Buffer ahead: `PlayBuffer` (one buffer, in `BUF_DIR`) starts `mipc-cam buf`. `buf_file` and `_Retimer` fetch runs at full speed and retime them into the hour, so gaps stay gaps. `Handler.buf_file` streams the growing file, and `download_cached` cuts Save clip from it.
- Times are camera-local wall-clock time written as if it were UTC, in ms. The page formats them with `timeZone: 'UTC'`.

## Map of `web/index.html`

- One `<script type="module">`. The key pieces are `setStream` (switches go2rtc streams), the `rec` state object, `curPos()` (wall-clock position of the playhead), `recPlay(t)`, the hour "reels" (`drawDay`, `selectHour`, `drawHour`, `drawHeads`), Activity (`drawEvents`, `playEvent`), and the Media Session sync (`syncMedia`).
- **Native timeline hook:** the page patches `MediaSource`/`ManagedMediaSource.prototype.addSourceBuffer` so a recording's MSE stream is one hour long, and offsets its timestamps to the position within the selected hour. iOS's own player, picture in picture and the lock screen then scrub that hour. Keep native controls only: put nothing custom over the video.
- Buffer ahead: `fileMode` means the page's own `<video id="cv">` is showing, and `vid()` returns it. `bufPlay`, `newSource`, `feed` (fetch → `appendBuffer`, codec from the init segment) and `leaveFile` live in the "buffer ahead" section. The addSourceBuffer hook above skips `fileMode`. The page sets the duration and offsets itself.
- iPhone Safari has only `ManagedMediaSource`. Test changes to player code there, not just in desktop browsers.

## Rules that must stay true

- **Local only.** The API and page assume the camera has no internet route. Never add cloud, P2P, firmware upgrade, Wi-Fi/network or password endpoints.
- **API requests must come from the viewer's own page.** JSON endpoints need the custom header plus a matching `Origin`/`Sec-Fetch-Site`. Links, `<img>` and `<video>` requests can't carry a header, so they refuse only requests labelled `cross-site`/`same-site`. Safari leaves the label off download links, so don't require `same-origin` there.
- **Be gentle with the camera.** Its CPU is small. Don't open unconsumed `ccm_replay` sessions in loops: a burst of them has made one camera hang and reboot. Run one export at a time.
- **No personal data in the repo:** no real IPs, serials, hostnames, domains or passwords. Use the placeholders in `camera.env.example`.
- Commits are signed; the repo uses SHA-256 object format. Keep README/docs text free of AI-assistant credit lines.

## Checking a change

- Python: `python3 -m py_compile bin/mipc-cam bin/mipc-detect`.
- Page: extract the module script and run `node --check` on it. Then load the page with `?debug`, which adds `t=… dur=… buf=…` to the stats line under the video.
- API smoke test: `curl -H 'X-Cam: 1' -H 'Origin: <VIEWER_ORIGIN>' https://<viewer>/api/state`.
- GitHub Pages builds from `main` (`_config.yml`, `_includes/head-custom.html`). Check the build after pushing.
