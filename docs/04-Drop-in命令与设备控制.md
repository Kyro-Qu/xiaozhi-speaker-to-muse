# 04 · Drop-in 命令与设备控制

Muse 的 Linux SDK 内置了 `device.health`、`system.run`、`file.read`、`file.write`，但这些对一台“音箱”来说不够直观。**Drop-in（插入式）命令**允许你不改 SDK 一行代码，只在 `/userdata/musegadget/commands.d/` 放 JSON 文件，就向 Muse 暴露自定义命令。本教程放了 5 个 `speaker.*` 命令，让 Muse 能查状态、调音量、控制播放、朗读文本。

---

## 4.1 Drop-in 命令的工作方式

1. `musegadget` 启动时读取 `MUSEGADGET_COMMANDS_DIR`（本教程是 `/userdata/musegadget/commands.d`）下所有 `*.json`（**只在启动时读取一次**：改了 JSON 后要重启 `serve.sh` 或 `muse_voice.py` 才会生效；格式错误的 JSON 只会记录并跳过，不会让服务崩溃）；
2. 把每个命令的名字、描述、参数 schema 注册给云端（`link.register`）；
3. 云端决定调用时下发 `link.invoke`，SDK 启动 `exec` 进程；
4. **声明的参数以 JSON 对象从 stdin 传入**；脚本 stdout 如果本身是合法 JSON 对象，会直接作为结果返回给 Muse，否则包装成 `{"output": ...}` 返回。退出码非 0 或超过 `timeout_ms` 视为失败；
5. `exec` 是**无 shell** 的 argv 数组（文件名长度、格式有限制）。

一个最小示例：

```json
{
  "description": "Set the speaker volume.",
  "exec": ["/userdata/musegadget/bin/speaker_post", "/api/v1/volume"],
  "required": {
    "level": {"type": "integer", "description": "New volume, 0 (mute) to 100 (maximum)."}
  },
  "timeout_ms": 8000
}
```

字段：

| 字段 | 必填 | 含义 |
|---|---|---|
| `description` | 是 | 给 Muse（模型）看的英文说明，写清楚什么时候用、参数含义 |
| `exec` | 是 | 可执行文件与参数数组；参数不要带 shell 语法 |
| `required` | 否 | 必填参数，键是参数名，值是 JSON Schema 片段（`type`、`description`，也可加 `enum`） |
| `optional` | 否 | 可选参数，格式同上 |
| `timeout_ms` | 否 | 默认 30 s（`30000`），范围 1～600000 ms；播报类可给 15000 |

**命名与参数限制（来自 SDK `commands.py`）**：

- 命令名必须匹配 `[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+`，长度 ≤ 64，且**不能以 `system.`、`file.`、`device.`、`link.` 开头**（保留给内置命令）；
- 参数 `type` 支持 `string`、`integer`、`number`、`boolean`、`object`、`array`；单文件 ≤ 64 KB；
- 文件名就是命令名（如 `speaker.status.json` → `speaker.status`）。

---

## 4.2 原厂 `speaker_app` 的本地 HTTP API（无鉴权，仅监听 127.0.0.1:80）

原厂小智的应用 `speaker_app` 本身就在本机 80 端口提供控制接口，网页控制台也用它。**这部分的接口无需任何鉴权头**，可以通过 `wget` 直接调用：

| 方法与路径 | 作用 |
|---|---|
| `GET /api/v1/status` | 播放状态、音量、语音状态、Wi-Fi SSID/信号、蓝牙、温度、内存等 |
| `POST /api/v1/player` `{"action":"toggle\|play\|pause\|stop\|next\|previous"}` | 播放控制 |
| `POST /api/v1/volume` `{"level":0-100}` | 音量 |
| `POST /api/v1/music/pause` `{"on":true\|false}` | 暂停/恢复当前音乐（保留进度） |
| `POST /api/v1/announce` `{"text":"..."}` | TTS 朗读（依赖 `voice.tts_url`，见 4.5 的坑） |
| `GET /api/v1/online/search?source=…&q=…`、`POST /api/v1/online/play` | 在线搜索/播放 |
| `GET/POST /api/v1/config`、`/api/v1/nas/*`、`/api/v1/wifi/*`、`/api/v1/bt/*` | 高级控制（本教程未封装） |

