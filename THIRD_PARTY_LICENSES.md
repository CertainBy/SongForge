# SongForge 第三方组件与模型许可说明

本文档列出 SongForge 运行时依赖、便携包内置工具与受管 AI 模型权重的上游来源及许可证状态。Windows 便携包内同时在 `LICENSES/` 和 `Runtime/ffmpeg/bin/LICENSE.txt` 附带完整许可文本。

## 1. Python 运行时与核心库

| 组件 | 锁定版本 | 许可证 | 说明与上游源码 |
|---|---|---|---|
| Python | 3.12.12 | PSF License | 运行时解释器（https://www.python.org/） |
| PySide6 / Qt / shiboken6 | 6.12.1 | LGPL-3.0-only | 桌面图形界面与音频试听，以动态库形式存放于 `_internal/PySide6/` 与 `_internal/shiboken6/`，可由用户替换。构建时排除 `QtVirtualKeyboard`、`QtWebEngine`、`QtPdf`、`QtQml`、`QtQuick` 等未使用或仅 GPL 模块；Qt Multimedia 附带 LGPL FFmpeg 动态库。源码：https://github.com/qt/qtbase/tree/v6.12.1 、https://github.com/pyside/pyside-setup/tree/v6.12.1 、https://download.qt.io/official_releases/qt/6.12/6.12.1/ |
| onnxruntime-directml | 1.24.4 | MIT | Windows DirectML / CPU ONNX 推理引擎（https://github.com/microsoft/onnxruntime） |
| numpy | 2.5.5 | BSD-3-Clause | 数值计算（https://github.com/numpy/numpy） |
| scipy | 1.18.1 | BSD-3-Clause | 信号处理与重采样（https://github.com/scipy/scipy） |
| soundfile (libsndfile 1.2.2) | 0.14.0 | BSD-3-Clause / LGPL-2.1+ | 无损音频读写；`libsndfile_x64.dll` 以动态库形式存放于 `_internal/_soundfile_data/`。源码：https://github.com/libsndfile/libsndfile/tree/1.2.2 |
| httpx | 0.29.0 | BSD-3-Clause | 仅用于 LRCLIB 元数据查询与模型下载（https://github.com/encode/httpx） |

本地音频标签已改用内置 `ffprobe` 读取，便携包不包含 `mutagen` 等 GPL Python 依赖。

## 2. 内置媒体与语音推理原生组件

| 组件 | 版本 | 许可证 | 来源与对应源码 |
|---|---|---|---|
| FFmpeg / ffprobe (BtbN `win64-lgpl`) | `n8.1.4-43-gfc652537fd` (`autobuild-2026-12-22-12-44`) | LGPL-3.0 | 构建包 `ffmpeg-n8.1-latest-win64-lgpl-8.1.zip`（SHA-256：`9be27c74d6418de09cd89cd728aabe0232867310d30d6211897a5ce5d48e889e`，启用 `--enable-version3`，无 `--enable-gpl`）。FFmpeg 源码提交：https://github.com/FFmpeg/FFmpeg/commit/fc652537fd46691a7f29c9dcd2de4aaca45cec6f ；构建脚本提交：https://github.com/BtbN/FFmpeg-Builds/commit/ffcad35d070bd4931eca7d11357d5bf17a106f5a 。完整 LGPL-3.0 与 GPL-3.0 文本见 `Runtime/ffmpeg/bin/LICENSE.txt` 及 `LICENSES/`。 |
| Whisper.net.Runtime.Vulkan (`win-x64`) | 1.9.6 | MIT | https://www.nuget.org/packages/Whisper.net.Runtime.Vulkan/1.9.6 （按需获取并校验 SHA-256） |

## 3. 受管 AI 模型权重（按需获取或离线导入，不预置进基础安装包）

| 模型 ID | 用途 | 许可证 | 上游来源 |
|---|---|---|---|
| `mel-kim-fp16` (Mel-Band RoFormer FP16 ONNX) | 默认摇滚高质量人声分离 | MIT | https://huggingface.co/phuongnse/mel-roformer-kim-onnx 及 https://huggingface.co/KimberleyJSN/melbandroformer |
| `swift-f0-0.3.0` | 主唱旋律音高提取 | MIT | https://github.com/lars76/swift-f0/tree/v0.3.0 |
| `small-en-q5_1` (`whisper.cpp` GGML) | 缺词时本地纯人声转写兜底 | MIT | https://huggingface.co/ggerganov/whisper.cpp |
| `uvr-voc-ft` (`UVR-MDX-NET-Voc_FT.onnx`) | **可选**极速 GPU 档 | 独立权重再分发授权未确认 | 由用户按需下载或离线导入。开发者为 UVR 团队（Anjok07、aufr33），网络架构来自 KUIELab。便携包排除该权重。 |

### Voc FT 权重核查记录（2026-12-23）

[UVR 上游许可说明](https://github.com/Anjok07/ultimatevocalremovergui#license)明确区分程序代码和模型权重的许可。[官方模型目录](https://github.com/Anjok07/ultimatevocalremovergui/blob/master/uvr6/data/model_catalog.json)的 `mdx.uvr-mdx-net-voc-ft` 条目没有列出独立的权重再分发许可。[相关上游讨论](https://github.com/Anjok07/ultimatevocalremovergui/issues/2341)也未提供可核实的授权。SongForge 因此保留按需获取，构建检查会拒绝包含模型缓存或该权重文件的便携包。
