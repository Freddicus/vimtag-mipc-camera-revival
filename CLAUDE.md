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
- Camera calls: `with_cam(fn)` runs them one at a time on one shared login. A request waits at most `CAM_WAIT` (8 s) for its turn (`CameraBusy` → 503); after a failed login, requests fail at once for `CAM_RETRY` (5 s) rather than queueing behind login timeouts; it logs in again only when an older session may have expired.
- API: the `Handler` class (`timeout` 30 s: a connection idle that long, reading or writing, is dropped). `rec_play` points one of four go2rtc slots (`<prefix>_rec1..4`) at a recording. Download is a plain link that streams an MP4.
- Buffer ahead: `PlayBuffer` keeps one `_Buf` per open page (page id `s`, up to `BUF_MAX` = 2, least recently used replaced), each its selected hour as chunks (`_plan`: whole segments, one cid, no gap, ≤30 s; `_split` at a seek's segment), stable chunk ids. `BUF_WORKERS` (2) threads shared by all pages take the chunk some page needs soonest (`_next`, by `_Buf.order`/`rank`), fetch a replay URL with the server's login (`with_cam`) and run `mipc-cam buf` with it in `MIPC_PLAY_URL`. `start(t, sid)` replans/reorders and stops at most the one fetch needed least (never one needed now); a finished hour's buffer ends with the next hour's first chunk (`next`: fetched last, hidden from the page and from `covering`), which `_carry` hands to that page's next-hour buffer; `_room` evicts far finished chunks when `/tmp` is low; a page's fetching pauses after `BUF_WATCH` s without it asking; failed chunks retry twice. `buf_file`/`_Retimer` fetch and retime (1 s fragments). `Handler.buf_file` tails a chunk with chunked encoding: the closing 0-chunk only when complete (409 split, 410 failed, 503 not started). `download_cached` concats finished chunks.
- Also in `serve`: `/api/config` (stream prefix, go2rtc path, embed origin and `version()` for the page: `VERSION` beside the install, `<commit> <date>`, else git when run from a checkout), `/api/prefs` (settings shared by all devices, `PREFS_FILE`), `/api/rec/log` (the page's player log into the journal, at most 300 lines a minute from all pages), `/api/dash/ptz` (pan/tilt + flip for a dashboard on `EMBED_ORIGIN`, header `X-Dash`). `mipc-cam clock` pushes this machine's local time (run by `mipc-cam-clock.timer`).
- Times are camera-local wall-clock time written as if it were UTC, in ms. The page formats them with `timeZone: 'UTC'`.

## Map of `web/index.html`

- One `<script type="module">`. The key pieces are `setStream` (switches go2rtc streams), the `rec` state object, `curPos()` (wall-clock position of the playhead), `recPlay(t)`, the hour "reels" (`drawDay`, `selectHour`, `drawHour`, `drawHeads`), Activity (`drawEvents`, `playEvent`), and the Media Session sync (`syncMedia`).
- **Native timeline hook:** the page patches `MediaSource`/`ManagedMediaSource.prototype.addSourceBuffer` so a recording's MSE stream is one hour long, and offsets its timestamps to the position within the selected hour. iOS's own player, picture in picture and the lock screen then scrub that hour. Keep native controls only: put nothing custom over the video.
- The page starts with `await fetch('/api/config')` (`CFG`, `G2` = go2rtc path, `PFX` = stream prefix) and imports go2rtc's player from `G2`. Nothing install-specific is hardcoded.
- Buffer ahead: `fileMode` means the page's own `<video id="cv">` is showing, and `vid()` returns it. In the "buffer ahead" section: `bufPlay(t, early)` (early = a new spot, start at its segment), `pump` (reads `needed()` chunks one at a time, heartbeats via `tellServer`), `readChunk` (fetch → `appendBuffer` with `timestampOffset`, marks `buf.got` only on a clean end; `partial` = read whole but the player kept nothing), `order`/`loaded`/`refocus`, the read window (`BEHIND` 60 s, `ahead` 300 s, shrinking when the player drops video it was given: browsers cap a page's video, Chrome ~150 MB), `buf.o` (the timeline's zero: the hour, or its first segment if that starts before it), `PAGE` (this page's id), `buf.want` (the position until the first video is in: iOS ignores early `currentTime`), the 500 ms hole-stepper (runs during stuck seeks too), and `tlog` (player log to `/api/rec/log`). The addSourceBuffer hook above skips `fileMode`.
- iPhone Safari has only `ManagedMediaSource`. Test changes to player code there, not just in desktop browsers.

## Rules that must stay true

- **Local only.** The API and page assume the camera has no internet route. Never add cloud, P2P, firmware upgrade, Wi-Fi/network or password endpoints.
- **API requests must come from the viewer's own page.** JSON endpoints need the custom header plus a matching `Origin`/`Sec-Fetch-Site`. Links, `<img>` and `<video>` requests can't carry a header, so they refuse only requests labelled `cross-site`/`same-site`. Safari leaves the label off download links, so don't require `same-origin` there.
- **Be gentle with the camera.** Its CPU is small. Don't open unconsumed `ccm_replay` sessions in loops: a burst of them has made one camera hang and reboot. Run one export at a time. Its replay limits (measured): ~3.8× real time in total however many sessions, 3–5 s to the first byte, and a stopped replay seems to linger; so buffer ahead uses 2 workers and stops as few fetches as it can.
- **No personal data in the repo:** no real IPs, serials, hostnames, domains or passwords. Use the placeholders in `camera.env.example`.
- Commits are signed; the repo uses SHA-256 object format. Keep README/docs text free of AI-assistant credit lines.

## Checking a change

- Python: `python3 -m py_compile bin/mipc-cam bin/mipc-detect`, then the unit tests (no camera needed): `python3 -m unittest discover -s tests`. They cover the recording index decoder (the uint64 wrap included) and buffer ahead's planning, ordering and sharing between pages.
- Page: extract the module script and run `node --check` on it. Then load the page with `?debug`, which adds `t=… dur=… buf=…` to the stats line under the video.
- API smoke test: `curl -H 'X-Cam: 1' -H 'Origin: <VIEWER_ORIGIN>' https://<viewer>/api/state`.
- GitHub Pages builds from `main` (`_config.yml`, `_includes/head-custom.html`). Check the build after pushing.
