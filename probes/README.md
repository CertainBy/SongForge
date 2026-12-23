# SongForge Phase 1 本机基准与复现

2026-12-22 在 Windows 11 x64、Ryzen 9 9950X、RX 9070 XT（Adrenalin 26.8.1）完成。A 代表 Bon Jovi 的 It's My Life，B 代表 Linkin Park 的 In the End。两首音频均由用户提供，输入只读。LRCLIB 只收到歌名、歌手和四舍五入到秒的时长。没有将音轨、歌词文件或转写上传到任何服务。

**建议默认用 Mel-Band RoFormer FP16 + DirectML，保留 MDX-Net 快速档，音高首选 SwiftF0。** 两首曲子都能用独显跑完整分离，CPU 也能完成。Whisper 默认 Vulkan 在本机给出错误文本，必须显式验证识别质量。所有转写都应在人工校对后使用。没有人工听评、标注分轨、逐音符真值或人工核准歌词，本轮只能提供信号诊断和相对比较。

完整测量见本机 `probes/_out/phase1.json`。它汇总每曲资源、速度、时间轴、候选阈值扫描、WER、锚点和设备枚举，不含歌词及本机媒体路径。`_out/` 中另有音频、原始转写和 LRC，`_models/` 中有权重。两者均须保持不入库。

## 输入与时间轴

| 曲目 | 音频流和封面 | 原文件 B | 解码时长 s | LRCLIB /get 记录 | 差值 s | 匹配分 | 行数 |
|---|---|---:|---:|---:|---:|---:|---:|
| A | MP3 / PNG | 9,649,307 | 224.653061 | 374800 | 0.65 | 0.9675 | 52 |
| B | MP3 / MJPEG | 8,816,825 | 216.880000 | 1875998 | 0.88 | 0.9560 | 56 |

两首均 44.1 kHz 双声道，`ffprobe -select_streams a:0` 探测，FFmpeg 实际解码计样本。两次 /get 均为 200，匹配分只用于排序，版本冲突拒绝，低分、无同步歌词或 404 会尝试 /search。原文件 MP3 的 0.025057 s 起始元数据未当成有效静音。合成测试把冲激放在第 17,533 个零基采样点，MP3 与 FLAC 回读峰值索引均未改变。

## 分离

每曲一个新进程，壁钟含 ORT 建会话、读入、分窗、推理、拼接与两份 PCM24 FLAC 写出，单独的 MP3 复核不计入。倍速为曲长除以壁钟。内存取进程峰值工作集，显存用 Windows PDH 每约 100 ms 采样此 PID 的专用显存，表中为各适配器采样峰值之和，瞬时峰值可能漏采。CPU 对照在部分时段有其他短任务并行。没有把首窗编译成本外推，也没有做多次取均值。

| 模型与设备 | 曲 | 秒 | 倍速 | RSS / 显存 MiB | 人声 / 伴奏 FLAC B |
|---|---|---:|---:|---:|---:|
| Mel DirectML | A | 56.34 | 3.99 | 5703 / 4194 | 39506437 / 45582725 |
| Mel DirectML | B | 40.29 | 5.38 | 5623 / 4193 | 31749475 / 43183115 |
| Mel CPU 12 线程 | A | 260.49 | 0.86 | 3620 / 0 | 39507090 / 45582515 |
| Mel CPU 12 线程 | B | 249.88 | 0.87 | 3610 / 0 | 31749460 / 43183118 |
| MDX DirectML | A | 12.69 | 17.71 | 668 / 1845 | 42346056 / 46807170 |
| MDX DirectML | B | 11.09 | 19.55 | 592 / 1845 | 38721134 / 43391337 |

- DirectML 按名称选 DXGI 0，显存读数也来自该适配器。两曲首窗 ORT 事件中 Mel 为 1 个融合 DML 节点，MDX 为 112 个 DML 节点，均未见 CPU 推理节点。STFT、重叠相加与编解码在 CPU。CPU 对照为显式选用，首窗 5419 个 CPU 节点。
- 六次分离输出的双轨帧数均与输入一致。独显两档伴奏再转 320 kbps MP3，A 为 8,988,256 B，B 为 8,677,921 B，解码时长差均为 0 s。时长一致不能单独证明每处相位对齐。
- A、B 的人声与伴奏波形余弦相似度为 Mel 0.099、0.061，MDX 0.131、0.071。以同一批 SwiftF0 音符中点的前五个谐波频带测人声与伴奏能量比中位数，Mel 为 11.82、12.96 dB，MDX 为 11.45、12.91 dB。指标略偏向 Mel，B 的差距很小。谐波锚点来自 Mel 人声，本身有选择偏差，不能将这些量解释成 SDR 或客观分离排名。
- A 的 Mel 人声、伴奏原始峰值 1.151、1.341，超满幅样本分别约 0.00067%、0.01590%，MDX 分别约 0.00026%、0.01124%。B 两档人声均未超满幅。脚本按轨施加单一防削波增益再落盘，测相似度时先反向补偿。完整峰值、RMS、增益见汇总 JSON。

