# Shorts editor: UI redesign, Pass 1 (design plan and token spec)

Status: **draft for approval.** No UI code until this is signed off.

**Target:** desktop web, served locally by `app.py` at `http://localhost:8501` and used in Chrome or Edge.
**Stack:** stays as it is: plain HTML, CSS custom properties and vanilla JS (`web/`), with no build step.
Reasons:
- `start editor.bat` keeps working.
- The PC is short on memory.
- `app.js` already has about 1,450 lines of working playback, canvas, timeline and undo logic.
- Moving to React or Tailwind would mean rewriting all of that before any UI gets better.

Pass 2 restructures `index.html` and `style.css` and refactors `app.js` into clearly separated sections. It does not port to a framework.

---

## 0. Reality check: the brief compared with what this editor does

The brief is written for a general-purpose editor. This editor makes one thing: a **1080×1920 short**. Its layout options are a webcam band above gameplay, or the full video over a blurred copy. On top of that it has a hook title, spoken captions, inserted videos and photos, and sound overlays. The renderer (`make_shorts.render_timeline`) defines what can be exported. **Any control with no renderer behind it is either left out, or added as a backend task with its own approval.** Nothing will be a fake button.

| Brief item | Decision |
|---|---|
| Templates (16:9 YouTube, 9:16 Reel) | Becomes **Layout presets**: *Webcam + gameplay*, *Full video*, and later *Gameplay only*. The output stays 9:16, so a 16:9 template would lie about what you get. |
| Aspect-ratio toggle | Becomes a **preview frame toggle**: *Clean*, *Safe-zone overlay* (where TikTok, Reels and Shorts put their buttons and text) and *Original*. This is more useful than a real ratio switch, which the renderer can't do. |
| Direct manipulation on the stage | **Yes:** drag the **hook** up and down (`hook_y`), drag the **captions** up and down (`caption_margin`), and use corner handles to resize the hook (`hook_size`). Snap guides at the centre, the webcam/gameplay seam and the platform safe-zone edges. The webcam and gameplay crop boxes stay in the Inspector's source view, because they are drawn on the original frame, not on the output. No rotation, since the renderer has none. |
| Split, Ripple Delete, Zoom Fit, Snap | Exist or are cheap. The video track is **already magnetic**: it's an ordered list, so deleting closes the gap. |
| Speed, Freeze Frame, Detach Audio | **Need backend work** in `render_timeline` (setpts/atempo, a still from tpad, a separate audio item). Shown in the action strip only once they render. Listed as Pass 2b. |
| Colour, Noise Reduction, Background Removal, Keyframes, Ducking | **Out of scope for now.** No placeholders, no "coming soon". *Auto-duck music under speech* is a good first Pro feature later, because overlays and captions already give the speech times. |
| Source Tape | **Yes**, front end only. One continuous reel of every bin item from the existing `/media/lib/...` URLs. Press `I` and `O` to mark, then `,` or `Insert` to drop the range at the playhead. |
| AI co-editor | The "AI" parts here are **Suggest hooks/titles** (`hooks.py`, offline), **Auto captions** (Whisper) and **Auto-find webcam** (`camdetect.py`). They follow the trust rules (§6). There is no chat assistant. |
| Hold-to-compare Original/Edited | **Yes:** hold `\` to draw the untouched source frame letterboxed on the stage. |
| Light mode | Tokens are defined here (§1.1). It will be built after the dark theme ships. |

The **Get clips** page (Drive import) goes away as a separate page. It moves into the left rail's **Import** tab, and the clip list becomes the **Clips** bin. That leaves one screen.

---

## 1. Token system

All tokens are CSS custom properties on `:root`. The light theme overrides them on `[data-theme=light]`.

### 1.1 Surfaces and text (contrast measured, WCAG 2.1)

| Token | Dark | Light | Used for |
|---|---|---|---|
| `--bg-0` | `#111214` | `#F4F5F7` | App background, stage surround, timeline track bed |
| `--bg-1` | `#16171A` | `#FFFFFF` | Docked panel bodies |
| `--bg-2` | `#1B1D21` | `#ECEEF1` | Panel headers, top bar, status bar, action strip |
| `--bg-3` | `#24262B` | `#E2E5EA` | Inputs, buttons, slider tracks |
| `--bg-4` | `#2E3036` | `#D6DAE0` | Hover and pressed for `--bg-3` |
| `--line` | `#2A2C31` | `#D3D7DD` | 1px hairlines between docked zones |
| `--line-strong` | `#3A3D44` | `#B9BEC7` | Input borders, track separators |
| `--text-1` | `#ECEDEF` | `#16181C` | Primary labels and values: **14.4:1** on bg-2 |
| `--text-2` | `#B9BCC3` | `#4A4F59` | Secondary labels: **8.9:1** on bg-2 |
| `--text-3` | `#9599A2` | `#5F6570` | Hints and placeholders: **4.6:1 at worst** (on bg-4), so it passes AA everywhere |

