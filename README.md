# 把小智音箱变成 Meta Muse 音箱（RK3308 零刷机实战教程）

> 面向对象：手里有一台 **RK3308 小智音箱**（`IceOS 0.1.8`，Buildroot 2021.11，116 MB 内存），想把它接入 **Meta Muse Gadgets**，在 Muse App 里以“社区设备”的方式使用，并希望保留一键恢复原厂小智的能力。
>
> **不刷固件、不改只读 rootfs、不拆机。** 所有改动都落在可写的 `/userdata` 分区，以及 `/oem/bin/speaker_app` 上的一个可逆启动包装脚本。

[English TL;DR](#english-tldr) | 开始阅读：[docs/01-总览与硬件前提.md](docs/01-总览与硬件前提.md)

---

## 这个方案能做什么（均已实机验证）

| 能力 | 状态 | 说明 |
|---|---|---|
| 作为 Muse Gadget 上线 | ✅ | Muse App「设置 → 设备」出现 `xiaozhi · 在线 · 社群`，`device.health` 可用 |
| 控制音箱（放歌 / 音量 / 状态 / 播报） | ✅ | `speaker.status`、`speaker.volume`、`speaker.playback`、`speaker.music_pause`、`speaker.announce` 五个 drop-in 命令 |
| 免按键语音唤醒 | ✅ | 支持原厂 rootfs 自带的中文 KWS「你好，贾维斯」（当前默认）；也可切到官方 `libmuse_wakeword.so` 英文 “Hey Muse” |
| 语音对话 + 原声回复 | ✅ | 唤醒 → 本地 VAD 录音 → `send_voice` → Muse 回复 → 官方 `stream_tts` → `mpg123` 播报，回复后 6 秒可直接追问 |
| 物理按键交互 | ✅ | 播放/静音键可唤醒；音量键本地调音量（±10%） |
| 拔电重启自动恢复 | ✅ | 冷启动约 22～26 秒自动进入 Muse 语音模式；Wi-Fi 异常时自动回退原厂小智 |
| 一键恢复原厂小智 | ✅ | `sh /userdata/musegadget/restore_speaker.sh` |
| 远场拾音增强（已内置默认） | ✅（实测到 -18 dB） | 中文 KWS「你好，贾维斯」+ 4 麦加权 + 录音 AGC；-24 dB 以下受信噪比物理限制 |

> 说明：Muse 是 Meta 的在线服务，账号、App 上架区域与网络连通性是使用前提；本项目是社区逆向/实践记录，**与 Meta 无关**，协议随时可能变化。

---

## 架构总览

```text
┌──────────────────────────── RK3308 小智音箱 ────────────────────────────┐
│                                                                          │
│  /oem/bin/speaker_app (wrapper, 可逆)                                    │
│    ├─ 无 /userdata/musegadget/autoboot_muse → exec 原厂 speaker_app.orig │
│    └─ 有标志文件 → 等 wlan0 → 初始化 ALSA → exec muse_voice.py           │
│                                                                          │
│  /userdata/runtime/        Python 3.9 (Debian bullseye arm64 拆包)       │
│    └─ musegadget + websockets/cryptography/dbus/gi                       │
│                                                                          │
│  /userdata/musegadget/                                                   │
│    ├─ muse_voice.py        单进程：LinkSession 保活 + 唤醒 + 录音 + TTS   │
│    ├─ libmuse_wakeword.so  官方 “Hey Muse” 唤醒引擎 (aarch64)            │
│    ├─ voice_frontend.py    sherpa-onnx 中文 KWS / AGC (可选)             │
│    ├─ commands.d/*.json    drop-in 命令 (speaker.*)                      │
│    ├─ bin/speaker_post     HTTP→本机 API / ALSA 回退                     │
│    ├─ sdk_token (600)      你在 gadgets.muse.ai 生成的 mgst_…            │
│    ├─ pairing.json (600)   BLE 配对后生成的凭据                          │
│    └─ bluetoothd-patched   BlueZ 5.68 三字节补丁版（仅配对时用）         │
│                                                                          │
│  /userdata/cfg/            原厂小智配置 (wpa_supplicant.conf, app.json)  │
└──────────────────────────────────────────────────────────────────────────┘
              │ ① BLE 广播 / GATT 配对（一次性）        │ ② WSS + Noise（设备主动出站）
              ▼                                         ▼
        手机 Muse App  ◀──── 账号/会话 ────▶  Muse 云端（Muse Gadget VM）
```

- **① 配对只做一次**：凭据写入 `/userdata/musegadget/pairing.json`，重启不丢，之后 BLE 不参与。
- **② 日常只出站**：设备只需能访问互联网（HTTPS/WSS 443），不需要公网 IP 或端口映射。

---

## 你需要准备什么

**硬件 / 系统**

- 一台 RK3308 小智音箱（`IceOS 0.1.8`，Buildroot 2021.11，aarch64，116 MB RAM）。
  - 同方案的思路可参考用于其它 Buildroot RK3308 设备，但 **BlueZ 补丁偏移、音频混音器名称、DTS/分区等均为本机型实测值**，其它机型需自行核对。
- 音箱和电脑在同一局域网，音箱能 SSH（Dropbear，默认 `root` / `123456`，见 [docs/01](docs/01-总览与硬件前提.md)）。
- 一台 Linux 主机（x86_64 即可；教程中的命令以 Ubuntu/Debian 为例，用于准备 arm64 Python 运行时、交叉编译唤醒引擎）。

**账号 / 软件**

- Meta Muse 账号 + 手机 Muse App（iOS/Android）。
- 在 `https://gadgets.muse.ai/settings/sdk-tokens` 生成一个以 `mgst_` 开头的 **SDK token**（48 字符，**不要提交到 git / 不要截图外传**）。
- 手机 App 中打开：`设置 → 设备 → 开发者模式 → 允许社区设备 (Allow community devices)`。
- 能访问 Muse 服务的网络（`https://gadgets.muse.ai`、WSS 443）。

**内存与空间纪律（重要）**

- 整机只有 **116 MB 内存**：同一时间只允许 **1 个** Python/Muse 进程；`pair` 与 `run` 不能同时跑，否则 OOM → 看门狗复位。
- `/userdata` 只有约 **30 MB** 可用：Python 运行时约占 25 MB，上完线后只剩几 MB，不要往 `/userdata` 塞大文件。

---

## 目录结构

```text
xiaozhi-speaker-to-muse/
├── README.md                          ← 你在这里
├── LICENSE                            ← Apache-2.0（与上游 muse-gadget-sdk 一致）
├── docs/
│   ├── 01-总览与硬件前提.md            设备画像、Muse SDK 要求、路线选择
│   ├── 02-零刷机部署运行环境.md        Python 3.9 运行时、CA 证书、目录与权限
│   ├── 03-BLE配对与BlueZ修复.md        BlueZ 5.68 补丁、GATT handle 垫片、配对流程
│   ├── 04-Drop-in命令与设备控制.md      speaker.* 命令、本地 HTTP API、ALSA 回退
│   ├── 05-音频硬件与ALSA初始化.md       8 通道麦克风映射、混音器参数、MP3/WAV 坑
│   ├── 06-语音唤醒与对话.md             唤醒引擎、VAD、send_voice、官方 TTS 播放
│   ├── 07-开机自启看门狗与校时.md       wrapper 持久化、喂狗、无 RTC 校时、回退
│   ├── 08-远场拾音进阶优化.md           中文 KWS + 4 麦 + AGC（含实测数据）
│   ├── 09-故障排查手册.md               症状 → 根因 → 修复 → 验证
│   └── 10-安全隐私与已知限制.md         脱敏清单、安全边界、已知限制
├── device/                            ← 可直接拷到设备上的文件（位置见 device/README.md）
│   ├── README.md
│   ├── runtime/                        musegadget-env.sh, musegadget.sh
│   ├── musegadget/
│   │   ├── pair.sh / serve.sh / voice_start.sh / restore_speaker.sh / rollback.sh
│   │   ├── muse_voice.py / voice_frontend.py / voice_tuning.env
│   │   ├── bluetooth-main.conf
│   │   ├── commands.d/*.json
│   │   └── bin/speaker_post, bin/speaker_status
│   ├── oem/speaker_app                 ← 开机包装脚本（替换 /oem/bin/speaker_app）
│   └── tools/
│       ├── patch_bluetoothd.py         ← 给 BlueZ 5.68 打 3 字节补丁
│       ├── patch_ble_server.py         ← 给 musegadget 的 ble_server.py 加 handle 垫片
│       ├── pair_with_bluetoothd_patch.sh
│       └── build_wakeword_cross.sh     ← 交叉编译 libmuse_wakeword.so
└── .gitignore
```

---

## 快速开始（导航）

> 每一步都给出“为什么”和“怎么验证”，详细命令见对应文档。建议按顺序做，不要跳步。

1. **摸底设备**：确认系统版本、分区、内存、蓝牙能力 —— [docs/01](docs/01-总览与硬件前提.md)
2. **部署 Python 运行时到 `/userdata/runtime`**，处理系统 CA 黑名单问题，写 `sdk_token` —— [docs/02](docs/02-零刷机部署运行环境.md)
3. **BLE 配对**：给 `bluetoothd` 打 3 字节补丁（解决 `provision_v2` ATT 13），必要时给 `ble_server.py` 加 6-handle 垫片（解决 `Invalid Handle`），然后在手机 App 里完成配对 —— [docs/03](docs/03-BLE配对与BlueZ修复.md)
4. **放 drop-in 命令**：让 Muse 能调 `speaker.status / volume / playback / music_pause / announce` —— [docs/04](docs/04-Drop-in命令与设备控制.md)
5. **了解音频硬件**：8 通道麦克风、ALSA 混音器初始化 —— [docs/05](docs/05-音频硬件与ALSA初始化.md)
6. **部署语音模式** `muse_voice.py`（+ 可选的 `libmuse_wakeword.so`）：实现唤醒 → 录音 → 对话 → 官方 TTS 播报 —— [docs/06](docs/06-语音唤醒与对话.md)
7. **固化开机自启**：`/oem/bin/speaker_app` wrapper、看门狗喂狗、无 RTC 校时、一键回退原厂 —— [docs/07](docs/07-开机自启看门狗与校时.md)
8. **（进阶）远场拾音优化**：中文唤醒词、4 麦加权、录音 AGC（已内置为默认，这里讲原理和调参）—— [docs/08](docs/08-远场拾音进阶优化.md)
9. 遇到问题先查 [docs/09-故障排查手册.md](docs/09-故障排查手册.md)；发布到 GitHub 前按 [docs/10](docs/10-安全隐私与已知限制.md) 自查脱敏。

---

## 已实测的 Muse 命令

放在 `/userdata/musegadget/commands.d/`，由 Muse 通过 `link.invoke` 调用：

| 命令 | 参数 | 作用 |
|---|---|---|
| `speaker.status` | — | 返回音箱状态（纯 Muse 模式返回 mode/volume/IP/uptime/mem/wakeup） |
| `speaker.volume` | `{"level": 0-100}` | 设置音量（有 `speaker_app` 走 HTTP，没有则直接调 ALSA） |
| `speaker.playback` | `{"action": "toggle\|stop\|next\|previous"}` | 播放控制（需 `speaker_app` 在线） |
| `speaker.music_pause` | `{"on": true\|false}` | 暂停/恢复（需 `speaker_app` 在线） |
| `speaker.announce` | `{"text": "..."}` | 朗读一段话（纯 Muse 模式用 TTS + `mpg123`） |

在 Muse App 里调用时，如果助手说“没有已配对设备”，可以明确地让它：**先列出当前在线的 gadgets 及其 node_id，再在指定 node_id 上调用 `speaker.status`**（原因见 docs/04）。

---

## 安全与合规提醒（务必读）

- **这是未修改的社区设备玩法**：Muse 对这台的授权等同于运行账号的授权。原型里为了绕过权限问题用了 `--run-as root`，正式长期使用建议按 [docs/10](docs/10-安全隐私与已知限制.md) 的说明收紧。
- **SDK token / pairing.json 里的 access_token 是密码级凭据**：不要提交到仓库、不要发到聊天或截图里。仓库里的脚本不含任何真实 token。
- **本仓库所有示例均使用占位符**：`<SPEAKER_IP>`、`<YOUR_WIFI_SSID>`、`<YOUR_MGST_TOKEN>`、`MuseGadgetXXXXXX` 等；你在按教程操作时替换成自己的值即可。
- **合规**：请自行确认所在地区可合法使用 Muse 服务，并遵守 Meta 的服务条款；不要用于未经授权的设备或网络。本教程不附带任何保证，刷写/修改有风险，请先备份并保留回退手段。

---

## 致谢

- [meta/muse-gadget-sdk](https://github.com/meta/muse-gadget-sdk)（原 `facebookincubator/muse-gadget-sdk`）—— Muse Linux Device SDK、`linux/wakeword` 唤醒引擎，Apache-2.0。
- [BlueZ](https://github.com/bluez/bluez) 5.68（设备自带）及其 GATT 实现。
- 原厂小智音箱 `IceOS`（Buildroot/BlueZ/sherpa-onnx 等开源组件）。
- [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)（设备 rootfs 自带库与模型，用于进阶中文唤醒）。

本项目文档与脚本采用 Apache-2.0 协议，详见 [LICENSE](LICENSE)。

---

## English TL;DR

This repository is a sanitized, test-verified field guide for turning a **RK3308 Xiaozhi speaker** (IceOS 0.1.8, Buildroot 2021.11, 116 MB RAM) into a **Meta Muse gadget** *without reflashing the firmware*.

What it covers: deploying a self-contained Python 3.9 arm64 runtime on `/userdata`, fixing BlueZ 5.68's GATT write-length bug (3-byte `bluetoothd` patch) and Android GATT-cache handle mismatch (6-handle pad service), BLE pairing via the Muse app, drop-in commands (`speaker.*`) for the stock local HTTP API / ALSA fallback, wake-word voice chat (on-device Chinese KWS by default, or the official "Hey Muse" wake-word library) with official TTS playback, watchdog feeding + RTC-less clock sync for cold boot, a safe reversible `/oem/bin/speaker_app` wrapper, far-field microphone tuning (4-mic weighting + AGC), and a symptom→fix troubleshooting guide.

No real tokens, IPs, SSIDs, MACs, device IDs or account names are included — replace placeholders like `<SPEAKER_IP>` and `<YOUR_MGST_TOKEN>` with your own values. Everything here is an unofficial community experiment, not affiliated with Meta.