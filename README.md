# Shorts studio

Turns livestreams into ready-to-post vertical shorts, all in one app that runs in your browser.

- **Watch**: pick the streamers, press **Start watching**. While they're live, it records the stream,
  reads chat, and cuts a clip whenever chat really reacts. Each clip becomes a vertical short
  (webcam on top, gameplay below, hook text and captions). It can also clip a stream that already ended.
  You can see each channel's state (waiting, live, problem) and everything it does as it happens.
- **Library**: every clip, the short made from it, and your own exports. Watch them, copy the post caption,
  or open them in the editor:
  - **Edit short** opens the automatic short with its hook, title, layout and captions all still editable.
  - **Raw clip** opens the raw clip as a fresh project, to edit by hand.
- **Edit**: the editor (timeline, split, delete left/right, freeze frame, captions, sounds, export).

## Start it (Windows)

1. Install [Python 3.11+](https://www.python.org/downloads/) (tick *Add python.exe to PATH*).
2. Double-click **`Start Shorts Studio.bat`**. The first start installs what the app needs, then it opens
   http://localhost:8501 in your browser.
3. In **Watch → Setup**, press **Run setup** once to install streamlink, ffmpeg and Whisper.

Keep the app's window open while you use it: closing it stops the app and the clip watcher.

## Folders

| What | Where |
|---|---|
| The app (server + page) | `clipping/py file/` (`app.py`, `studio.py`, `web/`) |
| The clip watcher | `ClipWatcher-multi/` (each channel's settings: `channels/<name>/config.toml`) |
| Clips | `ClipWatcher-multi/<clips folder>/` per channel |
| Automatic shorts | `ClipWatcher-multi/ready to upload/<Streamer>/` (each with its `.txt` post caption and `.project.json`) |
| Your exports | `clipping/py file/ready to upload/` |

Videos, captions, recordings and projects are kept out of git (see `.gitignore`).
