# SongForge 第三方组件与模型许可说明

本文档如实列出 SongForge 运行时依赖、内置工具与受管 AI 模型权重的上游来源及许可证状态。

## 1. Python 运行时与核心库

| 组件 | 锁定版本 | 许可证 | 说明 |
|---|---|---|---|
| Python | 3.12.12 | PSF License | 运行时解释器 |
| PySide6 (Qt for Python) | 6.12.1 | LGPL-3.0-only | 桌面图形界面（打包时剔除未使用的 QtWebEngine 等模块） |
| onnxruntime-directml | 1.24.4 | MIT | Windows DirectML / CPU ONNX 推理引擎 |
| numpy | 2.5.5 | BSD-3-Clause | 数值计算 |
| scipy | 1.18.1 | BSD-3-Clause | 信号处理与重采样 |
| soundfile (libsndfile) | 0.14.0 | BSD-3-Clause / LGPL-2.1+ | 无损音频读写 |
| httpx | 0.29.0 | BSD-3-Clause | 仅用于 LRCLIB 元数据查询与模型下载 |
| mutagen | 1.48.1 | GPL-2.0-or-later | 本地音频标签读取（注：若对外公开发布含 mutagen 的整体二进制分发包，须遵循 GPL-2.0+ 条款或替换为纯 ffprobe 标签读取） |

## 2. 内置媒体与语音推理原生组件

| 组件 | 版本 | 许可证 | 来源 |
|---|---|---|---|
| FFmpeg / ffprobe (BtbN `win64-lgpl`) | 8.1 static LGPL | LGPL-2.1+ | https://github.com/BtbN/FFmpeg-Builds （无 `--enable-gpl`，随 `Runtime/ffmpeg/bin/LICENSE.txt` 附带完整许可文本） |
| Whisper.net.Runtime.Vulkan (`win-x64`) | 1.9.6 | MIT | https://www.nuget.org/packages/Whisper.net.Runtime.Vulkan/1.9.6 （按需获取并校验 SHA-256） |

## 3. 受管 AI 模型权重（按需获取或离线导入，不强制预置进基础安装包）

| 模型 ID | 用途 | 许可证 | 上游来源 |
|---|---|---|---|
| `mel-kim-fp16` (Mel-Band RoFormer FP16 ONNX) | 默认摇滚高质量人声分离 | MIT | https://huggingface.co/phuongnse/mel-roformer-kim-onnx 及 https://huggingface.co/KimberleyJSN/melbandroformer |
| `swift-f0-0.3.0` | 主唱旋律音高提取 | MIT | https://github.com/lars76/swift-f0/tree/v0.3.0 |
| `small-en-q5_1` (`whisper.cpp` GGML) | 缺词时本地纯人声转写兜底 | MIT | https://huggingface.co/ggerganov/whisper.cpp |
| `uvr-voc-ft` (`UVR-MDX-NET-Voc_FT.onnx`) | **可选**极速 GPU 档 | 独立权重再分发授权未确认 | 由用户按需下载或离线导入。开发者为 UVR 团队（Anjok07、aufr33），网络架构来自 KUIELab。便携包排除该权重。 |

### Voc FT 权重核查记录（2026-12-23）

[UVR 上游许可说明](https://github.com/Anjok07/ultimatevocalremovergui#license)明确区分程序代码和模型权重的许可。[官方模型目录](https://github.com/Anjok07/ultimatevocalremovergui/blob/master/uvr6/data/model_catalog.json)的 `mdx.uvr-mdx-net-voc-ft` 条目没有列出独立的权重再分发许可。[相关上游讨论](https://github.com/Anjok07/ultimatevocalremovergui/issues/2341)也未提供可核实的授权。SongForge 因此保留按需获取，构建检查会拒绝包含模型缓存或该权重文件的便携包。