There is no text dimmer than `--text-3`. Disabled controls use `opacity: .45` **and** `cursor: not-allowed`, and every disabled control has a tooltip saying why (for example "Nothing to undo").

### 1.2 Accent and status (one accent, used only where it counts)

| Token | Value | Rule |
|---|---|---|
| `--accent` | `#1F6FD1` | **Export**, the selected tab underline, the playhead, focus rings, slider fill. White text on it: **4.94:1** |
| `--accent-hover` | `#2B74DA` | White text: 4.55:1 |
| `--accent-text` | `#6CB0FF` | Accent used as text or icons on dark: 7.5:1 on bg-2 |
| `--ok` | `#5FD38D` | "Saved", "Done" |
| `--warn` | `#F2C14E` | Low-confidence captions, music warnings |
| `--danger` | `#FF8A80` | Error text, and destructive actions **only on hover** (they rest neutral) |
| `--danger-bg` | `#3A1E1E` | Error banner fill |

### 1.3 Track category colours (fills are muted, borders carry the 3:1 non-text contrast)

| Category | Fill | Border / waveform | Label | Where |
|---|---|---|---|---|
| Clip (main video) | `#2E4A7A` | `#5B8FE0` | white, 8.8:1 | Video track: pieces of this clip |
| Overlay (inserted video/photo) | `#3B3E86` | `#8189F0` | white, 9.5:1 | Video track: other videos and photos |
| Audio | `#1F5B55` | `#3FC1B0` | white, 7.8:1 | Sound lanes |
| Text and captions | `#6B4E12` | `#F2B541` | white, 7.7:1 | Hook lane and caption lane |

**Selection** is a 2px `--text-1` ring plus a 1px `--accent` outer ring. It never changes the fill, so a clip's category stays readable while it's selected.
Photos show a small image icon in their label so they can be told apart from overlay videos without needing a fifth colour.

### 1.4 Spacing, size, radius, elevation

- Spacing is a 4px base: `--s-1: 4px`, `--s-2: 8px`, `--s-3: 12px`, `--s-4: 16px`, `--s-6: 24px`.
- Control height is 28px (desktop). Icon buttons are 28×28 inside a **32×32 hit area**. Touch (`pointer: coarse`) raises both to **40px**.
- Radius: `--r-1: 4px` for controls and clips, `--r-2: 6px` for menus and popovers. **Docked panels have no radius.** They sit flush, separated by `--line`.
- Elevation: none for docked zones. Popovers and menus get `0 4px 12px rgb(0 0 0 / .35)` plus a 1px `--line-strong` border. That is the only shadow in the app.

### 1.5 Typography

- UI font: `"Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif`. This is Windows' own humanist sans, with no web-font download.
- Sizes: `--fs-12` (hints, track labels, status bar), `--fs-13` (body, controls, the default), `--fs-14` (panel titles, project title), `--fs-16` (empty-state headline only). **Nothing below 12px.**
- Weights: 400 and 600 only.
- Numbers: every timecode, duration, slider value and size uses `font-variant-numeric: tabular-nums`. Timecodes use `"Cascadia Mono", Consolas, monospace` 13px in the `M:SS.f` format. In Pro Mode they show frames (`M:SS:FF`, 30 fps).

### 1.6 Icons and motion