设备上的 `wget` 是 BusyBox 版，不支持 HTTPS，但访问 `127.0.0.1` 的 HTTP 足够。

---

## 4.3 5 个 `speaker.*` 命令

本仓库 `device/musegadget/commands.d/` 里已经写好。`speaker.status` 调用 `bin/speaker_status`，其余 4 个调用 `bin/speaker_post`：

| 文件 | 命令 | 参数 | 作用 |
|---|---|---|---|
| `speaker.status.json` | `speaker.status` | — | 执行 `bin/speaker_status`（它先试 `GET 127.0.0.1/api/v1/status`，失败再返回纯 Muse 模式状态） |
| `speaker.volume.json` | `speaker.volume` | `level` (int 0–100) | 优先 `POST /api/v1/volume`；无 HTTP 服务时直接调 ALSA |
| `speaker.playback.json` | `speaker.playback` | `action` (string) | `POST /api/v1/player` |
| `speaker.music_pause.json` | `speaker.music_pause` | `on` (bool) | `POST /api/v1/music/pause` |
| `speaker.announce.json` | `speaker.announce` | `text` (string) | 优先 `POST /api/v1/announce`；无 HTTP 服务时用在线 TTS + `mpg123` 朗读 |

放置方法：

```sh
mkdir -p /userdata/musegadget/commands.d /userdata/musegadget/bin
# 把 device/musegadget/commands.d/*.json 拷到设备对应目录
# 把 device/musegadget/bin/speaker_post 和 speaker_status 拷到 /userdata/musegadget/bin/
chmod 755 /userdata/musegadget/bin/speaker_post /userdata/musegadget/bin/speaker_status
```

### `bin/speaker_post` 的逻辑

1. `DATA=$(cat)`：把 stdin 的 JSON 原样读出来；
2. 先用 `wget -T 2` 往 `http://127.0.0.1<path>` POST，2 秒内拿到响应就直接输出并退出（兼容原厂 `speaker_app` 正在运行）；
3. 否则进入**纯 Muse 模式（standalone）**回退：

| 路径 | 回退行为 |
|---|---|
| `/api/v1/volume` | 解析 `level`；`amixer -c 0` 设置 `Speaker Switch`、`Master Playback Volume`（0..99）、`DAC HPOUT Left/Right Volume`（8..28）；把 `level` 记到 `/tmp/muse_volume`；返回 `{"ok":true,"volume":N,"mode":"muse_alsa"}` |
| `/api/v1/announce` | 从 JSON 提取 `text`，用 `od` 把 UTF-8 字节做 URL 编码（不启 Python 进程，省内存），`wget` 拉百度翻译 TTS 的 MP3 到 `/tmp/muse_ann.mp3`，`mpg123 -q -o alsa -a default` 播放，删除临时文件 |
| `/api/v1/player`、`/api/v1/music/pause` | 明确返回 `speaker_app is stopped in standalone Muse voice mode`（原厂播放器没跑，没法控制） |

### `bin/speaker_status` 的逻辑

- 先试 `wget -T 2 http://127.0.0.1/api/v1/status`；成功就原样返回原厂 JSON；
- 否则返回纯 Muse 模式 JSON：`{"ok":true,"state":"idle","mode":"muse_voice","volume":…,"ip":"…","uptime_s":…,"mem_avail_kb":…,"wakeup":"Hey Muse"}`。
  - 音量读 `/tmp/muse_volume`，没有则从 `amixer` 的 Master Playback Volume 反推；
  - 默认 `wakeup` 字符串是本仓库默认的 `你好贾维斯`；如果你切换成英文 `meta` 引擎，可自行把 `speaker_status` 里的 `wakeup` 改成 `"Hey Muse"`（只是展示用途）。

---

## 4.4 测试命令

在设备上直接测（不需要等 Muse 调用）：

