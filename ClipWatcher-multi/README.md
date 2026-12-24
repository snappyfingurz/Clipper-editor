# Clip Watcher (Twitch + YouTube)

Records a Twitch **or YouTube** stream overnight, reads its chat, and cuts clips **only** when
chat really reacts: laughing, shocked, hyped or agitated well beyond its normal
level. In the morning, open `clips/index.md` for a short ranked list.

It also clips streams that have **already ended** (see "Ended streams" below).

## YouTube

Set it per channel in `config.toml` / `channels\<name>\config.toml`:

```toml
[stream]
platform = "youtube"
channel = "@SomeStreamer"   # their @handle, "UC..." channel id, or channel URL
stream_delay = 10           # YouTube runs further behind live than Twitch
```

`channels\_youtube_example\` is a ready-made template. Everything else (detection,
clips, captions, shorts) works the same. Differences from Twitch:

* Chat is read from YouTube's own live-chat feed (no API key, no quota). It reads the
  full **Live chat**, not YouTube's filtered "Top chat".
* Channel emotes (`:_lacyLUL:`) count like Twitch emotes, and emoji walls count as emote spam.
* Gift memberships pause scoring briefly, like a Twitch gift bomb.
* While the channel is offline, the recorder and chat reader check every minute and start
  by themselves when it goes live.

## Laughing, screaming and game events

Chat isn't the only sign of a good moment. `events.py` adds two signals (`[events]` in
`config.toml`):

* **Laughing / screaming:** a small sound classifier (CED-tiny, trained on Google's AudioSet)
  scores every second for laughter, screaming/shouting, cheering and music. Unlike plain
  loudness, a game explosion doesn't count as a scream. Clips that are mostly **music** rank
  lower and get a warning in `index.md`, since platforms mute or remove them.
* **On-screen game events (OCR), for any game:** games announce their big moments with big
  text, so **any new big banner** is an event, with no word list or setup needed ("VICTORY",
  "YOU DIED", "ELIMINATED", "FAILED", "LEVEL UP"...). Known moment words from popular games
  rank higher, and fail-type words ("died", "defeat") make the clip read as a fail; add a
  game's own words with `extra_keywords`. Optional per channel: a number jumping
  (`counter_box`: money, score, kills) and something lighting up in a box (`watch_boxes`).
  Only big text counts (`min_text_height`), so subtitles and caption overlays don't, and
  stream alerts ("X just subscribed!") are ignored. Only areas that changed are read, so
  it's light on the CPU.

Install: `python -m pip install numpy onnxruntime rapidocr` and the sound model
(`setup.ps1` does both). **Live:** set `[events] enabled = true` and `watch.py` runs it
beside the recorder; moments chat already clipped are skipped. **Ended streams:**
`vod_clips.py` uses it automatically to check its best candidates (`--no-events` skips this).

To see what it reads on a real clip of a channel: `python screen_events.py clip.mp4` prints the
text in `text_box` / `counter_box` every second; `python sound_events.py clip.mp4` prints the
sound scores. Limit: the sound model can't tell the streamer from a game character laughing
or screaming.

**Titles for any game:** `[shorts] game` names the game in titles and hooks ("Lacy vs GTA 6 is
too funny"). The main config sets `game = "GTA 6"` for the current channels; a channel playing
something else sets its own, and `game = ""` gives titles that don't name a game.

## Ended streams

```powershell
python vod_clips.py https://www.twitch.tv/videos/2934045907
python vod_clips.py https://www.youtube.com/watch?v=XXXXXXXXXXX --top 8
python vod_clips.py <link> --dry-run      # list the moments first, download nothing
```

1. Downloads the stream's **chat replay** (Twitch and YouTube both keep it) into `vod\`.
2. Runs the **same detector** as live clipping on it, with that channel's settings (the config
   whose `platform` + `channel` match the stream; `--config` picks one yourself).
   If chat was too quiet for the live rules to find `--top` moments, it loosens them for
   this stream (it's over, so only its best moments matter); those rank below normal finds.
3. Twitch: clips that **viewers already made** of the stream are a strong sign a moment is
   worth posting. Each group of clips of one moment gets a strength from its views (compared
   with this stream's most-viewed clip, so small channels work too) and from how many
   people clipped it. Chat moments viewers also clipped rank higher (up to ×4), and moments
   chat missed are added if viewers clearly backed them; a lone clip with few views is
   ignored, since anyone can press the clip button (`--no-viewer-clips` turns this off).
   Twitch only shows anonymous visitors a channel's ~100 most-viewed clips per period
   (day / week / month / all time), so this works best on streams from the last few weeks.
4. YouTube: moments people rewatched (the "Most replayed" graph) rank higher, and if chat
   found fewer than `--top`, the most-rewatched spots fill the rest (`--no-heatmap` turns this off).
5. Downloads **only those moments** in 1080p, cuts, captions and makes the shorts, exactly
   like live clips. Clips are named `tw<vod id>-<time>` / `yt<video id>-<time>`; running the
   same link again skips clips already made.

No chat (a normal upload, or chat replay turned off)? It listens to the whole video instead: laughing,
screaming and the loudest spots, plus "Most replayed". `--top auto` picks how many clips by itself.
For webcam movement too, `--mode video --analysis low.ts` finds moments from
webcam movement + loud audio in a low-res copy of the whole stream, like `av.py`
(make the copy with e.g. `streamlink <link> 360p -o low.ts`).

Tune on the saved chat without downloading video: `python replay.py vod\tw2934045907.chat.jsonl`.
Ended YouTube streams need **yt-dlp** (`setup.ps1` installs it, or `python -m pip install -U yt-dlp`);
keep it updated, as YouTube changes often.

Free tools only: `streamlink`, `ffmpeg`, `whisper.cpp` (`whisper-cli`) and
Python 3.11+ (standard library only, no pip packages).

```
config.toml      all settings (commented)
watch.bat        Windows: double-click to start; Ctrl-C stops everything
watch.sh         same for Git Bash / macOS / Linux
watch.py         supervisor: starts the 4 processes below, restarts crashes
recorder.py      streamlink -> ffmpeg 60 s chunks in buffer/ (+ buffer/index.jsonl)
chat.py          anonymous chat reader -> chat.jsonl (Twitch IRC, or YouTube via youtube_chat.py)
youtube_chat.py  YouTube live chat + chat replay of ended streams
twitch_vod.py    Twitch VOD details + chat replay + viewers' clips
events.py        moments from laughing/screaming + on-screen game events (live + ended streams)
sound_events.py  sound classifier: laugh / scream / cheer / music per second
screen_events.py on-screen text (OCR), any game: big banners, counter jumps, HUD boxes lighting up
link_info.py     what a pasted link is: channel, live stream or finished video
vod_clips.py     clips + shorts from an ENDED stream (Twitch or YouTube link)
detector.py      scoring + spike detection -> queue/
cutter.py        cuts clips, captions, vertical versions
report.py        ranks clips, moves extras to clips/maybe/, writes clips/index.md
replay.py        offline tuning on a saved chat log
setup.ps1        Windows installer for the tools
tests/           test scripts (see "Tests")
buffer/ clips/ clips/maybe/ logs/ queue/
```

## Setup (Windows)

1. Open PowerShell and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup.ps1
   ```
   It installs streamlink, ffmpeg and Python with winget if they're missing.
   It also downloads `whisper-cli.exe` and the `ggml-small.en` model into
   `tools\whisper\`.
2. Open a **new** PowerShell window so the new programs are on your PATH.
3. Check `config.toml`. It's already set to `channel = "lacy"`, with
   `vertical = true`.

macOS: `brew install streamlink ffmpeg whisper-cpp`. Linux: install streamlink,
ffmpeg and whisper.cpp with your package manager or build them. On either,
point `whisper_cli` / `whisper_model` in `config.toml` at your files.

## Running

Double-click **watch.bat**, or in PowerShell from this folder:

```powershell
python watch.py
```

**Several channels at once:** double-click **watch_all.bat** (or `python watch_all.py`).
It runs lacy from `config.toml` plus every `channels\<name>\config.toml`
(jasontheween, clix, laurenhamdenn). Each channel file starts with
`extends = "../../config.toml"` and only lists what differs (720p, lighter captions,
10 clips/hour vs lacy's 25). Their clips go to `channels\<name>\clips\`. To add a
channel, copy one of those folders and change `channel`. `python watch_all.py lacy clix`
runs only those.

**Shorts for posting:** watch_all also runs `make_shorts.py`, which turns every clip in
`clips\` into a 1080x1920 short (webcam on top, title over the join, gameplay below,
captions) in `ready to upload\<Streamer>\`, with a `.txt` post caption + campaign hashtags.
Each streamer's `[shorts]` section in their config sets the webcam position (`cam_box`).
Delete or move shorts after posting; `.done.txt` stops them being remade.

Leave the window open overnight; **Ctrl-C** stops everything. If lacy is
offline, the recorder waits and starts automatically when the stream goes
live. If the stream drops and comes back, the gap is recorded so no clip
spans two broadcasts.

Keep the PC awake: Settings → System → Power → Screen and sleep → *Never*
(while plugged in).

In the morning:

* `clips\index.md`: the best moments, best first, with time, length, score,
  reaction type, top chat messages, a suggested title and links.
* For each clip: `NAME.mp4` (raw), `NAME_captioned.mp4`, `NAME_vertical.mp4`
  (1080×1920) and `NAME.txt` (credit line `Streamer: https://twitch.tv/lacy`
  plus the date).
