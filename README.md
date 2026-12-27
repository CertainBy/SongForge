# SongForge

SongForge 是为 [声屿 Shengyu](https://github.com/qingchencloud/shengyu-ktv) 设计的第三方 Windows 工具。把原唱拖进来，它会分离伴奏、匹配同步歌词、提取主唱旋律，再按声屿 0.6.1 的导入规则给文件命名、配对和分批。处理完，在声屿里选中整个批次文件夹就能导入。

我用 Codex 和 Antigravity 这两个 AI 编程工具开发了 SongForge。它把几个现成的音频工具和模型整合到同一个桌面窗口里，方便一起试听、校对和整理歌曲。只想提取伴奏或纯人声，也可以单独使用。

## 下载和开始使用

普通用户直接下 Windows x64 便携版就行，里面已经带了运行环境和 FFmpeg，不用装 Python。

- 直接下载：[SongForge-v0.1.1-win64-portable.zip](https://github.com/CertainBy/SongForge/releases/download/v0.1.1/SongForge-v0.1.1-win64-portable.zip)
- 全部版本和校验值：[GitHub Releases](https://github.com/CertainBy/SongForge/releases)

解压后，一首歌从头到尾大概是这样走完的：

1. 把 ZIP 完整解压到有读写权限的本地文件夹，例如 `D:\Tools\SongForge`。不要直接在压缩包里双击，也不要放进 `C:\Program Files`。
2. 双击 `SongForge.exe`。第一次打开如果顶部提示缺少模型，点「下载所需模型」；也可以直接开始处理，由程序按需获取。下载慢的话，可以在「设置」的「下载与网络」里填代理或换镜像源，也可以在「模型管理」里导入离线文件。程序会用 SHA-256 校验每个模型，模型准备进度和歌曲处理进度分开显示。
3. 把原唱拖进主窗口，或者放进程序目录下的 `Input/`，再点「开始处理」。如果你手头已经有同步歌词，把同名的 `.lrc` 放在原唱旁边，程序会优先采用。
4. 需要人工确认的歌曲会进「待校对」。点开以后，可以在同一进度下切换试听原唱、伴奏和纯人声，改完歌名和歌手重查 LRCLIB，也可以直接编辑或导入 `.lrc`。
5. 确认没问题，点「确认发布」。如果觉得旋律参考不准，点「去掉旋律参考并发布」，就会只保留原唱、伴奏和歌词。
6. 打开声屿，逐批选择程序目录下的 `Output/B0001/`、`Output/B0002/` 导入。每批最多 100 首、总计不超过 1 GiB。纯人声单独存在 `Vocals/`，不用导入声屿。

如果先点了「保存草稿」，就算歌词还没打轴，或者设置里开了全部直出，这首歌都会留在待校对区，等你单独确认后再发布。「强制发布」会保留待校对标记，方便以后在「待校对」和「历史记录」里复查；缺有效歌词、音轨超限这类硬错误仍会被拦下。没发布过的失败记录可以直接从队列里删掉，不会动原始音频。已经发布的歌可以在「历史记录」里按批次查看或单独重新处理；就算之后另存草稿或重跑失败，上次发布好的版本仍会留在历史记录里。

## 用到的工具和模型

- FFmpeg 和 ffprobe 负责读取音频标签、检查编码和转码。符合声屿要求的原唱直接复制，否则转成 320 kbps MP3。伴奏默认用 320 kbps MP3，也可以在设置里改选无损 FLAC，超过 80 MiB 时自动降为 MP3。
- 人声分离默认用 Mel-Band RoFormer FP16，通过 ONNX Runtime DirectML 在本机跑。快速模式用 MDX-Net。程序优先选独立显卡，支持 NVIDIA、AMD 和 Intel，也能在设置里按显卡名称手动选卡或切到 CPU。
- 找不到同名歌词时，程序会向 LRCLIB 查同步歌词；还是缺词就调用本地 Whisper 识别。内置的 `small.en` 是英文模型，中文歌建议提前放好同名 `.lrc`。自动转写的歌词和可能对不上的歌词都会进「待校对」。
- SwiftF0 从纯人声里提取音高，生成声屿练音准用的 `reference.json`。说唱、和声或伴奏残留会影响准确度，建议试听后再决定留不留。

## 隐私和本地文件

原始音频和本地歌词只读不改，暂存与导出也不会跟随符号链接或目录联接。音频分离、转码和识别全在本机完成，原唱、纯人声和录音都不会上传。联网只做两件事：下载模型和识别运行库，以及把歌名、歌手、专辑和时长发给 LRCLIB 查歌词。

每次启动、点「刷新扫描」和发布前，程序都会核对磁盘上的批次目录和数据库记录。遇到不一致的批次，会给出提示并跳过，保留原文件和历史记录。把目录内容恢复一致后，点「刷新扫描」就能重新纳入就绪批次。

试听临时文件放在 `Work/`，关闭校对窗口后自动清理。需要排查问题时，可以在「设置」的「诊断与关于」里导出脱敏报告到本地 `Logs/`，报告里不含歌名、路径、音频和歌词。

迁移到别的电脑前先关闭程序，再把整个便携目录连同 `Config/` 一起拷走。升级版本时同步替换 GUI 和 Worker，两者共用 JSONL 1.1 协议。

## 从源码运行与构建

想自己跑源码或打包便携版，需要 Windows x64、Python 3.12 和 [uv](https://docs.astral.sh/uv/)，并把配套的 `ffmpeg.exe` 和 `ffprobe.exe` 放进 `Runtime/ffmpeg/bin/`（或加入 `PATH`）。在仓库根目录执行下面的命令，只启动桌面端跑前两条即可。

```powershell
# 同步开发环境
uv sync

# 启动源码版桌面端
uv run songforge

# 运行自动化测试
uv run pytest

# 代码检查
uv run ruff check src tests probes packaging

# 构建 Windows x64 便携目录（校验并内置固定版 BtbN LGPL 静态 FFmpeg）
uv sync --group build
uv run python packaging/build_portable.py
```

第三方组件与模型许可清单见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)。
