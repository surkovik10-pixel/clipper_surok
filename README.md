<div align="center">
  <h1>clipper_surok</h1>
  <p>A universal tool for editing videos from streams or recordings of Twitch/YouTube and other platforms without any loss.</p>

  ![License](https://img.shields.io/badge/license-MIT-blue?style=for-the-badge)
  ![Python](https://img.shields.io/badge/Python-3.12-green?style=for-the-badge&logo=python)
  ![Platform](https://img.shields.io/badge/Windows-10%2F11-0078D6?style=for-the-badge&logo=windows)
</div>

---

## ✨ Features

- 🔗 Paste a link → watch the stream in the player **without downloading it**
- ✂️ Mark start/end → download **only selected fragments**
- 🔒 Lossless cutting by keyframes (no re-encoding by default)
- ⚡ Parallel HLS segment downloads with retries on connection drops
- ⏸️ Pause and resume — already downloaded segments are not fetched again
- 🎬 Intro, ads and outro — concatenated automatically
- 📤 Optional upload of the finished clip to YouTube
- 🌐 Works with Twitch, YouTube and other platforms supported by yt-dlp
- 🖥️ One-click install: **Python not required**

## 📸 Screenshot

![clipper_surok UI](docs/screenshot.png)

## 🚀 Installation (Windows 10/11)

1. Download the latest release from the [Releases](../../releases) page.
2. **Before extracting** right-click the zip → Properties → check **Unblock** → OK.
3. Extract the archive and double-click **Setup.bat**.
4. Wait 1–3 minutes — Python and libraries will be installed.
5. A **clipper_surok** shortcut appears on your desktop.

You can delete the extracted folder after installation: the app lives in `%LOCALAPPDATA%\clipper_surok`.

**Update:** run Setup.bat from the new version again.

**Uninstall:** delete that folder and the shortcuts.

## 🎬 Usage

1. Paste a Twitch or YouTube VOD link.
2. The player opens immediately — the stream is not downloaded in full.
3. Mark start and end of the clip.
4. Click "Download" — only the selected fragments are fetched.
5. Finished clips are in `Videos\clipper_surok` (the "Clips folder" button).

## 📤 YouTube (bring your own key)

1. [console.cloud.google.com](https://console.cloud.google.com) → new project → enable **YouTube Data API v3**.
2. Credentials → OAuth client ID → **Desktop app** → download JSON → place it in `%LOCALAPPDATA%\clipper_surok` as `client_secret.json`.
3. OAuth consent screen: add your account to Test users.
4. The first upload opens a browser for sign-in.

> API quota: 10,000 units per day per project, one upload — 1,600 (≈6 videos/day). Until the project passes Google audit, videos uploaded via API are private.

## ✂️ About cutting

By default cutting is keyframe-based (like LosslessCut): fast, no quality loss, start may shift by 1–2 sec. "Precise cut" re-encodes the fragment — frame-accurate, but slower.

## 🛠️ Run from source

```bash
git clone https://github.com/surkovik10-pixel/clipper_surok.git
cd clipper_surok
pip install -r requirements.txt
python app.py