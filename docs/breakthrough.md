# How we broke through

Live video from this camera was the easy part: the camera hands out RTMP URLs, and go2rtc and ffmpeg know RTMP.
The recordings on its SD card were another matter. The vendor app could play them through the cloud. The camera's
own web page could play them only through a browser plugin that died years ago. Nothing documented how.

This is how that got cracked, dead ends included, because the dead ends are where the clues were.

## 1. Mining the camera's own web page

The camera serves its old web UI, about 1.5 MB of minified JavaScript. It doesn't work any more, but it still
contains every call the camera understands. Searching it for playback turned up three things:

- **Recordings had an index.** The obvious call, `ccm_msg_get` with filter `"record"`, returned nothing on every
  variation. But the page also had code for an NVR "box". Pointed at the camera itself, with its own serial,
  `ccm_box_get` answered: `flag: 2` gave the days, and `flag: 8` gave a day's segments, once the times were given
  in **milliseconds** (seconds return an empty object).
- **The segment list was compressed.** It came back as five strings of what looked like base64. The page had a
  decoder for them, which I ported to Python (see [How it works](how-it-works.md#decoding-segs_sdc)).
- **Playing a segment was one call.** `ccm_replay` with the segment's token returned an RTMP URL on the camera's
  port 7010, under `/history/`.

That looked like the finish line.

## 2. The wall

```
[rtmp] Sending play command for 'IGYZQINGTJOU'
[rtmp] New incoming chunk size = 4096
[rtmp] Deleting stream...
rtmp://camera:7010/history/IGYZQINGTJOU: Input/output error
```

ffmpeg connected, the handshake went through, the camera accepted `play`, and then it hung up without sending a
single frame. Every variation failed the same way:

- older and newer segments;
- `-rtmp_live recorded`, `live` and `any`;
- a fresh URL used instantly;
- no one watching the live stream at the time;
- a Windows Flash Player `flashVer`.

Meanwhile the **live** URLs on the same port played perfectly.

The camera could also hand out an RTSP replay URL on port 7020, but nothing listened there. Thumbnails for the
segments were refused too.

## 3. The plugin

The page only used RTMP for its Flash fallback. Its real player was a native plugin, and for that it asked for a
different protocol, **`rtdp`**. Asked for that, the camera returned:

```
rtdp://camera:7030/history/<id>
```

Port 7030 wasn't open over TCP, so rtdp was something over UDP.

The page linked to the plugin's installers on the vendor's old download server, by bare IP address, and one of
those servers is still up. I downloaded the Mac (`npmme.pkg`) and Windows (`mme.exe`) installers, unpacked them
without running anything, and read the text strings inside the 15 MB binaries. That showed:

- **rtdp is a custom reliable-UDP protocol**, with keepalives, retransmits, overload control, and peer and link
  IDs (`frtdp_stream_write_sample`, `rtdp.keeplive_interval`, `p2pex`). Rebuilding a client would mean
  disassembling it.
- **The plugin has a complete RTMP stack**, from the same company as the camera's server: "ShenzhenMining",
  `FMS/3,5,1,516`. It uses `connect`, `createStream`, `play2`, and a mysterious `on_ctrl` handler that builds
  JSON.
- **The plugin never calls the camera's API itself.** The page asks for a URL and hands it over. So the page
  decides the protocol, and RTMP was on the menu.

rtdp looked like a long project. The next clue came from a question.

## 4. "Would Ruffle help?"

[Ruffle](https://ruffle.rs) is a Flash emulator for modern browsers. Ruffle itself couldn't help: browsers can't
open raw TCP connections, so it can't do RTMP streaming. But the question pointed somewhere useful. The page's
Flash fallback played history over RTMP, so there had been a working RTMP client for this, and it might still exist.

It did. The camera still serves `/mme/mme.swf`, its 2013 Flash player. I decompressed it and decompiled the
ActionScript with [JPEXS](https://github.com/jindrapetrik/jpexs-decompiler), in a throwaway container with no
network. Two functions held the answer.

The play path:

```actionscript
ns.play(chl.stream_id, -2, -1, false);
```

That's four arguments where ffmpeg sends two. And the control path:

```actionscript
private function ctrl(chl_id:int, method:String, params:String) : String {
    ...                                   // full screen, volume, etc. handled locally
    chl.nc.call("ctrl", null, {
        "sub_type": method,
        "data": ctrl_params
    });
}
```

Anything the player didn't handle itself, it forwarded to the camera as an RTMP command named **`ctrl`**. The page
called it with `"play"`, `"pause"` and `"seek"`.

## 5. The two-line difference

A minimal RTMP client in Python, copying the Flash player step for step, got further than ffmpeg:

```
<- onStatus NetStream.Play.Start  "Started playing TKLJWXDMQTFR."
<- |RtmpSampleAccess
   ... silence ...
```

The camera now accepted the stream, but sent nothing. The live stream through the same client played fine. A made-up
token was refused, so the segment was real. Adding Flash's buffer-length message didn't help, and neither did waiting
a full minute.

Then, after `Play.Start`, one more command:

```
-> ctrl {sub_type: "play", data: {}}
<- FIRST VIDEO 30 bytes 17 00 00 00 00 01
RESULT video_msgs=769 video_bytes=7400941 audio_msgs=801
```

Video. 1080p H.264 with audio, 55 seconds of it in 12. A frame from it showed the camera's own on-screen clock at
**10:14:45**, exactly where segment 100 should be.

**The camera opens a history stream paused, and waits for the player to press play.** The Flash player always did,
because its play button called `ctrl("play")`. ffmpeg doesn't know the command exists, so the camera sat waiting
and then hung up.

## 6. The last two traps

**A decoder that lied quietly.** On the first day's tiny segment list, the Python port of the decoder looked
perfect. On a longer list, it crashed. The cause: the camera's base64 uses `_` and `.` where standard base64 uses `+`
and `/`, and Python's `b64decode` **silently drops** characters it doesn't recognise. Every byte after the first `_`
had shifted. The page's own `mcodec.b64_2_binary` had the real alphabet. After fixing that, 188 segments decoded
into back-to-back 8-second pieces with no gaps.

**Slow down, but not like that.** For live-speed playback, the obvious move is to read the camera's 4–5×
stream slowly and let TCP throttle it. Instead the camera fell **behind** real time: 20 seconds of video took 50 to
arrive. When it has to wait, it waits too long. The fix came from the same Flash player: the camera has its own
pause button. So `mipc-cam replay` reads at full speed, plays out at real time from a buffer, and sends
`ctrl pause` at 20 seconds ahead and `ctrl play` at 8. After that, 45 seconds of recording played in 44.

## What made the difference

- **The old client code was the documentation.** The minified page gave the API calls and the list decoder. The
  plugin's strings showed the protocols. The Flash player gave the exact byte sequence.
- **Compare with what works.** Live RTMP worked through the same client, which ruled out the handshake and
  narrowed the problem to how history playback starts.
- **Old download servers are still up.** The plugin installers came from the vendor's old server, and the camera
  itself still serves the Flash player.
- **Read, don't run.** Everything downloaded was unpacked and decompiled offline and never executed.
- **A sideways question unlocked it.** Asking whether a Flash emulator would help didn't lead to using one. It led
  back to the Flash player, which held the answer.