## 本地 ASR

使用 Mel 纯人声，平均双声道后重采样至 16 kHz，A、B 的长度偏差分别约 1.28 微秒和 0。使用 `ggml-small.en-q5_1.bin`、8 线程、greedy。仅为验证兜底而主动运行，产品正常命中歌词应跳过。Vulkan 日志确认设备 0 为 RX 9070 XT，出现 `using Vulkan0 backend`。CPU 对照显式禁用推理 GPU，运行库枚举仍分配少量显存。统计从读入到输出 UTF-8 段 JSON，含模型初始化，排除安装包校验和运行库解压。

| 后端 | 曲 | 秒 / 倍速 | RSS / 显存 MiB | JSON B | 相对 WER | 对齐行首绝对偏差中位数 |
|---|---|---:|---:|---:|---:|---:|
| Vulkan 默认 | A | 6.44 / 34.90 | 362 / 706 | 536 | 99.3% | 无锚点 |
| Vulkan 默认 | B | 3.81 / 56.85 | 367 / 742 | 505 | 100% | 无锚点 |
| Vulkan 关 Flash | A | 8.00 / 28.10 | 379 / 796 | 511 | 99.3% | 无锚点 |
| Vulkan 关 Flash | B | 3.88 / 55.84 | 357 / 807 | 541 | 99.5% | 无锚点 |
| Vulkan 关协作矩阵 | A | 3.45 / 65.15 | 386 / 554 | 3132 | 35.3% | 705 ms，26 处 |
| Vulkan 关协作矩阵 | B | 2.99 / 72.51 | 349 / 553 | 2929 | 19.9% | 125 ms，12 处 |
| Vulkan 兼容设置 | A | 2.63 / 85.28 | 351 / 652 | 3108 | 25.5% | 350 ms，31 处 |
| Vulkan 兼容设置 | B | 3.70 / 58.58 | 353 / 797 | 2761 | 2.9% | 120 ms，15 处 |
| CPU | A | 10.43 / 21.54 | 705 / 23 | 3108 | 25.5% | 350 ms，31 处 |
| CPU | B | 13.60 / 15.95 | 702 / 23 | 2929 | 19.9% | 125 ms，12 处 |

兼容设置仅在独立进程设置 `GGML_VK_DISABLE_COOPMAT=1`、`GGML_VK_DISABLE_F16=1`、`GGML_VK_DISABLE_FUSION=1`，并关闭 `flash_attn`。组合复跑两次 WER 一致。建议本机优先该设置，初始化异常、设备名不匹配或已知短句自检失败时回退 CPU。单独关协作矩阵已明显改善，未确定驱动或单个算子的根因。探针直接调用固定 NuGet 包中的原生 DLL，依赖 Windows x64 ABI，产品接入要锁版本并做回归。

WER 用 LRCLIB 英文行文本去标点、忽略大小写，按词全曲最小编辑距离计算。A 的兼容设置为 73/286，B 为 11/381。B 首段说唱以 LRC 17.43–52.88 s 为界，兼容设置与 CPU 均精确对齐 109/114 个参照词，默认 Vulkan 为 0/114。兼容设置 A/B 分段数 43/20，明显少于 LRC 的 52/56。行首对齐只计转写段首词与参考行首词都精确匹配的锚点，有符号中位偏差 −350/−50 ms，不能当作整曲固定补偿。

## 旋律参考

SwiftF0 和 CREPE Tiny 运行于 ORT CPU，YIN 使用同一份 16 kHz 单声道 PCM，在 Node 里执行固定哈希的声屿 0.6.1 原版 Worker。YIN 单独计 Worker 时间，另跑一次内存观察获取门限前分组数。神经模型计入读音频、重采样、初始化、后处理和保存 JSON。所有模型时间原点为 0，帧步分别 16/10/50 ms，统计长度差同 ASR。没有人工 F0 时间真值。所有 F0 均无 GPU 推理。

