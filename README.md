# anime-jp-sub

给下回来的日语动画 `.mkv` 自动配一条**带平假名注音的日语字幕**，直接无损封回原视频里。

已经带日语轨的集数会自动跳过。

---

## 用之前要准备什么

1. **Python 3.10+**。
2. **Whisper 模型（需手动下载，约 3GB）**：
   下载 `Systran/faster-whisper-large-v3`（CTranslate2 格式）里的 5 个文件，放到项目 `models/large-v3/` 下：
   - HuggingFace：https://huggingface.co/Systran/faster-whisper-large-v3/tree/main
   - 国内镜像：https://hf-mirror.com/Systran/faster-whisper-large-v3/tree/main
   - 5 个必需文件：`model.bin`、`config.json`、`tokenizer.json`、`preprocessor_config.json`、`vocabulary.json`
3. **ffmpeg 和 MKVToolNix**：
   系统 `PATH` 里本来就有的话会自动用；没有的话跑 `setup.bat` ，脚本会直接从官方源下到项目自己的 `tools/` 文件夹里。

---

## 怎么用

1. 项目根目录跑一次`setup.bat`

2. 把 `run_jp_sub.bat` 复制到番剧文件夹里，双击。

3. 也可以命令行跑：

```powershell
# 跑整个文件夹或单集
.\.venv\Scripts\python.exe scripts\run_jp_sub.py "D:\Anime\2026.10"
.\.venv\Scripts\python.exe scripts\run_jp_sub.py "D:\Anime\2026.10\某番\01.mkv"

# 只扫描看看哪些集还没日语轨
.\.venv\Scripts\python.exe scripts\run_jp_sub.py scan "D:\Anime\2026.10"

# 检查环境（外部工具、模型、Python 包）
.\.venv\Scripts\python.exe scripts\run_jp_sub.py doctor
```

常用参数：
- `--no-llm`：强制走纯本地，不联网、不询问 API Key
- `--keep-srt`：把生成的 `.jp.ass`（或 `.jp.srt`）顺手留在旁边方便检查
- `--no-furigana`：不要平假名注音，只封普通纯文本 SRT

如果手里已经有现成的日语 `.srt`，只想单独加注音转成 `.ass`：

```powershell
.\.venv\Scripts\python.exe scripts\furigana.py input.srt -o output.ass --video episode.mkv
```

---

## 纯本地模式 vs 接 LLM 校对

不配API Key 就能直接跑。第一次交互式运行如果没检测到 Key：
- 选 `1`：走纯本地模式继续；
- 选 `2`：现场填一个 API Key（可选存进本地 `config.ini`）；
- 选 `3`：写进配置记住偏好，以后默认纯本地不再问。

若出现专有名词多的番，可以接一个 DeepSeek（或任意 OpenAI 兼容接口）做一遍后处理校对：
- 只修听错的字和人名；
- 如果片源本身带了中文字幕软轨，会把对应时间段的中文台词一起给模型做语义参考，人名准确率会高很多；

复制 `config.example.ini` 为项目根目录的 `config.ini`，填上 `[llm]` 段即可，或者直接配环境变量 `DEEPSEEK_API_KEY`：

```ini
[llm]
enabled          = true
base_url         = https://api.deepseek.com
api_key          = sk-你的Key
model            = deepseek-flash
batch_size       = 100
disable_thinking = true
```

---

## 人名词典（furigana_dict.txt）

每跑完一部番，番剧文件夹下会自动生成一个 `furigana_dict.txt`，末尾列出本番高频出现的含汉字专有名词候选。如果发现某个角色名读音标错了，在「我的词典」下面按 `原文<Tab>平假名` 写：

```text
小玉	たま
尾城	おしろ
```

写进去的词会同时生效在两处：听写时自动塞进 Whisper 的 `hotwords`，注音时优先覆盖读音。

---

## Q&A

**Q：PotPlayer 打开后注音全堆在屏幕底边，没有压在汉字上面？**  
A：右键 PotPlayer → 字幕 → 取消勾选「屏蔽 ASS/SSA 字幕样式」。

**Q：明明有 N 卡，为什么跑成了 CPU？**  
A：只装了显卡驱动没装 CUDA Toolkit 时，`ctranslate2` 会找不到运行库。把 `cublas64_12.dll` 和 `cublasLt64_12.dll` 放到 `.venv\Lib\site-packages\ctranslate2\` 里就能切回 GPU。

---

## 目录结构

```text
anime-jp-sub/
├── scripts/                  # 免安装启动脚本（run_jp_sub.py / furigana.py）
├── src/anime_jp_sub/
│   ├── core/                 # 数据模型、分层配置、日志
│   ├── tools/                # 外部工具探测与官方源自动下载
│   ├── media/                # ffprobe 探测、抽音频、单次无损内封与复核
│   ├── asr/                  # Whisper 听写、SudachiPy 断句、可选 LLM 校对
│   ├── subtitle/             # SRT 读写、字体度量、SudachiPy 分词、词典、ASS 排版
│   ├── app/                  # 命令行入口、批处理编排、doctor 自检
│   └── assets/fonts/         # 兜底分发字体
├── run_jp_sub.bat            # Windows 双击启动器
├── setup.bat                 # 首次一键建环境
└── config.example.ini        # 配置模板
```