- Icons are inline SVG with a 1.5px stroke on a 16px grid and `currentColor`, in a single `icons.js` sprite. They **replace all the emoji in the UI chrome**: emoji render inconsistently and look noisy. Emoji stay only in user content (the hook's emoji field).
- Motion uses `--t-fast: 90ms` (hover and press), `--t-med: 160ms` (panel collapse, magnetic close-gap slide, snap flash) and `cubic-bezier(.2,0,0,1)`. No bounces, no decorative motion. Under `prefers-reduced-motion: reduce` all durations are 0ms.
- Focus: `outline: 2px solid var(--accent-text); outline-offset: 2px` on `:focus-visible`, and never removed.

---

## 2. Layout map: 6 docked zones

```
┌──────────────────────────────────────────────────────────────────────────────────────────┐
│ ① TOP BAR 44px  [≡] Project title (editable)·Saved✓ │ ↶ ↷ │      [Simple|Pro]  [Export ▸] │
├──────────────┬──────────────────────────────────────────────────────┬────────────────────┤
│ ② LEFT RAIL  │ ③ STAGE                                              │ ④ INSPECTOR        │
│ 280px        │                                                      │ 320px              │
│ (collapses   │            ┌───────────┐  ← 9:16 frame, the brightest │ (collapses to      │
│  to a 44px   │            │   hook    │    thing on screen           │  0; ⇧Tab or the    │
│  icon strip) │            │  ──seam── │                              │  edge tab reopens) │
│ Clips│Media  │            │ captions  │                              │ contextual:        │
│ Audio│Import │            └───────────┘                              │ only what the      │
│ [Source tape]│  ── transport 40px: tc · ⏮ ◀ ▶ ▶ ⏭ · frame ▾ · ⛶ ──  │ selection needs    │
├──────────────┴──────────────────────────────────────────────────────┴────────────────────┤
│ ⑤ TIMELINE (height resizable, default 34%)                                               │
│   action strip 36px: Split · Delete · Add media · │ Snap · Zoom − ▬ + · Fit              │
│   minimap 20px: the whole short, viewport window, playhead                              │
│   ruler 22px · Text lane (hook) · Video track (magnetic) · Captions · Audio lanes…     │
├──────────────────────────────────────────────────────────────────────────────────────────┤
│ ⑥ STATUS 24px  "Split (S): cuts the piece under the playhead in two, nothing is lost" [i] │
└──────────────────────────────────────────────────────────────────────────────────────────┘
```

Panel widths and the timeline height are resizable with the 5px hairline gutters that exist now. They are saved in `localStorage`, and double-clicking a gutter resets it. Below 1280px wide, the Inspector starts collapsed. Below 1024px, the left rail does too.

### Zone by zone: Layer 1 (always visible) and Layer 2 (progressive disclosure)

**① Top bar**
- **Layer 1:**
  - The project title, which is `settings.title` and also the output file name. Click it to edit inline; Enter or blur saves.
  - The save state: "Saving…", then "Saved ✓", or "Not saved, retry" when there's an error.
  - Undo and Redo with tooltips that name the action ("Undo Split clip", "Redo Move hook").
  - The **Simple | Pro** segmented toggle.
  - **Export**, the only `--accent` button.
- **Layer 2:**
  - The `≡` menu: switch clip (this replaces the `videoPick` select), open the "ready to upload" folder, keyboard shortcuts sheet, theme, and hover-hints on/off.
  - The Export split-arrow, with *Export and open folder* and *Copy post caption*.

**② Left rail**
- Tabs: **Clips** (the downloaded clips, which also replaces the Get clips list), **Media** (the media library), **Audio** and **Import** (Drive links for clips or audio).
- **Layer 1:**
  - One-column list of thumbnails with name and duration. A list, not a grid, so the panel never scrolls sideways.
  - The bin's own vertical scroll is the only scroll.
  - Hover shows `+` (insert at the playhead). Items can be dragged onto the timeline.
  - The search box appears once a bin has more than 8 items.
- **Layer 2:**
  - The **Source tape** toggle, at the bottom of the rail. On: the stage shows the bin as one reel, the transport scrubs it, `I`/`O` mark a range, and `Insert` puts the range in at the timeline playhead.
  - On the Import tab: the Drive folder picker (the tile grid that exists now), shown in the rail inside a full-height sheet.
- **Empty state:** the whole bin is a dropzone ("Drop videos, photos or sounds here"), with **Choose files…** and **Paste a Drive link** below it.

**③ Stage**
- **Layer 1:**
  - The 9:16 canvas on `--bg-0`.
  - Transport: timecode / total, Home, frame back, Play (Space), frame forward, End.
  - The **frame toggle**: Clean, Safe zones or Original.
  - **Full preview** (`F`), which hides every zone except the stage and transport. `Esc` exits.
- **Layer 2:**
  - On-canvas handles show up only when you hover or select the hook or captions: move, resize, snap guides.
  - Hold `\` to compare with the original.
  - During export, the progress sits **over the bottom of the stage** (it replaces the floating `renderBox`).

**④ Inspector** (contextual; §3 lists the content for each state)
- **Layer 1:** the 3–5 most-used controls for the current selection, always as the first group.
- **Layer 2:** further groups collapsed under **+ More settings**. Which groups are open is remembered **per selection type** in `localStorage`.
- **Pro-only rows** appear in Pro Mode and are marked by a small `PRO` caption on the group. There is no lock icon, and nothing paid.

**⑤ Timeline**
- **Layer 1:**
  - Action strip: **Split (S)**, **Delete (Del: closes the gap)**, **Add media**, then a separator, **Snap (N)**, the zoom slider and **Fit (Shift+Z)**. That's 6 groups. Undo and Redo stay in the top bar so they aren't duplicated.
  - Minimap: the whole short in category colours, a draggable viewport box, and the playhead. Click it to jump, and drag the box to pan.
  - Tracks from top to bottom:
    - **Text** lane: one block for the hook, the full length of the short (click it to select the hook).
    - **Video** track: magnetic. Pieces sit flush; dragging reorders them; dragging edges trims. Trims never touch the file, and pulling an edge back restores the footage.
    - **Captions** lane.
    - **Audio** lanes: one per sound, plus "Clip audio" with the waveform of the main clip.
- **Layer 2:**
  - Waveform zoom: while an audio edge is being trimmed, its lane grows to 64px and the waveform is redrawn larger.
  - Pro: frame timecodes on the ruler, per-lane mute and solo, and trimming one frame with `,`/`.` and `Alt`.

**⑥ Status bar**
- **Layer 1:**
  - On the left, a one-line hint for whatever the pointer is over or has keyboard focus, taken from each control's `data-hint` and `data-key`. Example: *"Delete (Del): removes the piece and closes the gap. Undo brings it back."*
  - On the right, the background jobs (downloads, captions, export) with small progress bars, replacing `#topStatus`.
- **Layer 2:** `[i]` turns hints off and is remembered. With hints off, the bar shows only the jobs.

---

## 3. State map

Each state defines the Inspector's content, the actions that are enabled, and the status bar text. "Disabled" always comes with a reason in the tooltip.

| State | When | Stage | Inspector | Timeline / action strip | Other |
|---|---|---|---|---|---|
| **S0 First run (no clips at all)** | `videos == []` | A centred empty card in `--fs-16`: *"Bring in a clip to start"*, with **Paste a Drive link** (opens Import) and **Choose files…**, plus one line explaining layout presets | Hidden | Hidden. The rail is open on Import | Export disabled: "Add a clip first" |
| **S1 Clip open, untouched** | Clip loaded, default settings | The live preview, with layout detection running in the background | **Project** (S2), with a one-time tip: *"Pick a layout preset, then press Space to play"* | Full | — |
| **S2 Nothing selected** | Click empty track space or press `Esc` | Preview | **Project settings.** L1: **Layout preset** (Webcam + gameplay / Full video), **Auto-find webcam & gameplay** with its source view and the red/green boxes, **Captions on/off**. L2: *Hook & title ideas*, *Post caption* (title, hashtags, @mention, streamer name), *Clip's own sound %*. Pro: webcam/gameplay numeric sliders, game zoom and offsets | Split works on the piece under the playhead. Delete disabled: "Select something to delete" | — |
| **S3a Clip piece selected** | Click a main piece | Preview, with the piece's range outlined in the minimap | **Clip piece.** L1: In, Out, Duration (numeric, frame-nudge), **Layout** (shortcut into the S2 crop boxes for this clip), **Clip sound %**. L2/Pro: speed, freeze and detach once 2b ships | Split, Delete (disabled if it's the last piece: "A short needs at least one piece") | — |
| **S3b Overlay video selected** | | Preview | L1: **Fit / Fill**, **Volume**, In/Out. L2: *Replace with…* | Split, Delete | — |
| **S3c Photo selected** | | Preview | L1: **Show for (s)**, **Fit / Fill**. L2: *Replace with…* | Split, Delete | — |
| **S3d Sound selected** | Click an audio block | Preview | L1: **Volume**, **Fade in**, **Fade out**, Start, Length. L2: *Trim inside the sound* (in point), *Loop to end* (Pro, after backend) | Split (splits the sound), Delete | Its lane grows and its waveform is drawn larger |
| **S3e Hook selected** | Click the hook on the stage or in the Text lane | Handles on the hook, with snap guides | L1: **Hook text**, **Emoji**, **Size**, **Position** (Auto on the seam / custom). L2: *Suggest hooks* (chips) | Delete becomes "Clear hook" | — |
| **S3f Caption selected** | Click a caption block, or the captions on the stage | Captions handle (vertical drag) | L1: **Text** of this line, Start, End, plus the style for all captions: **Size**, **Colour**, **Position**. L2: *All captions* table, *Remake captions* (model, words per line; model choice is Pro) | Split (splits the line's text at the playhead), Delete | Low-confidence words are underlined in `--warn` |
| **S4 Multi-select** | Shift-click for a range, Ctrl-click to toggle, or a marquee drag on empty track space | Preview | *"3 pieces selected"*, total duration, and only the shared controls (Fit/Fill when they are all overlays, Volume when all have sound) | Delete (closes all gaps as **one** undo step). Drag moves them as a block. Split disabled: "Split works on one piece" | — |
| **S5 Playing** | Space | Live | Unchanged, but edits still apply live | The playhead follows, auto-scrolling the view | — |
| **S6 Working (background job)** | Captions, detection, downloads | The preview is still usable | The button that started it becomes a progress row with **Cancel** (if possible) | Usable | A job chip in the status bar. Nothing is ever blocked by a modal |
| **S7 Exporting** | Export pressed | A bar over the bottom of the stage: "Exporting… 42%". Editing stays allowed: export uses the settings saved at the moment you pressed it (that's how `run_render` works now, which is good) | Unchanged | Usable | The Export button shows its progress. **When done:** the bar becomes ▶ *Watch*, *Show in folder*, *Copy post caption* |
| **S8 Error recovery** | — | The error is always shown **where the action was**, in `--danger-bg`, saying **what failed and offering one recovery button** | | | See below |

**S8: concrete errors and how to recover** (all of these exist in `app.py` today):

| Failure | Message | Recovery button |
|---|---|---|
| Captions: out of memory | "Not enough free memory for captions." | **Try smaller model** (forces `base` or `tiny`) · *How to free memory* (link) |
| Drive: refused or quota | "Google refused this file: it isn't shared publicly, or it hit today's download limit." | **Retry** · **Open in Drive** |
| Drive: folder unreadable | "Couldn't read that folder. Make sure it's shared as *Anyone with the link*." | **Try again** |
| Timeline file missing | "*X.mp4* on the timeline is missing from the media library." | **Remove it from the timeline** · **Replace with…** |
| Auto-find: no OpenCV | "Auto-find needs OpenCV." | **Copy install command** |
| Auto-find: nothing found | "Couldn't find a webcam: drag the red box onto it." | (Highlights the box) |
| Export failed | The first line of the ffmpeg error | **Retry export** · *Copy full error* |
| Save failed or server gone | "Changes aren't being saved: is the editor window still open?" (shown in the top bar's save state) | **Retry now**. Edits are queued, never lost |
| Hook image (no Edge) | "Hook is drawn as plain text because Microsoft Edge wasn't found." | — (a notice, not an error) |

---

## 4. Interaction rules (how the brief's mechanics apply here)

- **Live editing:** scrubbing, trims, slider drags and on-stage drags redraw the canvas in the same frame. That's how it works now and it stays that way. The hook PNG is the only thing that waits for the server (350ms debounce); until it arrives, the old one stays scaled.
- **Smart slider** (one shared component, replacing the `.rng` label and output):
  - Drag it, or click the value to type a number and press Enter.
  - `←`/`→` nudge by one step; `Shift` gives ×0.1 fine steps, for dragging too.
  - **Double-clicking the label or thumb resets the default.**
  - The value uses tabular-nums with its unit.
- **Transparent automation:** **Auto-find webcam**, **Auto (gameplay)** and **Suggest** never change things invisibly.
  - The boxes and sliders **animate to their new values** (160ms).
  - The Inspector flashes the controls that changed.
  - The status bar says what changed: *"Webcam box moved to top-left, gameplay zoom 120%"*.
  - **Each run is one undo step.**
- **Undo:** it covers **all** settings, not only the timeline and sounds as it does now.
  - Every change is a named entry ("Move hook", "Change caption size").
  - Continuous drags merge into one entry.
  - 200 steps, kept for each clip while the page is open.
  - Auto-save stays as it is.
- **No mode traps:**
  - Pasting a copied piece (`Ctrl+C` / `Ctrl+V`) inserts it at the playhead and selects it.
  - Dropping media mid-piece splits that piece and inserts there (this exists now).
  - Nothing ever answers with "not allowed". A disabled control says why instead.
- **Hick and Fitts:**
  - The action strip has 6 groups.
  - Delete rests neutral, turns `--danger` on hover, and sits at the **left** of the timeline, far from Export at top-right.
- **Keyboard:**
  - `Space` play
  - `←`/`→` move one frame, `Shift` for one second
  - `Home`/`End`
  - `S` split
  - `Del` delete
  - `Ctrl+Z`/`Ctrl+Y` undo and redo
  - `N` snap
  - `Shift+Z` fit
  - `+`/`-` zoom
  - `F` full preview
  - `\` compare
  - `I`/`O` and `Insert` on the source tape
  - `Esc` deselects
  - `?` opens the shortcuts sheet
  - Every zone is a landmark with `aria-label`; `F6` cycles focus between zones.

## 5. Simple and Pro Mode

| | Simple (default) | Pro adds |
|---|---|---|
| Layout | Preset plus auto-find and the drag boxes | Numeric webcam and gameplay sliders, game zoom and offsets |
| Captions | On/off, size, colour, position, edit text | Whisper model, words per line, the full table, frame-accurate times |
| Timeline | Split, delete, trim, reorder, add | Frame timecode, mute and solo per lane, frame trim keys, marquee multi-select |
| Audio | Volume, fades | Clip-audio level per piece; auto-duck once built |

The toggle is remembered. Switching modes never changes the edit, only which controls are visible.

## 6. Trust rules for the automatic features

1. **Scope** is shown in the button itself: "Make captions **for this clip**", "Find webcam **in this clip**".
2. **Plan first** only where it is multi-step. *Remake captions* warns that it "replaces your N edited lines" and offers **Replace** or **Cancel**. That is the only confirm dialog in the app.
3. **Inspectable results:** captions become ordinary editable lines, the webcam result becomes the ordinary boxes and sliders, and a picked hook becomes the ordinary text field.
4. **Confidence:** Whisper's per-word probability is added to `transcribe.py`'s output (a small backend change). Words below 0.6 get a `--warn` underline and the Inspector lists them under *"Check these words"*.
5. **One undo per run**, with a summary such as "Undo Auto captions (24 lines)".

---

## 7. Pass 2 plan (once this is approved)

- **2a, UI only** (no backend changes except confidence scores):
  - tokens and icons
  - the 6-zone shell
  - the Get clips page folded into the left rail
  - the contextual Inspector
  - action strip, minimap and text lane
  - status bar hints
  - smart sliders
  - undo for all settings
  - direct manipulation of the hook and captions
  - multi-select
  - full preview and compare
  - Simple/Pro
  - empty and error states
  
  Checked in the browser pane against the real clips in `drive downloads/`.
- **2b, renderer features:** speed, freeze frame and detach audio in `make_shorts.render_timeline`. Each is added to the UI only once it exports correctly.
- **2c:** light theme, Source tape, auto-duck.

The pre-redesign backup (`py file - backup before premiere layout/`) stays as it is. Before 2a starts, I'll make another backup of the current `web/` folder.
