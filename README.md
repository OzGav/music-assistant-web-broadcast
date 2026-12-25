# Web Broadcast for Music Assistant

Web Broadcast turns [Music Assistant](https://music-assistant.io) into your own little radio
station. Each station you create gets a web address, and anything that can play an internet radio
station can tune in to it, such as a web radio, an old hi-fi with a radio stream feature, a Toniebox through
[TeddyCloud](https://github.com/toniebox-reverse-engineering/teddycloud), a hörbert, a LaMetric,
VLC on a computer, or simply a web browser. It is the way to reach a device that Music Assistant
cannot otherwise talk to, as long as that device lets you type in or save a stream address.

Each station also appears in Music Assistant as a player with its own queue. You choose what plays
on it in the usual way, and every device tuned in to that station hears the same thing.

## Features

- Play to any device that accepts a radio stream address
- Create as many stations as you like, each with its own queue and its own address
- Several devices can listen to the same station at once
- Song titles appear on the listening device's display, and cover art on a device that can show it
- Radio stations can be broadcast as well as your own music
- Skip forwards and back from Music Assistant
- The stream never closes, so a device that treats a closed stream as an error keeps working
- Stations can be added, renamed and removed without cutting off the listeners of the others

## Installation

Web Broadcast is in the community catalog of the Music Assistant Marketplace and needs Music
Assistant 2.11 or newer. [Enable the community catalog](https://music-assistant.io/settings/marketplace/#enabling-it)
first, then add Web Broadcast from the Marketplace.

## Configuration

1. In Music Assistant, open the **Marketplace** and add `Web Broadcast`
2. In **Stations** type a name for a station, for example `Kitchen` or `Party Mix`, and press Enter
   or click outside the box. The name appears as a pill in the box. Add as many as you like in the
   same way, then save
3. Each station now appears in the player list, and its address is listed under **Stations** in the
   Web Broadcast settings
4. Enter that address on the device you want to listen on. On a web radio this is usually called
   something like "add station", "my stations" or "custom URL". In VLC use **Open Network Stream**,
   and in a browser just paste it into the address bar
5. Pick the station as the player in Music Assistant and play something

The address is made from your Music Assistant server and the station name in lower case, with
dashes for spaces, like this.

```text
http://192.168.1.10:8097/web_broadcast/kitchen.mp3
```

The device must be on the same network as Music Assistant.

## Settings

### Provider

- **Stations.** The names of your stations, each shown as a pill in the box, with the address of
  each station listed below it. Click the cross on a pill to remove that station. The address is
  made from the station name, so renaming a station changes its address and any device using the
  old one will need the new one. A renamed station is also a new player, so its player settings
  and queue start afresh. If two names would end up with the same address, the second is given a
  number, for example `Kitchen (2)`

### Player

Each station has its own settings page. Most of the standard Music Assistant player settings
apply. The ones for the stream itself are in the output section of the page:

- **Stream URL.** The address to enter on your listening device, shown for you to copy
- **Bit rate.** 128, 192, 256 or 320 kbit/s, 192 by default. A lower bit rate suits a device with
  a slow connection or a small buffer. A change applies the next time the station starts
  streaming, after everyone has stopped listening for a while
- **Song info sent to listeners (ICY).** An advanced setting. **Title and artist** is the default.
  Choose **Title, artist and cover art** for a web radio that can show cover art. The address of
  the picture is then sent along with the song title, and the device loads the picture from Music
  Assistant by itself. Whether it shows up depends on the device, as there is no fixed standard
  for this. A change applies within seconds
- **Playback quality** and **Playback method.** Each has only one choice, compressed (MP3) and
  continuous, because that is how a station always streams. The other choices are shown but cannot
  be picked

The song title and artist are always sent to a listening device that asks for them, so there is no
setting to switch them off.

## How it works

A station behaves like a radio station that is always on the air. While the queue plays it sends
the music, and the rest of the time it sends silence, such as after a stop, at the end of the queue and
between songs. A device can tune in at any time, and one that tunes in while a song plays joins it
part way through, just like switching on a real radio.

Music only plays while someone listens. You can fill the queue and press play before any device
tunes in, and the station starts once one does. When the last device has stopped listening for 10
seconds, the queue pauses, and the next device to tune in carries on from where it paused. A stop
in Music Assistant stays a stop, so a device that tunes in after it hears silence until you press play.

A station whose player is disabled in Music Assistant has no address until the player is enabled
again.

## Known issues and notes

- There is no pause button and you cannot jump to a point within a song, because a broadcast is
  live in the same way a radio station is. Use stop instead, and skip forwards or back to change
  songs
- Volume is set on the listening device. Music Assistant has no volume control for a station
- Devices listening to the same station are not kept in time with each other, so they may be a
  second or more apart. For speakers in the same room that need to play in step, use one of the
  other Music Assistant player providers instead
- A device that cannot keep up skips a little audio instead of holding up the others or being cut
  off
- Stations cannot be grouped with other players
- A station only broadcasts what is played from its Music Assistant queue. Sources that are
  selected on a player, such as Spotify Connect, and announcements are not supported
- The sound is compressed (MP3, 44.1 kHz stereo), so it is not lossless. Lossless formats are not
  offered because a device joining part way through could not play them
- Starting, skipping and stopping are heard only once the device has played out the music it holds
  in reserve. Most devices hold a few seconds, some much more
- A browser tab keeps the audio it has already downloaded. A tab that was paused, or that started
  playing late, plays that stored audio first and then stays behind the station, and an old tab can
  play a song that is no longer in the queue. Reload the tab to hear the station live
- The position shown in Music Assistant can run a second or two ahead of what you hear
- If the address uses the wrong IP address, check the stream server settings of Music Assistant,
  as the address is built from those
- The address is served without a password on the stream server of Music Assistant (plain HTTP,
  port 8097 by default), so anyone on your network who knows a station's address can listen to it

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