* `clips\maybe\`: clips that didn't make the top 10 for that stream.
* `logs\`: one line per event (went live/offline, spike start/end, clip saved,
  chunk deleted…).

**Disk use** stays bounded. Only ~15 minutes of video is kept in `buffer\`
(~1 GB for 1080p60), rising briefly while a clip is waiting to be cut. Each
clip is ~20–60 MB with all its versions. `chat.jsonl` grows ~30–50 MB per
night; delete it whenever you like (the detector rebuilds from the last 30
minutes).

## How detection works

1. **Noise filter:** drops bots (Nightbot, StreamElements, Moobot, Fossabot,
   Streamlabs + `ignore_users`), `!commands`, bare greetings ("hi", "gn chat",
   "o7"), and giveaway entries. Scoring pauses 60 s after a raid and 20 s after
   a gift bomb. Each chatter counts at most 3 messages per 5 s bin, so one
   spammer can't fake a moment.
2. **Classify** each message as laugh / wow / agitated / hype / lw (W/L floods) /
   emote / ordinary using the word lists in `[reactions]`. "emote" = emote-only
   messages (from Twitch's IRC tags), emoji-only messages, or one word spammed 3+
   times (7TV/BTTV emotes). Add lacy's own emotes there.
3. **Score** every 5 s bin: unique reactors × 2 + reaction messages × 0.5 +
   ordinary messages × 0.1, × 1.5 if one reaction type is ≥ 60 % of the
   reactions.
4. **Hot bin:** ≥ 97th percentile of the last 30 minutes **and** ≥ 4× the
   median **and** ≥ 8 unique reactors. A spike starts when 3 of 4 bins are
   hot. It ends when the score stays under 1.5× the median for 15 s. Spikes
   < 20 s apart merge into one moment.
5. **Limits:** 10-minute warm-up after the stream starts or chat reconnects (a
   chat blip under 60 s doesn't restart it). 3-minute cooldown unless the new
   peak is 1.5× bigger. At most 4 clips per hour.
6. **Clip:** 30 s before the spike to 5 s after it, shifted back by
   `stream_delay` (6 s), 20–120 s long. It's re-encoded so the start is
   frame-accurate. Long spikes keep the 30 s run-up + 90 s around the peak.
7. **Rank:** peak × seconds hot × (reactors ÷ chatters in the previous 10 min).

## Tuning

Every night's chat is saved, so you can test settings without video:

```powershell
python replay.py chat.jsonl
python replay.py chat.jsonl --min-reactors 12 --multiplier 5
```

It prints a minute-by-minute timeline (`#` = spike, `H` = hot, `p` = paused for
a raid/gift), the clips per hour you'd get, each moment's reaction type and top
messages, and a concrete suggestion. Aim for **1–3 clips per hour**.

| Problem | Change in `config.toml` |
|---|---|
| Too many clips | raise `min_reactors` (lacy's chat is big: try 12–20), then `multiplier` (5), then `percentile` (98–99) |
| Too few clips | lower whichever rule `replay.py` says blocked most: `percentile` 95, `multiplier` 3, or `min_reactors` |
| Clip starts too late / misses the setup | raise `pre_seconds` or `stream_delay` |
| Clip starts too early | lower `stream_delay` |
| Clips run on too long after the moment | lower `end_ratio` to 1.2 or `end_quiet_seconds` to 10 |
| Captions too slow | switch to `ggml-base.en.bin`; raise `whisper_threads` |

## Tests

```powershell
python tests\test_detector.py     # classifier + fake chat log: only the 2 real bursts become clips
python tests\test_buffer.py       # 10 h simulation: disk stays bounded, held video survives
python tests\live_tests.py        # live: chat 60 s, record 3 min, cut+caption, 10-min end-to-end
```

`tests\make_fake_chat.py` builds the fake log (quiet chat, sub train, gift
bomb, raid, spammer and two real bursts). `live_tests.py` works in
`tests\live_run\` and never touches your real clips. It saves its output to
`tests\live_results.txt`.
