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

## Recordings play, then stop, or play slower than real time

- The camera's CPU is small. One download plus one or two viewers is comfortable; more than that may stutter.
- If the server's network to the camera is slow (weak Wi-Fi), playback can't stay ahead. Watch the
  `buffer` figure under the video.

## Picture in picture or Now Playing doesn't appear

- Now Playing needs **sound on**. That's the operating system's rule, not the page's.
- Firefox doesn't support the picture-in-picture API that the button uses, so the button is hidden there. Firefox
  shows its own picture-in-picture toggle on the video instead.
