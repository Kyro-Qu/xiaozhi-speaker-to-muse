# `device/` 文件说明与部署位置

这里的文件**不含任何真实 token、IP、SSID、MAC 或账号信息**。除了 `tools/*.py` 在电脑上运行，其余文件最终都在设备上。

## 文件 → 设备目标路径

| 仓库内文件 | 设备目标路径 | 权限 | 说明 |
|---|---|---|---|
| `device/runtime/musegadget-env.sh` | `/userdata/runtime/musegadget-env.sh` | 644 | 运行时环境变量（`STATE_DIR`、`SSL_CERT_FILE` 等），见 docs/02 |
| `device/runtime/musegadget.sh` | `/userdata/runtime/musegadget.sh` | 755 | `python3.9 -m musegadget "$@"` 包装器 |
| `device/musegadget/muse_voice.py` | `/userdata/musegadget/muse_voice.py` | 644 | 主语音守护进程（保活 + 唤醒 + 录音 + TTS + 喂狗 + 校时） |
| `device/musegadget/voice_frontend.py` | `/userdata/musegadget/voice_frontend.py` | 644 | sherpa-onnx ctypes 封装（中文 KWS / 多麦混合 / AGC） |
| `device/musegadget/voice_tuning.env` | `/userdata/musegadget/voice_tuning.env` | 644 | 额外 CLI 参数（默认空 `VOICE_EXTRA_ARGS=""`） |
| `device/musegadget/pair.sh` | `/userdata/musegadget/pair.sh` | 755 | 打开 BLE 配对窗口（默认 600 秒） |
| `device/musegadget/serve.sh` | `/userdata/musegadget/serve.sh` | 755 | 后台启动 `musegadget run --run-as root`（仅命令模式/诊断时用，与 `muse_voice.py` 互斥） |
| `device/musegadget/voice_start.sh` | `/userdata/musegadget/voice_start.sh` | 755 | 开启 Muse 自启并重启 supervisor（依赖 docs/07 wrapper） |
| `device/musegadget/restore_speaker.sh` | `/userdata/musegadget/restore_speaker.sh` | 755 | 永久恢复原厂小智 |
| `device/musegadget/rollback.sh` | `/userdata/musegadget/backups/rollback.sh` | 755 | 按备份目录名回滚（用法：`sh rollback.sh <iter目录名>`） |
| `device/musegadget/bluetooth-main.conf` | `/userdata/musegadget/bluetooth-main.conf` | 644 | 给 `bluetoothd-patched` 用的最小配置（`ReverseServiceDiscovery = false`） |
| `device/musegadget/commands.d/*.json` | `/userdata/musegadget/commands.d/` | 644 | 5 个 drop-in 命令：`speaker.status/volume/playback/music_pause/announce` |
| `device/musegadget/bin/speaker_post` | `/userdata/musegadget/bin/speaker_post` | 755 | 向本机 HTTP API 发 POST，失败则回退 ALSA / 百度翻译 TTS + mpg123 |
| `device/musegadget/bin/speaker_status` | `/userdata/musegadget/bin/speaker_status` | 755 | 返回纯 Muse 模式下的设备状态 JSON |
| `device/oem/speaker_app` | `/oem/bin/speaker_app` | 755 | 开机 wrapper；**覆盖前先** `cp -p /oem/bin/speaker_app /oem/bin/speaker_app.orig` |
| `device/tools/patch_bluetoothd.py` | 电脑上运行 | — | 输入原版 `bluetoothd`，输出 `bluetoothd-patched` 并校验 SHA256（见 docs/03） |
| `device/tools/patch_ble_server.py` | 电脑上运行（改 runtime 里的 `ble_server.py`） | — | 给 GATT 服务加 6-handle 垫片（见 docs/03） |
| `device/tools/pair_with_bluetoothd_patch.sh` | `/userdata/musegadget/pair_with_bluetoothd_patch.sh` | 755 | 用补丁版 bluetoothd 启动蓝牙并执行 `pair.sh` |
| `device/tools/build_wakeword_cross.sh` | Linux 构建主机上运行 | 755 | 交叉编译官方 `libmuse_wakeword.so` / `ww-run`（见 docs/06） |

## 不在仓库里、需要你自行准备的文件

- Python 3.9 arm64 运行时 `runtime.tar.gz`（按 docs/02 用 Debian bullseye arm64 拆包制作），解压到 `/userdata/runtime/` 后还需要放入 `musegadget` 包（来自你 clone 的 `muse-gadget-sdk/linux/src/musegadget`）。
- `libmuse_wakeword.so` / `ww-run`：用 `build_wakeword_cross.sh` 编译得到（仅在 `--wake-engine meta` 时需要）。
- `/userdata/musegadget/sdk_token`（`mgst_...`，权限 600）、`/userdata/musegadget/ca-bundle.pem`。
- `/userdata/musegadget/pairing.json`、`identity.json`、`bluetoothd-patched`：由配对流程/补丁脚本在你的设备上生成。
- `/userdata/musegadget/backups/iter*/`：可选的历史版本备份，由你自己按 docs/08 归档。

## 一键批量上传示例（在仓库根目录，电脑上执行）

```sh
IP=<SPEAKER_IP>
ssh root@$IP 'mkdir -p /userdata/musegadget/commands.d /userdata/musegadget/bin /userdata/musegadget/logs'
scp device/musegadget/*.py device/musegadget/*.sh device/musegadget/*.env device/musegadget/bluetooth-main.conf root@$IP:/userdata/musegadget/
scp device/musegadget/commands.d/*.json root@$IP:/userdata/musegadget/commands.d/
scp device/musegadget/bin/speaker_post device/musegadget/bin/speaker_status root@$IP:/userdata/musegadget/bin/
ssh root@$IP 'chmod 755 /userdata/musegadget/*.sh /userdata/musegadget/bin/*; chmod 644 /userdata/musegadget/*.py /userdata/musegadget/*.env'
# docs/02 已部署 /userdata/runtime/ 后再上传 runtime 脚本：
scp device/runtime/musegadget-env.sh device/runtime/musegadget.sh root@$IP:/userdata/runtime/
ssh root@$IP 'chmod 755 /userdata/runtime/musegadget.sh'
# 最后一步（docs/07）：备份原厂并安装 wrapper
scp device/oem/speaker_app root@$IP:/oem/bin/speaker_app
```

> 提醒：设备内存只有 116 MB，同一时刻只跑一个 Python 进程；上传/改文件时不要同时启动 `pair`/`run`/`muse_voice.py`。