```sh
# 1) 看命令是否被加载：重启服务后看日志里 "commands from ..." 一行
tail -n 30 /tmp/muse_voice.log 2>/dev/null | grep 'commands from' || tail -n 30 /userdata/musegadget/musegadget.log 2>/dev/null | grep 'commands from'

# 2) 状态
/usr/bin/wget -qO- http://127.0.0.1/api/v1/status | head -c 400; echo

# 3) 调音量（传 JSON 到 stdin）
printf '{"level":40}' | /userdata/musegadget/bin/speaker_post /api/v1/volume; echo
amixer -c 0 cget name='Master Playback Volume' | head -2

# 4) 播报（纯 Muse 模式下会自己联网拉 TTS；原厂 speaker_app 在线时走 /api/v1/announce）
printf '{"text":"测试播报"}' | /userdata/musegadget/bin/speaker_post /api/v1/announce; echo

# 5) 状态封装（纯 Muse 模式）
/userdata/musegadget/bin/speaker_status; echo
```

在手机 Muse App 里测试（关键技巧）：

- 直接说“帮我调一下音箱音量”，助手有时会沿上文误答“没有已配对的音箱”。可以明确地说：
  - *“List all currently paired and online gadgets with their node_id and commands, then call `speaker.status` on `<gadget-xxxxxx>`.”*
  - *“Call `speaker.volume` on `<gadget-xxxxxx>` with level 50.”*
- 设备侧应在 `/userdata/musegadget/musegadget.log` 或 `/tmp/muse_voice.log` 里看到对应的 `invoke speaker.xxx` 与 `ok in N ms` 日志。

> 经验：Muse 后端是实时看设备列表的，但聊天上下文里的旧误导可能让模型“嘴硬”。新开一个会话或带上 node_id、要求先列在线设备，通常就能正确触发。这不是设备或协议故障。

---

## 4.5 关于 `speaker.announce` 的两个坑

1. **`/api/v1/announce` 返回 400**：原厂小智靠 `/userdata/cfg/app.json` 里的 `voice.tts_url` 生成语音（支持 `{text}` 占位符）。原配置里 `tts_url` 为空，于是接口直接返回 `400 Bad Request`。
   - 理论上可通过 `POST /api/v1/config` 把 `tts_url` 配成一个返回音频的模板（例如 `http://fanyi.baidu.com/gettts?lan=zh&text={text}&spd=5&source=web`），接口确实会返回 200 并把音频缓存到 `/userdata/announce/*.audio`（会占用紧张的 `/userdata` 空间，需定期清理）。**但这解决不了下面第 2 点的无声问题**；
   - 所以推荐**直接停用原厂 `speaker_app`（或切到纯 Muse 语音模式）**，让 `speaker_post` 自己拉 TTS MP3 并用 `mpg123` 播放，最稳定。
2. **原厂 `speaker_app` 的 `prompt` 通道不解码 MP3（实测踩坑）**：虽然配置 `tts_url` 后 `POST /api/v1/announce` 返回 `200 OK {"ok":true}`，云端调用日志也显示 `ok`，但实测原厂 `sources.prompt` 混音通道对这些 MP3 音频显示 `active: False, level: 0`（只真正播放 WAV 文件，原厂 `system_poweron.wav` 和转码后的 WAV 都是 `active: True`）。因此接口“成功”≠ 喇叭真的出声。见 docs/05。

---

## 4.6 安全说明

- 原厂 HTTP API **没有鉴权**，但只监听 `127.0.0.1`，局域网无法直接访问；只要别把它暴露到 `0.0.0.0` 即可。
- Drop-in 命令以 `musegadget run --run-as` 指定的账号执行；零刷机原型里用了 `--run-as root`（因为设备上没有专门的普通用户、且音频设备需要权限）。这意味着 Muse 下发的 `system.run` 等命令权限很大，**只在你完全信任的账号/设备上启用**，或按 docs/10 自行收紧。

下一步：[05 · 音频硬件与 ALSA 初始化](05-音频硬件与ALSA初始化.md)