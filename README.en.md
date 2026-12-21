# LiquidIsland

[简体中文](README.md) | **English**

A minimalist **iOS 26 Liquid Glass** Dynamic Island for Windows 10/11, powered by **PyQt6 + a real-time OpenGL GLSL water-droplet optical refraction shader**.

> Latest release: **[v2.3.0](https://github.com/byteMa0924/LiquidIsland/releases/latest)** — Adds **Top-Down Real-Time Physics Water** mode (`84×84` live 2D shallow-water PDE, organic single-ring ripples, click depression & inertial drag slosh, 4× MSAA + B-Spline anti-aliasing) with live **Ocean Tint (`0%~100%`)** and **Ripple Frequency (`0%~100%`)** sliders.

## Key Features

- **Dual Material Modes: Crystal Liquid Glass × Real-Time Physics Ocean Surface**:
  - **Liquid Glass**: Seamless concentric rounded-rectangle optical refraction + 5-tap continuous spectral dispersion, tunable live via the **Glass Refraction (`0% ~ 100%`)** slider from pure flat clear glass to full edge-to-center rectangular refraction (zero diagonal seams, zero fisheye).
  - **Top-Down Ocean Surface (Real-Time Physics Water)**: Powered by a live `84×84` 2D shallow-water wave PDE (zero looping animation) featuring organic single-ring ripples, click-to-depress water physics, acceleration-driven inertial slosh, **4× MSAA + 4-tap B-Spline anti-aliasing**, and live **Ocean Tint (`0% ~ 100%`, `0%` = pure crystal-clear water)** & **Ripple Frequency (`0% ~ 100%`, `0%` = calm mirror)** sliders.
  - `WDA_EXCLUDEFROMCAPTURE` loop-free live desktop capture with local pill-area luminance sampling that automatically flips text between dark and light high-contrast themes.
- **Two-Droplet Metaball Snap Fusion & Water Ripple**:
  - Drag any blank area to move freely across monitors (stays expanded while dragging). A hanging translucent droplet emerges at the top-center only when dragging close to the magnetic zone.
  - Approaching the top-center bridges both droplets via a live metaball fusion shader; releasing glides smoothly into place with a soft top-seam sheen and optical water ripple.
- **Large Poster Card × Apple Music-Style Immersive Scrolling Lyrics**:
  - Click-to-expand media pill (stays open on mouse leave, click anywhere outside to collapse); idle clock pill remains hover-to-peek for date and weekday.
  - Drag any corner to steplessly resize (automatically remembered; double-click a corner or use the tray menu to reset). Pulling tall smoothly morphs into an iOS 26 vertical large album-art poster card with remaining time countdown and an inline system volume slider.
  - **Click the large album cover** (or lyrics stage) to smoothly cross-fade into **Apple Music-style centered scrolling lyrics** with feathered top/bottom fades; **click the song title row below** to jump straight to the song page in NetEase CloudMusic via `orpheus://`.
- **Stealth Pin & Liquid Rubber-Band Collapse**:
  - Minimal 42° pushpin button in the top-right corner of the expanded card — **completely invisible at rest (pinned or unpinned)**, fading in softly only when the cursor approaches the top-right corner.
  - Pinning keeps the card open when clicking elsewhere on screen while still allowing 4-corner stepless resizing.
  - Shrinking past the minimum card height enters a **liquid rubber-band squeeze preview** (releasing early springs cleanly back to the compact card); dragging past the threshold smoothly morphs back into the pill, auto-unpins, and preserves your remembered expanded card size.
- **Universal Media Control & NetEase CloudMusic Millisecond Sync**:
  - Native Windows SMTC integration (NetEase CloudMusic, QQ Music, Spotify, Edge/Chrome, Apple Music, etc.).
  - Built-in read-only, non-injecting NetEase CloudMusic memory probe for millisecond-accurate progress, duration, and track ID; automatically fetches `512×512` HD covers, album names (`Artist · Album`), and synced LRC lyrics (NetEase direct + LRCLIB fallback).
- **Single-Instance Guard, Screenshot Mode, Multi-Monitor Memory & 120 FPS Efficiency**:
  - **Global Single-Instance Guard** (Win32 Named Mutex + local IPC): re-launching the shortcut never spawns duplicate processes or tray icons — it brings the existing island to front with an elastic ripple.
  - **Screenshot / Recording Mode (Frozen Backdrop)**: captures and freezes a clean full-canvas backdrop before disabling `WDA_EXCLUDEFROMCAPTURE` and pausing fullscreen auto-hide, so Windows Snipping Tool, WeChat/QQ screenshot, or OBS can capture the Liquid Glass effect cleanly.
  - **Multi-Monitor Multi-Select & Persistence**: check 0, 1, or all monitors simultaneously in the tray menu (sharing one background worker) with automatic persistence across restarts.
  - **60 / 120 FPS Toggle (30 FPS Static Idle)**: `PreciseTimer` high-refresh animation with automatic 30 FPS idle throttling; combined with `GL_UNPACK_ROW_LENGTH` partial capture & GPU upload, total CPU usage stays around ~0.5% at 120 FPS.
  - Inline tray sliders for **UI Font Size (`8pt ~ 16pt`)**, **Glass Refraction (`0% ~ 100%`)**, **Ocean Tint (`0% ~ 100%`)**, and **Ripple Frequency (`0% ~ 100%`)**, plus **Material Style** and **Start with Windows** toggles — all persisted automatically.

## Quick Start (Windows 10/11)

### Option 1: Download Standalone Executable (Recommended, No Python Required)
Download **`LiquidIsland.exe`** from **[Releases](https://github.com/byteMa0924/LiquidIsland/releases/latest)** and double-click to run (zero console window; enable "Start with Windows" right from the system tray).

### Option 2: Run from Source (Python 3.10+)

```powershell
git clone https://github.com/byteMa0924/LiquidIsland.git
cd LiquidIsland

# Create virtual environment and install dependencies
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# Launch
.\.venv\Scripts\pythonw.exe main.py
```

> **NetEase CloudMusic Tip**: Enable **SMTC** in NetEase CloudMusic under *Settings → System* for full HD cover art, album names, real-time progress bar, and synced lyrics.

## Controls & Gestures

| Action | Effect |
| --- | --- |
| Hover idle clock pill | Smoothly expands to show date, weekday & time |
| Click playing media pill | Expands media card (stays open on mouse leave; click outside to collapse) |
| Drag any corner of expanded card | Stepless resize; pull tall for iOS 26 poster card; over-shrink for rubber-band collapse back to pill (double-click corner to reset) |
| Hover top-right of expanded card | Stealthily fades in the minimal Pin button to lock the card open |
| Click poster cover / lyrics stage | Smoothly toggles between large album cover and Apple Music-style scrolling lyrics |
| Drag any blank area | Move freely anywhere on screen (multi-monitor supported; stays expanded while dragging) |
| Drag near top-center & release | Top droplet emerges → two-droplet Metaball fusion → spring glide & optical water ripple |
| Click song title (or compact cover) | Opens the current song directly in NetEase CloudMusic |
| Scroll wheel on pill | Pops out spring-smoothed volume pill (click to mute, drag to adjust, hot-swap safe) |
| Right-click system tray icon | Material style (Liquid Glass / Physics Ocean), screenshot/recording mode, multi-monitor toggle (persisted), 60/120 FPS toggle, live sliders (UI font, glass refraction, ocean tint, ripple frequency), Start with Windows, snap to top, reset card size |

## Acknowledgements

- Dual-SDF clear water-droplet refraction & continuous spectral dispersion optics inspired by [bilalgursen/liquid-glass](https://github.com/bilalgursen/liquid-glass) (Glisse Optics).
- Read-only NetEase CloudMusic timeline probing inspired by [af-desktop/AF-Media-Bar](https://github.com/af-desktop/AF-Media-Bar) and [Kxnrl/NetEase-Cloud-Music-DiscordRPC](https://github.com/Kxnrl/NetEase-Cloud-Music-DiscordRPC).
