# anime-jp-sub

[简体中文](README.md) | **English**

Automatically generate **Japanese subtitles with hiragana furigana (for both Kanji and Katakana)** for downloaded Japanese anime `.mkv` files and losslessly mux them back into the original video in a single pass.

Episodes that already contain a Japanese subtitle track are skipped automatically, with zero video or audio re-encoding.

![Japanese subtitles with hiragana furigana preview](docs/images/subtitle-preview.jpg)

---

## Key Features

- **SudachiPy Japanese Morphological Segmentation**: Combines Whisper word-level timestamps with Japanese morphological boundaries for natural line breaks.
- **Kanji + Katakana Dual Furigana ASS**: Adds hiragana readings above both Kanji and Katakana; positioned with real font metrics so ruby annotations stay centered above each word in PotPlayer, MPV, and libass.
- **Free Local-Only Mode & Optional LLM Polish**: Runs completely offline with no API key required; for shows with lots of proper nouns, optionally connect DeepSeek, OpenAI, Qwen, or **any OpenAI-compatible API**.

---

## Quick Start

### 1. Install Python
Install **Python 3.10+** (on Windows, make sure to check `Add Python to PATH` during installation).

### 2. One-Click Launch
Double-click **`start.bat`** in the project root folder:
- On first launch, it automatically creates `.venv`, installs Python dependencies, and opens the local Web UI at `http://127.0.0.1:8765`.

### 3. Check Tools & Model in "Environment & API"
- **ffmpeg / MKVToolNix**: Automatically detected if already on your system `PATH`; otherwise click **"Auto-Download Missing Tools"** to download official builds directly into the project's `tools/` folder.
- **Whisper Model (`large-v3`, manual download, ~3 GB)**: Click **"Open Folder"** in the `Whisper Model (large-v3)` section and place the 5 required files inside:
  - HuggingFace: https://huggingface.co/Systran/faster-whisper-large-v3/tree/main
  - Mirror (China): https://hf-mirror.com/Systran/faster-whisper-large-v3/tree/main
  - Required 5 files: `model.bin`, `config.json`, `tokenizer.json`, `preprocessor_config.json`, and `vocabulary.json` (or `vocabulary.txt`)

---

## Web UI Overview

### Subtitle Processing
Pick an entire anime/season folder or multi-select specific `.mkv` episodes inside the built-in browser. Displays a live stage progress bar (Extract Audio → Whisper Transcription → LLM Polish → Furigana Mux → Verify & Replace), real-time logs, and a safe mid-run **Cancel** button.

![Subtitle processing workspace](docs/images/webui-work.png)

### Environment & API
Shows live GPU / CUDA and cuBLAS runtime status along with a per-file checklist for all 5 Whisper model files. Includes 10+ OpenAI-compatible provider presets plus custom endpoint support, isolated per-provider API key storage, and one-click **Test Connection**.

![Environment check and LLM API configuration](docs/images/webui-env.png)

---

## Series Name Dictionary (`furigana_dict.txt`)

After processing a show, high-frequency Kanji proper-noun candidates are automatically collected in that anime's folder.

- Once processing completes in the Web UI, click **"Review Name Dictionary →"** in the log header (or switch to the Name Dictionary tab) to jump straight to the show you just processed.
- Click **"Add"** on any candidate on the right to move it into the key-value editor on the left and refine its hiragana reading, or switch to any custom anime folder at any time.

---

## Q&A

**Q: In PotPlayer, why are all the furigana readings piled up at the bottom of the screen instead of sitting above the Kanji?**  
A: Right-click PotPlayer → Subtitles → uncheck **"Ignore ASS/SSA subtitle styles"**.

**Q: I have an NVIDIA GPU, why does "Environment & API" warn that it will fall back to CPU?**  
A: When only the GPU driver is installed without CUDA Toolkit, `ctranslate2` may be missing `cublas64_12.dll` / `cublasLt64_12.dll`. Run `pip install nvidia-cublas-cu12` inside `.venv`, or place those two DLLs into the `ctranslate2` directory shown in the UI and restart.

**Q: Why did the final step fail with Access Denied (`WinError 5`) when replacing the `.mkv`?**  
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
│   ├── subtitle/             # SRT I/O, font metrics, SudachiPy tokenizer, dictionary, ASS builder
│   ├── app/                  # CLI entry, batch runner, doctor check, zero-dependency Web UI backend
│   └── assets/
│       ├── fonts/            # Bundled fallback font
│       └── web/              # Single-page Web UI frontend
├── docs/images/              # README preview & UI screenshots
├── config.example.ini        # Manual configuration template
└── requirements.txt          # Python dependencies
```