| 模型 | 曲 | 秒 / 倍速 | RSS MiB | 段数 | 有声 s | 全曲 / 活跃覆盖 | 稳定率 / 均置信 | 八度跳变 | JSON B |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| SwiftF0 | A | 1.16 / 192.93 | 994 | 331 | 75.264 | 33.50% / 39.68% | 64.82% / 0.869 | 6/158 | 14735 |
| SwiftF0 | B | 1.08 / 200.80 | 965 | 268 | 84.624 | 39.02% / 51.4% | 77.0% / 0.895 | 0/144 | 11937 |
| CREPE Tiny | A | 4.03 / 55.81 | 504 | 315 | 74.540 | 33.18% / 39.32% | 65.12% / 0.800 | 10/144 | 14188 |
| CREPE Tiny | B | 3.89 / 55.69 | 497 | 265 | 65.010 | 29.98% / 39.5% | 63.6% / 0.796 | 8/139 | 11974 |
| YIN | A | 3.25 / 69.13 | 115 | 10→0 | 1.950 | 0.87% / 1.03% | 24.84% / 0.979 | 0/2 | 未导出 |
| YIN | B | 2.80 / 77.43 | 114 | 13→0 | 4.150 | 1.91% / 2.52% | 61.94% / 0.979 | 无邻对 | 未导出 |

- 两个 YIN 样本均为 `LOW_CONFIDENCE`。四份神经参考都用实际压缩包中的 `ou`、`qm`、`Wr` 逐一通过校验。JSON 为无 BOM 的三字段紧凑数组，未把置信度写入。该结果验证输入格式，未操作声屿曲库。
- 两种神经模型都用 64 ms RMS ≥0.012、MIDI 36–84，连续段至少 100 ms，偏离最近帧中位数超过 0.85 半音切段，段内偏差第 90 分位 ≤0.85。活跃覆盖为保留段时长除以 RMS 达标时长，稳定率为最终保留帧占初选帧比例。八度跳变为间隔 ≤150 ms 的相邻段中相差 11–13 半音的对数，真实跳进也可能被计入。
- SwiftF0 以 0.50/0.65/0.80 扫帧置信，A 覆盖从 40.2% 降至 33.5%、24.0%，八度跳变 11→6→3，B 覆盖为 46.7%、39.0%、29.2%。推荐 0.65。CREPE 以 0.40/0.58/0.70 对照，表中使用 0.58。两模型共同有声区距差 ≤50 音分的比例为 A 85.9%、B 91.2%。B 的 SwiftF0 覆盖在说唱区 17.43–52.88 s 为 26.4%，在副歌区 54.25–73.61 s 为 63.0%，CREPE 分别为 14.7% 和 43.3%。说唱空白区不补造旋律。
- **建议试行的 SwiftF0 整曲门限**为有声 ≥min(8, max(2, 曲长×10%)) 秒、全曲覆盖 ≥25%、活跃覆盖 ≥35%、稳定率 ≥60%、均置信 ≥0.84，有至少 30 对邻接段时八度跳变占比 ≤3%。本轮 A 因 3.80% 跳变进入校对，B 通过整曲门限。检查结果写入 `quality*.json` 的 `swift_review`。这是基于两曲的保守初值，尚不能推断准确率或自动误放率。SwiftF0 整曲跑的内存高于 CREPE，长曲建议按官方窗口加上下文切块并验证接缝。

## 权重、运行时与版本

`weights.json` 固定五个 SHA-256 和精确字节数。五项离线导入校验均成功。用实际镜像从第 262,144 B 续传 CREPE 得到 HTTP 206 和匹配哈希，链路经过 huggingface.co 和 CDN，不能假定镜像可避开所有上游域名。代理配置用 mock 验证，未实测可工作的代理。下载菜单应提供离线来源。

