# Web Broadcast for Music Assistant

Web Broadcast gives a [Music Assistant](https://music-assistant.io) queue a stream URL on your home
network. Each station is a player in Music Assistant with its own queue and a fixed URL. Any device
that can play a stream URL tunes in to that URL, and you choose in Music Assistant what it plays.

It is meant for devices that Music Assistant cannot control directly but that can play a URL, such
as a web radio, a Toniebox through [TeddyCloud](https://github.com/toniebox-reverse-engineering/teddycloud),
a hörbert, a LaMetric or VLC.

## How it behaves

- The stream never closes. It carries music while the queue plays and silence when it does not:
  after a stop, at the end of the queue and between two items. A device that treats a closed
  stream as an error keeps working.
- Audio only runs while someone listens. Tuning in starts or resumes the queue. When the last
  listener has been gone for 10 seconds, the queue pauses, and the next listener resumes it.
- A stop in Music Assistant stays a stop. Tuning in again then gives silence until you press
  play.
- A station is always available. You can fill its queue and press play before a device tunes
  in; it starts at the first item once one does.
- Several devices can listen to one station at the same time. Each hears the same stream, a
  little apart from the others. A device that cannot keep up skips a little audio instead of
  holding up the others or being cut off.
- The titles of what plays are sent to devices that ask for them (ICY metadata).

## Set up a station

1. Add Web Broadcast in the settings of Music Assistant, from the community providers.
2. In its settings, add a station name under **Stations**, one per line, and save.
3. Each station appears as a player with the name you gave it. Its stream URL is listed under
   **Stations** in the Web Broadcast settings, and in the output settings of the station's player.
4. Give that URL to your device, play something on the station's player, and tune in.

The settings of a station's player also hold its **Bit rate**: 128, 192, 256 or 320 kbit/s,
192 by default. A lower bit rate suits a device with a slow connection or a small buffer. A
change applies the next time the station starts streaming, after everyone has stopped
listening for a while.

The URL looks like this, with the address of your Music Assistant server and the station name in
lower case with dashes for spaces:

```text
http://192.168.1.10:8097/web_broadcast/kitchen.mp3
```

The URL is served on the stream server of Music Assistant, which is plain HTTP on port 8097 by
default. It has no password, so it is meant for your own network. Renaming a station changes its
URL and makes a new player. Two names that would give the same URL get a number added.

## Limits

- The stream is always MP3, 44.1 kHz stereo. Any device can tune in at any moment with MP3;
  formats such as FLAC start with a header that a late listener never gets.
- Start, skip and stop are heard only once the device has played out what it buffered. Most
  devices buffer a few seconds, some much more.
- A station plays only its own Music Assistant queue. Spotify Connect, AirPlay and other sources
  that you select on a player are not supported, and neither are announcements.
- Seek and pause are not offered: a station is a live stream. Use stop and play instead.
- The position shown in Music Assistant can run a second or two ahead of what you hear.

## Credits

The always-open stream that sends silence instead of closing is the idea of meiser79's
[http_stream_player](https://github.com/meiser79/http_stream_player), which runs it on a Toniebox.
Web Broadcast builds on that idea and on the Web Broadcast provider first proposed for the Music
Assistant server in [server#4050](https://github.com/music-assistant/server/pull/4050).

## Development

See [AGENTS.md](AGENTS.md) for the rules, and the
[community provider template](https://github.com/music-assistant/community-provider-template) for
how to run and test the provider. `uv run pytest` runs the tests; the tests that stream need
ffmpeg.

## Licence

Apache-2.0, like Music Assistant.
