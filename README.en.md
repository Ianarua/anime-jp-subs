# anime-jp-sub

[简体中文](README.md) | **English**

Automatically generate **Japanese subtitles with hiragana furigana (for both Kanji and Katakana)** for anime and losslessly mux them into `.mkv` in a single pass.

Supports common video formats including `.mkv`, `.mp4`, `.mov`, and `.ts`. Episodes that already contain a Japanese subtitle track are skipped automatically, with zero video or audio re-encoding (non-MKV files are losslessly remuxed to `.mkv` after confirmation, and originals are moved to the Recycle Bin).

![Japanese subtitles with hiragana furigana preview](docs/images/subtitle-preview.jpg)

---

## Key Features

- **SudachiPy Japanese Morphological Segmentation**: Combines Whisper word-level timestamps with Japanese morphological boundaries for natural line breaks.
- **Kanji + Katakana Dual Furigana ASS**: Adds hiragana readings above both Kanji and Katakana; positioned with real font metrics so ruby annotations stay centered above each word in PotPlayer, MPV, and libass.
- **Optional LLM Polish**: For shows with lots of proper nouns, connect DeepSeek, OpenAI, Qwen, or **any OpenAI-compatible API**.

---

## Quick Start

### 1. Install Python
Install **Python 3.10+** (on Windows, make sure to check `Add Python to PATH` during installation).

### 2. One-Click Launch
Double-click **`start.bat`** in the project root folder:
- On first launch, it automatically installs Python dependencies and opens the local Web UI at `http://127.0.0.1:8765`.

### 3. Check Tools & Model in "Environment & API"
- **ffmpeg / MKVToolNix**: If missing, click **"Auto-Download Missing Tools"** to automatically download official builds into the project's `tools/` folder.
- **Whisper Model (`large-v3`, ~3 GB)**: In the `Whisper Model (large-v3)` card, optionally click **"Change Folder"** to pick a custom location, choose a source (`Mirror` or `HuggingFace`), and click **"One-Click Download Missing Model"** to fetch missing files via `huggingface_hub`, or click **"Open Folder"** to place the 5 required files manually:
  - HuggingFace: https://huggingface.co/Systran/faster-whisper-large-v3/tree/main
  - Mirror (China): https://hf-mirror.com/Systran/faster-whisper-large-v3/tree/main
  - Required 5 files: `model.bin`, `config.json`, `tokenizer.json`, `preprocessor_config.json`, and `vocabulary.json` (or `vocabulary.txt`)

---

## Feature Overview

### Subtitle Processing
Pick an entire anime/season folder or multi-select specific video files inside the built-in browser; if non-MKV videos are included, a confirmation dialog appears before losslessly remuxing them to `.mkv`.

![Subtitle processing workspace](docs/images/webui-work.png)

### Environment & API
Shows live GPU / CUDA and cuBLAS runtime status along with a per-file checklist for all 5 Whisper model files (with custom folder picker and one-click download). Includes 10+ OpenAI-compatible provider presets plus custom endpoint support, isolated per-provider API key storage, and one-click **Test Connection**.

![Environment check and LLM API configuration](docs/images/webui-env.png)

---

## Series Name Dictionary (`furigana_dict.txt`)

- **Silent First-Run Pre-Seeding**: On a new anime folder's first run (when no dictionary exists yet), the tool silently queries Bangumi using the video filename and folder name to pre-populate main character surnames, given names, and hiragana readings (never overwrites an existing dictionary).
- **Candidate Review**: After processing a show, high-frequency Kanji proper-noun candidates are collected automatically. Click **"Review Name Dictionary →"** in the log header (or switch to the Name Dictionary tab) to jump straight to the show you just processed, then click **"Add"** to move candidates into the key-value editor to refine their readings.

---

## Q&A

**Q: Is an LLM API required, and how much does it cost?**  
A: Not required—the entire pipeline works locally by default. When enabled, the LLM only lightly polishes homophone typos and proper nouns in the local Whisper transcript (fixing only a few misheard words), so token usage is low (around ¥0.01–0.03 / under $0.005 per episode with DeepSeek during off-peak hours).

**Q: In PotPlayer, why are all the furigana readings piled up at the bottom of the screen instead of sitting above the Kanji?**  
A: Right-click PotPlayer → Subtitles → uncheck **"Ignore ASS/SSA subtitle styles"**.

**Q: I have an NVIDIA GPU, why does "Environment & API" warn that it will fall back to CPU?**  
A: When only the GPU driver is installed without CUDA Toolkit, `ctranslate2` may be missing `cublas64_12.dll` / `cublasLt64_12.dll`. Run `pip install nvidia-cublas-cu12` inside `.venv`, or place those two DLLs into the `ctranslate2` directory shown in the UI and restart.

**Q: Why did the final step fail with Access Denied (`WinError 5`) when replacing the original video?**  
A: Usually a BitTorrent client (such as qBittorrent) is seeding and locking the file handle. Pause that torrent before processing.

---

## Project Structure

```text
anime-jp-sub/
├── start.bat                 # Windows one-click launcher (bootstraps .venv & opens Web UI)
├── scripts/                  # No-install entry scripts (run_jp_sub.py / furigana.py)
├── src/anime_jp_sub/
│   ├── core/                 # Data models, layered & multi-provider config, logging
│   ├── tools/                # External tool locator & official source auto-downloader
│   ├── media/                # ffprobe inspection, audio extraction, single-pass lossless mux & verify
│   ├── asr/                  # Whisper ASR, GPU/model checks, SudachiPy segmentation, optional LLM polish
│   ├── subtitle/             # SRT I/O, font metrics, SudachiPy tokenizer, Bangumi auto-dict, ASS builder
│   ├── app/                  # CLI entry, batch runner, doctor check, zero-dependency Web UI backend
│   └── assets/
│       ├── fonts/            # Bundled fallback font
│       └── web/              # Single-page Web UI frontend
├── docs/images/              # README preview & UI screenshots
├── config.example.ini        # Manual configuration template
└── requirements.txt          # Python dependencies
```
