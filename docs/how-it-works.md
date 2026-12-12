# How it works

This page is the technical reference: what the camera speaks and how `mipc-cam` uses it. For the story of how the
recordings part was worked out, see [How we broke through](breakthrough.md).

Everything here was observed on a Vimtag F130 (firmware v4.4.1.1704141742). The camera's software calls itself
**ShenzhenMining**, its media engine **mme**, and its RTMP server reports itself as **FMS/3,5,1,516**.

## The camera's local API ("ccm")

The camera's own web page talks to it over HTTP with calls named `ccm_*` (for example `ccm_play`,
`ccm_ptz_ctl`, `ccm_snapshot`), each carrying a session from a login. Logging in, signing and the settings calls
are handled by the [`mipc-camera-client-local`](https://pypi.org/project/mipc-camera-client-local/) library;
`mipc-cam` uses its typed methods for settings and its generic `call()` for the recordings calls below.

## Live video

`ccm_play` with `setup: {stream: "RTP_Unicast", trans: {proto: "rtmp"}}` and a profile token (`p0` main,
`p1` sub) returns a **one-shot** URL:

```
rtmp://<camera>:7010/live/<serial>_p0_<random id>
```

Each URL works for one connection, so go2rtc runs `mipc-cam relay p0 {output}`. That gets a fresh URL, then
ffmpeg copies the stream (H.264 + AAC, no re-encoding) into go2rtc. go2rtc's own RTMP client also works, but on
this camera it stalled after pan/tilt moves; ffmpeg doesn't.

The main stream is 1920×1080 at 15 fps; the sub stream 640×360 at about 5 fps. Those are firmware limits.

## Listing recordings

The camera has an API for an NVR "box" (a recorder that collects several cameras), and the camera answers it about
its **own** SD card. Ask with the camera's serial as `sn`:

| Call | Returns |
|---|---|
| `ccm_box_get` `flag: 2`, `start_time: 0`, `end_time: 0` | `date_infos: [{date}, …]`, the start of each recording run, in seconds |
| `ccm_box_get` `flag: 8`, `start_time`/`end_time` in **milliseconds** | `segs_sdc: {record_num, cid, sid, stm, etm, f}` |

Times are the camera's **local wall-clock time, written as if it were UTC**. So 10:14 in your time zone comes
back as 10:14 UTC. Format them as UTC and they read correctly.

`date_infos` lists where runs start, not days. Group them by day yourself. Seconds-based times for `flag: 8` return
nothing.

### Decoding `segs_sdc`

Each of `cid`, `sid`, `stm` (start ms), `etm` (end ms) and `f` (flags) is a column of `record_num` numbers, packed
twice over.

**1. A custom base64.** The alphabet is `A–Z a–z 0–9` followed by **`_` (62) and `.` (63)**, not `+` and `/`. A
trailing `-` marks a short final group. Python's `base64.b64decode` silently skips characters it doesn't know, so
it produces garbage without raising an error. Decode with the camera's alphabet.

**2. Delta and run-length coding of nibble varints.**

- A **varint** is one byte whose low 4 bits say how many more bytes follow, and whose high 4 bits are the
  lowest 4 bits of the value. Each following byte adds 8 more bits.
- The column starts with one varint: the first value, absolute.
- Then come **blocks**. Each starts with a 4-byte big-endian count; the top bit of its first byte is a flag.
  - Flag set: one varint follows, a delta added `count` times (a run of evenly spaced values).
  - Flag clear: `count` varints follow, each a delta from the previous value.
- Stop once you have `record_num` values, even in the middle of a block.
- Sums are **unsigned 64-bit and wrap**. A step backwards is stored as 2^64 minus the step. In Python, whose
  integers never overflow, mask every sum with `& (2**64 - 1)`. Otherwise the IDs go wrong from the second
  recording file of the day on (see below), and the camera refuses to play those segments.

`list_day()` and `_column()` in `bin/mipc-cam` implement exactly this. They're ported from the camera page's own
JavaScript.

### What a segment is

Segment `i` is the token `"<serial>_<cid>_<sid>"`, spanning `stm[i]` to `etm[i]`. `cid` numbers the camera's
recording files and `sid` the segments inside one, starting again at 0 in each new file. A quiet scene in daylight
fits hours in one file; noisy infrared video at night fills one in about 15 minutes. Recordings are cut into
**8-second segments**. With continuous recording they follow each other with gaps of about 10–110 ms; the camera's page
treats anything up to 16 seconds apart as one clip.

## Playing a recording

`ccm_replay` with the same `setup` (proto `rtmp`) and a segment token returns a one-shot URL:

```
rtmp://<camera>:7010/history/<random id>
```

Here is the catch that kept this locked away. Point ffmpeg (or VLC) at that URL and the camera accepts the
connection, then closes it before sending a frame. The camera wants what its own Flash player did:

1. RTMP handshake, then `connect` with AMF0 (Flash 10's flashVer and capabilities are fine).
2. `createStream`, then `play(id, -2, -1, false)`. ffmpeg sends only `play(id, start)`.
3. When `onStatus NetStream.Play.Start` arrives, send the command **`ctrl`** with an object
   **`{sub_type: "play", data: {}}`**.

Only after step 3 does video arrive: H.264 1920×1080 + AAC 16 kHz mono, about **4–5 times faster than real time**.
It keeps going past the requested segment into the following ones, so it plays as a continuous timeline. The same
command with `sub_type` `"pause"` stops the flow and `"play"` resumes it. (The old player also sent `"seek"` with
`{pos}` or `{time}`; `mipc-cam` doesn't need it.)

`replay_flv()` in `bin/mipc-cam` is a minimal RTMP client that does exactly this and writes FLV for ffmpeg.

### Pacing

For downloads and buffer ahead (below), faster than real time is perfect. `mipc-cam mp4` turns 60 seconds into an MP4 in about 15.

For watching, it has to be real time, and the obvious way is wrong. If you read slowly and let TCP back-pressure
throttle the camera, it ends up sending **slower than real time**, and playback stutters and falls behind. So
`mipc-cam replay`:

- reads from the camera at full speed into memory;
- feeds ffmpeg (`-re`, real time) from a second thread;
- sends `ctrl pause` when it's 20 seconds ahead, and `ctrl play` when it's down to 8.

That's at most about 25 MB of memory per viewer, and the camera never waits.

### Getting it to the browser

go2rtc won't create `exec:` sources through its API ("source from insecure producer"), which is a sensible
default. So `go2rtc.yaml` declares four fixed playback slots, `camera_rec1`–`camera_rec4`, each running
`mipc-cam replay N`. When the page asks to play time *t*:

1. `mipc-cam serve` finds the segment covering *t* (or the next one).
2. It picks a slot nobody is watching, least recently used, so a seek never lands on a stream that's still running.
3. It writes the token to `/run/mipc-cam/N` and returns the slot name and the segment's start time.
4. The page connects to that slot. go2rtc starts `mipc-cam replay N`, which reads the token and plays.

The page tracks the position as the segment's start plus the video's play time. Skipping means asking for a new
time, which goes to a fresh slot.

### Buffer ahead

The paced path above keeps 8–20 seconds in hand, so every seek goes back to the camera. With the page's **Buffer
ahead** switch on, playback skips go2rtc and works like a progressive download instead:

```mermaid
sequenceDiagram
    participant P as Page
    participant S as mipc-cam serve
    participant B as mipc-cam buf
    participant C as Camera
    P->>S: POST /api/rec/buf {t}
    S->>B: start: runs from t to the end of t's hour
    S-->>P: {id, h, start_ms}
    B->>C: ccm_replay + RTMP, one run at a time
    C-->>B: FLV, ~4-5x real time
    B->>B: retime into the hour, ffmpeg to fragmented MP4 in /tmp
    P->>S: GET /api/rec/buf.mp4?id
    S-->>P: the file so far, then more as it grows
    P->>P: append to its own MediaSource (1 hour long)
```

- `serve` splits what's recorded from *t* to the end of that hour into **runs**: stretches of one recording file
  with no gap. That's because the camera plays on across segments but may not across files.
- `mipc-cam buf` fetches each run at full speed. It shifts each run's FLV timestamps to the run's start minus the
  first run's start, so a gap in the recording stays a gap in the file. ffmpeg writes fragmented MP4 to
  `BUF_DIR` (default `/tmp/mipc-cam-buf`). With the unit's `PrivateTmp` and a tmpfs `/tmp`, that's RAM.
- `GET /api/rec/buf.mp4` serves the file and keeps reading as it grows, until the export ends.
- The page reads that stream with `fetch` and appends it to its own `MediaSource` (`ManagedMediaSource` on iPhone).
  The duration is one hour, and `timestampOffset` places the data within the hour. The browser's own controls
  then show the hour and how much has loaded, like a video on a slow connection. A seek inside what has loaded
  plays at once; a seek past it starts a new buffer there, and what's already loaded stays. At a recording gap,
  the page jumps to the next loaded range.
- One buffer at a time. A new one replaces it, and it's dropped when the page leaves, the switch goes off, or
  after an hour unused. **Save clip** cuts from it with `ffmpeg -c copy` when the clip is inside it.

### Two player quirks the page works around

go2rtc's `<video-stream>` player:

- **ignores a new `src` while it's connected.** The page disconnects (`ondisconnect()`) before switching streams.
- **reconnects to the same URL by itself** when a stream ends or the tab is hidden. For a recording, that would
  restart from the first segment. The page cancels the reconnect and either resumes from its position or switches
  to live once playback has caught up with the present.

## Media controls

The page uses the [Media Session API](https://developer.mozilla.org/docs/Web/API/Media_Session_API):

- **Live:** play and pause (pause disconnects; play reconnects).
- **Recordings:** play/pause, skip back and forward (30 s by default), and a scrubber where the position is the
  time of day (`setPositionState` with a duration of 86,400 seconds).

iOS, iPadOS and macOS show these as Now Playing on the lock screen and in Control Center, on media keys and
AirPods, and as skip buttons in Safari's picture-in-picture window. Chrome and Edge show them in their media hub.
The OS only shows Now Playing for media that plays **with sound**, so unmute in the player.

Pausing or playing from the OS (the iPhone's full-screen player, picture in picture) acts on the `<video>` element
directly. The page listens for those events and treats them like its own buttons.

Nothing of the page's sits over the video. The pan/tilt pad and the other buttons are below it, and the video uses
the browser's own controls: play/pause, sound, picture in picture and full screen. The page has no buttons of its
own for those, so the two can never disagree. Full screen is the video
element's own (on iPhone and iPad, iOS's player via `webkitEnterFullscreen`), so the OS's native experience works
as it does on any video site. Custom controls laid over a video, or a full-screen container holding them, get in
the way of that.

go2rtc's player marks its MSE stream as endless, so iOS's player shows **LIVE** even for a recording. For
recordings, the page wraps `MediaSource.addSourceBuffer`: it sets the stream's duration to one hour (3,600 s, the
hour selected in the page) and shifts its timestamps (`timestampOffset`) so the position is the minute within that
hour. iOS's full-screen player, picture in picture and the lock screen then show a scrubber across that hour. A
seek to a time that isn't loaded yet becomes a new request to the camera for that time. When playback runs into
the next hour, the page selects that hour and reloads there, so the scrubber moves on with it.

The selected hour comes from the time asked for, not from the segment the camera starts with: a segment can begin
up to about 8 seconds earlier, in the hour before. If it does, the timeline starts at the segment instead, because
timestamps can't go negative.

go2rtc's player starts on MSE and, when WebRTC connects, swaps the same `<video>` element's source in place. That
resets the element (its time goes back to 0, and a browser may fire `pause`). The page treats the swap as a stream
switch rather than a pause, re-sends the Now Playing information once the new source plays, and carries the
playback position across. Recordings play over MSE only: there's no swap, and the extra second of delay doesn't
matter for playback.

## Settings

`mipc-cam serve` exposes only a whitelist: day/night mode, brightness, contrast, saturation, sharpness, flip,
light frequency, on-screen clock, 12-hour clock, day of week, caption, microphone and speaker levels, SD recording
on/off, pan/tilt, and reboot. Each value is checked before it's sent.

Not exposed: password, Wi-Fi and network, firmware upgrade, factory reset and cloud pairing. Getting any of those
wrong from a web page could lock you out or brick the camera.
