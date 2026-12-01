# anime-jp-sub

**简体中文** | [English](README.en.md)

番剧自动生成一条**带平假名注音（汉字 + 片假名）的日语字幕**，单次无损内封进 `.mkv` 里。

支持 `.mkv`、`.mp4`、`.mov`、`.ts` 等常见视频格式；已经自带日语轨的集数会自动跳过，非 MKV 会在确认后无损转封装为 `.mkv`。

![带平假名注音的日语字幕效果](docs/images/subtitle-preview.jpg)

---

## 核心特性

- **SudachiPy 日语词法断句**：结合 Whisper 词级时间戳与日语形态断句。
- **汉字 + 片假名双注音 ASS**：汉字标读音、片假名标平假名；基于真实字体度量排版，在 PotPlayer / MPV / libass 下注音精准居中在对应文字上方。
- **支持接 LLM 校对**：若片源专有名词较多，可接入 DeepSeek、OpenAI、通义千问 等**任意 OpenAI 兼容接口**。

---

## 快速开始

### 1. 准备 Python
安装 **Python 3.10+**（Windows 安装时勾选 `Add Python to PATH`）。

### 2. 一键启动
双击项目根目录的 **`start.bat`**：
- 首次运行会自动安装 Python 依赖，随后自动打开 `http://127.0.0.1:8765`。

### 3. 在「环境与接口」补齐外部工具与模型
- **ffmpeg / MKVToolNix**：缺少的话请点击 **「自动下载缺失工具」**，自动从官方源下到项目 `tools/` 目录。

- **Whisper 模型（`large-v3`，约 3GB）**：卡片里可点 **「更改目录」** 自定义存放位置，选择下载源（国内镜像或 HuggingFace）后点击 **「一键下载缺失模型」** 即可通过 `huggingface_hub` 自动下载缺失文件。
  
  > 也可以点击 **「打开目录」** 手动放入 5 个必需文件：
  >
  > - 国内镜像：https://hf-mirror.com/Systran/faster-whisper-large-v3/tree/main
  > - HuggingFace：https://huggingface.co/Systran/faster-whisper-large-v3/tree/main
  > - 必需 5 个文件：`model.bin`、`config.json`、`tokenizer.json`、`preprocessor_config.json`、`vocabulary.json`（或 `vocabulary.txt`）

---

## 功能一览

### 字幕处理
支持选整个番剧/季度文件夹，也支持在弹窗内多选指定视频文件；包含非 MKV 视频时，开始前会询问是否可以无损转封装为 `.mkv`（原文件移入回收站）。

![字幕处理工作台](docs/images/webui-work.png)

### 环境与接口
实时检测 GPU / CUDA 与 cuBLAS 运行库状态、逐项核对 5 个 Whisper 模型文件（支持更改模型目录与一键下载缺失文件）；内置 10+ 常见 OpenAI 兼容供应商预设与自定义入口，各供应商 API Key 独立保存不串号，支持一键「测试连接」。

![环境检测与 LLM 接口配置](docs/images/webui-env.png)

---

## 番剧人名词典（`furigana_dict.txt`）

- **首次自动预填**：新番目录首次处理且尚未建立词典时，程序会自动结合视频文件名与文件夹名静默查询 Bangumi，提取主要角色的姓名与平假名读音写入词典（不会覆盖已有词典）。
- **候选词校对**：每处理完一部番，程序自动收集高频出现的含汉字专有名词候选。在 Web UI 中点日志栏右上角 **「去校对人名词典 →」**（或切到「人名词典」页）会自动定位到刚刚处理的番剧，点击右侧候选词的 **「加入」** 即可移到左侧键值表单校对读音。

---

## Q&A

**Q：必须接 LLM API 才能用吗？消耗高不高？**  
A：非必须，默认本地即可完整运行。开启 LLM 后仅对本地 Whisper 听写出的文本做同音错字与人名微调（只改少数错字），Token 消耗低，以 DeepSeek 为例一集约 ¥0.01～0.03（空闲时段）。

**Q：PotPlayer 打开后注音全堆在屏幕底边，没有压在汉字上面？**  
A：右键 PotPlayer → 字幕 → 取消勾选「屏蔽 ASS/SSA 字幕样式」。

**Q：明明有 N 卡，为什么「环境与接口」提示回退成 CPU？**  
A：只装了显卡驱动没装 CUDA Toolkit 时，`ctranslate2` 会缺少 `cublas64_12.dll` / `cublasLt64_12.dll`。在 `.venv` 中运行 `pip install nvidia-cublas-cu12`，或将这两个 DLL 放到页面提示的 `ctranslate2` 目录后重启即可启用 GPU 加速。

**Q：最后一步替换原视频提示拒绝访问（WinError 5）？**  
A：通常是 qBittorrent 等下载器正在做种占用了文件句柄，暂停对应任务后再处理即可。

---

## 目录结构

```text
anime-jp-sub/
├── start.bat                 # Windows 一键启动入口（自动建环境并打开 Web UI）
├── scripts/                  # 免安装脚本入口（run_jp_sub.py / furigana.py）
├── src/anime_jp_sub/
│   ├── core/                 # 数据模型、分层与多供应商配置、日志
│   ├── tools/                # 外部工具探测与官方源自动下载
│   ├── media/                # ffprobe 探测、抽音频、单次无损内封与复核
│   ├── asr/                  # Whisper 听写、GPU/模型检查、SudachiPy 断句、可选 LLM 校对
│   ├── subtitle/             # SRT 读写、字体度量、SudachiPy 分词、Bangumi 词典预填、ASS 排版
│   ├── app/                  # CLI 入口、批处理编排、doctor 自检、零依赖 Web UI 后端
│   └── assets/
│       ├── fonts/            # 兜底分发字体
│       └── web/              # Web UI 单页前端
├── docs/images/              # README 效果与界面截图
├── config.example.ini        # 手工配置模板
└── requirements.txt          # Python 依赖清单
```
