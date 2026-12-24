# Shorts studio

Turns livestreams into ready-to-post vertical shorts, all in one app that runs in your browser.

- **Watch**: paste any Twitch or YouTube link and it starts by itself.
  - A channel or a live stream: it records while they're live, reads chat, and cuts a clip whenever chat
    really reacts. If they're offline it waits for them.
  - A finished stream or a normal video: it finds the best moments (from the chat replay, or from the sound
    if there's no chat) and clips those. Choose **Auto** or an exact number of clips.
  - Each clip becomes a vertical short (webcam on top, gameplay below, hook text and captions).
- **Library**: every clip, the short made from it, and your own exports. Watch them, copy the post caption,
  or open them in the editor:
  - **Edit short** opens the automatic short with its hook, title, layout and captions all still editable.
  - **Raw clip** opens the raw clip as a fresh project, to edit by hand.
- **Edit**: the editor (timeline, split, delete left/right, freeze frame, captions, sounds, export).

## Start it (Windows)

1. Install [Python 3.11+](https://www.python.org/downloads/) (tick *Add python.exe to PATH*).
2. Double-click **`Start Shorts Studio.bat`**. The first start installs what the app needs, then it opens
   http://localhost:8501 in your browser.
3. Press **Set up** (top right) once to install everything the app needs. It says **Ready** when it's done.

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
