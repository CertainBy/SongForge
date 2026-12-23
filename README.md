# SongForge

SongForge 是为 [声屿 Shengyu](https://github.com/qingchencloud/shengyu-ktv) 设计的第三方 Windows 工具。把原唱拖进来，它会分离伴奏、匹配同步歌词、提取主唱旋律，再按声屿 0.6.1 的导入规则给文件命名、配对和分批。处理完，在声屿里选中整个批次文件夹就能导入。

我用 Codex 和 Antigravity 这两个 AI 编程工具开发了 SongForge。项目把现成的音频工具和模型整合到一个桌面程序里，方便你在同一个窗口试听、校对和整理歌曲。只想提取伴奏或纯人声，也可以单独使用 SongForge。

## 怎么用

本仓库提供源码，运行方法见[开发与构建](#开发与构建)。如果已经有 Windows 便携版，双击 `SongForge.exe` 即可。自行构建的便携版位于 `dist/SongForge/`。

1. 首次启动时，点击「下载所需模型」。也可以在「设置」的「下载与网络」里配置代理或镜像，在「模型管理」里导入离线文件。程序会用 SHA-256 校验模型。
2. 把歌拖进主窗口，或放进 `Input/`，点击「开始处理」。如果已有同步歌词，把同名的 `.lrc` 放在原唱旁边，程序会优先使用它。
3. 点「待校对」查看需要确认的歌曲。可以在同一进度切换原唱、伴奏和纯人声，修改歌名和歌手后重新查词，也可以直接编辑或导入 LRC。
4. 点击「确认发布」。如果旋律参考不准，点「去掉旋律参考并发布」就能只保留原唱、伴奏和歌词。
5. 在声屿中逐批选择 `Output/B0001/`、`Output/B0002/` 等目录。每批最多 100 首，合计不超过 1 GiB。纯人声单独存放在 `Vocals/`，不用导入声屿。

点「保存草稿」后，即使开启全部直出，这首歌也要单独确认才能发布。「强制发布」会保留待校对标记，缺少有效歌词、音轨超限等硬错误仍会阻止发布。已发布的歌曲可以在「历史记录」里按批次查看或单独重新处理。

## 用到的工具和模型

- FFmpeg 和 ffprobe 负责音频转换和检查。符合声屿要求的原唱会直接复制，否则转成 320 kbps MP3。伴奏默认也用 320 kbps MP3，可选无损 FLAC，超过 80 MiB 时自动转为 MP3。
- 人声分离默认使用 Mel-Band RoFormer FP16，通过 ONNX Runtime DirectML 在本机运行。快速模式使用 MDX-Net。程序优先选择独立显卡，支持 NVIDIA、AMD 和 Intel，也可以手动选卡或使用 CPU。
- 找不到同名歌词时，程序会向 LRCLIB 查询同步歌词。仍然缺词时会尝试本地 Whisper 识别。当前使用的 `small.en` 是英文模型，中文歌曲建议准备同名 LRC。程序会将自动转写的歌词和可能不匹配的歌词标为「待校对」。
- SwiftF0 从纯人声中提取音高，生成声屿练习音准用的 `reference.json`。说唱、和声或伴奏残留都可能影响结果，建议试听后再决定是否保留。

## 隐私和本地文件

程序只读取原始音频和本地歌词。音频处理在本机完成，原唱、纯人声和录音都不会上传。联网只用于下载模型及识别运行库，以及向 LRCLIB 发送歌名、歌手、专辑和时长来查询歌词。

启动、刷新扫描和发布前，程序都会核对磁盘上的批次和数据库记录。遇到不一致的批次，程序会提示并跳过，保留原文件和历史记录。恢复目录内容后，点「刷新扫描」即可重新核验。

试听临时文件保存在 `Work/`，关闭校对窗口后自动清理。需要排查问题时，可在「设置」的「诊断与关于」里将脱敏报告导出到本地 `Logs/`。

迁移时请先关闭程序，再复制整个便携目录，包括 `Config/`。升级时请同步更换 GUI 和 Worker，两者使用同一版 JSONL 1.1 协议。

## 开发与构建

源码版需要 Windows x64、Python 3.12 和 [uv](https://docs.astral.sh/uv/)。请将配套的 `ffmpeg.exe` 和 `ffprobe.exe` 放进 `Runtime/ffmpeg/bin/`，或将它们所在的目录加入 `PATH`。在仓库根目录运行下面的命令。只想启动桌面端时，执行前两条即可。

```powershell
# 同步开发环境
uv sync

# 启动源码版桌面端
uv run songforge

# 运行自动化测试
uv run pytest

# 代码检查
uv run ruff check src tests probes packaging

# 构建 Windows x64 绿色单目录（内置官方 BtbN LGPL 静态 FFmpeg）
uv sync --group build
uv run python packaging/build_portable.py
```

第三方组件与模型许可清单见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)。