| 资产 | 大小 B | 来源及许可核查 |
|---|---:|---|
| Mel-Band RoFormer FP16 | 464050097 | [ONNX 转换](https://huggingface.co/phuongnse/mel-roformer-kim-onnx) 和 [KimberleyJSN 权重](https://huggingface.co/KimberleyJSN/melbandroformer) 均标 MIT |
| UVR-MDX-NET-Voc_FT | 66762490 | [权重来源](https://huggingface.co/LeeAeron/uvr_mdx-net) 和 [参数及归属说明](https://huggingface.co/aaatmy/uvr-mdx-net-onnx) 标 MIT，但 [UVR 上游](https://github.com/Anjok07/ultimatevocalremovergui#license) 明确区分代码和各模型，本轮没有独立核准该权重再分发许可，建议分发前核实并保留作者署名 |
| Whisper small.en Q5_1 | 190098681 | [ggml 权重](https://huggingface.co/ggerganov/whisper.cpp) 标 MIT，只测试了英文 |
| SwiftF0 0.3.0 | 135090 | [PyPI](https://pypi.org/project/swift-f0/0.3.0/) 的 MIT wheel 内嵌 ONNX，与 [源码标签](https://github.com/lars76/swift-f0/tree/v0.3.0) 同哈希，未安装 Python 包 |
| CREPE Tiny | 1967100 | [Scicom-intl ONNX](https://huggingface.co/Scicom-intl/crepe-onnx) 标 MIT，保留 torchcrepe 许可 |

建议保持现有锁定结果，无新增 Python 依赖。Python 3.12.12，`onnxruntime-directml==1.24.4`、`numpy==2.5.5`、`scipy==1.18.1`、`soundfile==0.14.0`、`mutagen==1.48.1`、`httpx==0.29.0`、`PySide6==6.12.1`，开发组 `pytest==9.2.0`、`ruff==0.17.8`。直接调用 ONNX，避免并装另一份 onnxruntime。另锁原生 [Whisper.net.Runtime.Vulkan 1.9.6](https://www.nuget.org/packages/Whisper.net.Runtime.Vulkan/1.9.6) 的 win-x64 DLL，NuGet 元数据标 MIT，包 SHA-512 与 NuGet catalog 一致，探针另锁 SHA-256。FFmpeg/ffprobe 实测为 8.1.2，当前 Conda 构建含 `--enable-gpl --enable-version3 --enable-shared`，建议单独审核拟分发的构建和依赖，不能只拷两个 exe。

本机运行时盘点共 1,216,990,027 B（1160.61 MiB），含 CPython 53,965,388 B、现有 .venv 978,726,255 B（含开发工具，排除字节码缓存）、Whisper DLL 42,824,704 B、FFmpeg 两进程实际加载的同目录文件 141,473,680 B。五权重另计 723,013,458 B（689.52 MiB），只用 Mel、SwiftF0 和英文 ASR 为 623.97 MiB。此为文件清单估算，尚未生成可分发安装包。

## 复现

在仓库根目录使用已同步的环境、Node.js 24 与同哈希声屿 0.6.1 安装包。默认从仓库的 `Input/` 读取两首同名 MP3，也可用 `SONGFORGE_TEST_MEDIA` 指定音频目录。运行声屿校验前，请将 `SHENGYU_ASAR` 设为本机声屿 0.6.1 的 `resources/app.asar` 文件路径。`SONGFORGE_FFMPEG_DIR` 可指定工具，`SONGFORGE_PROXY` 仅用于下载。离线权重导入使用 `bootstrap.py --offline <目录>`，另准备校验过的 NuGet 包为 `probes/_out/vk.zip`。`lyrics.py` 会访问 LRCLIB，离线复测可复用本地缓存的两份 LRC 及查询摘要。

```powershell
$env:PYTHONPATH = "$PWD\src"
$env:PYTHONUTF8 = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_NO_SYNC = "1"
$env:TMP = "$PWD\probes\_out"
$env:TEMP = $env:TMP
New-Item -ItemType Directory -Force -Path probes/_out,probes/_models
uv run python probes/bootstrap.py
uv run python probes/lyrics.py
foreach ($i in 0,1) {
    uv run python probes/separate.py mdx $i directml
    uv run python probes/separate.py mel $i directml
    uv run python probes/separate.py mel $i cpu
    uv run python probes/asr.py $i cpu
    foreach ($mode in "default","noflash","nocoop","safe") {
        uv run python probes/asr.py $i vulkan $mode
    }
    uv run python probes/pitch.py $i swift
    uv run python probes/pitch.py $i crepe
    node probes/shengyu.cjs yin $i
}
node probes/shengyu.cjs validate
uv run python probes/quality.py
uv run python probes/report.py
uv run pytest tests/adapters
uv run ruff check src/songforge/adapters tests/adapters probes
```
