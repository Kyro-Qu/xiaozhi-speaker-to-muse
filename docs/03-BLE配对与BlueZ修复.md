# 03 · BLE 配对与 BlueZ 5.68 修复

Muse 的配对走 BLE：设备作为外设广播 `MuseGadgetXXXXXX`，手机 App 连上来，通过 GATT 写入配对数据（其中包括一个 **512 字节的单次 ATT Write：`provision_v2`**）。这一台小智音箱自带的 BlueZ 5.68 有两个问题会让配对卡死；本章给出根因、补丁和完整操作顺序。**配对只做一次，成功后日常不再需要蓝牙。**

---

## 3.1 配对前检查

```sh
# 设备上
ps w | grep -E 'bluetoothd|hciattach|dbus'         # 三个进程都应在
bluetoothctl show | grep -E 'Powered|Roles|Discoverable|SupportedInstances'
# 期望：Powered: yes、Roles 含 peripheral、SupportedInstances > 0
ls -l /userdata/runtime/musegadget.sh /userdata/musegadget/sdk_token
```

**内存红线**：开始配对前，不能有常驻的 `musegadget run` 或 `muse_voice.py`。`pair.sh` 会先停掉它们；不要同时手动再起一个 Python。

---

## 3.2 坑 A：`provision_v2` 返回 ATT status=13（Invalid Attribute Value Length）

### 现象

`pair.log` 里能看到：

```text
RX pairing_client_hello → TX pairing_ready → ... → pairing confirmed (app consent)
RX wifi_scan → TX wifi_scan_result
# 下一步 provision_v2 写入失败，手机端反复重连（看起来像“一直循环”）
```

### 根因（源码 + 反汇编实测）

BlueZ 5.68 的 `src/gatt-server.c` 在检查 ATT 写长度时，把 ATT 头（handle）也算进了 value 长度：

- `write_cb()`：对单次 Write 调 `check_length(length, 0)`，而 `length` 已包含 2 字节 handle → 512 字节数据变成 514 > `BT_ATT_MAX_VALUE_LEN`（512），返回 `0x0d`；
- `prep_write_cb()`：类似，把 4 字节头算进 `length + offset`。

官方 `install.sh` 的规避写法是往 `/etc/bluetooth/main.conf` 写 `[GATT] ExchangeMTU = 256`，让手机协商到更小的 MTU。但这条在这台设备的 5.68 上**也不生效**：`main.c` 的 `parse_config_int()` 有个反向比较 `if (tmp < max)`，任何 `< 517` 的 `ExchangeMTU` 都会被判 `out of range (> 517)` 并忽略。改 `[General] ReverseServiceDiscovery = false` 也无法降低 MTU（手机仍然 `onConfigureMTU mtu=517`）。

### 解法：给 `bluetoothd` 打 3 个字节的补丁

从设备取出 `/usr/libexec/bluetooth/bluetoothd`（aarch64 PIE、stripped，1,303,088 字节），用 capstone 等反汇编定位内联的 `check_length`，把 3 条 `cmp` 指令的立即数字节各改 1 字节（AArch64 是小端编码，下表给的是**被改字节本身的文件偏移** = 4 字节指令起始偏移 + 1）：

| 被改字节文件偏移（指令起始） | 原字节 | 新字节 | 含义 |
|---|---|---|---|
| `0xbd389`（指令在 `0xbd388`） | `0x02` (`cmp #0x200`) | `0x12` (`cmp #0x204`) | `prep_write_cb`：PDU 长度上限 512 → 516 |
| `0xbd39d`（指令在 `0xbd39c`） | `0x00` (`cmp #0x200`) | `0x10` (`cmp #0x204`) | `prep_write_cb`：`length + offset` 上限 512 → 516 |
| `0xbe31d`（指令在 `0xbe31c`） | `0x02` (`cmp #0x200`) | `0x0a` (`cmp #0x202`) | `write_cb`：含 2 字节 handle 的长度上限 512 → 514 |

**只对下面这个二进制生效**（不同固件/发行版请勿盲打）：

```text
原始 SHA256:  08b2b29d97a24b051450dd200ac1cf4e2b01a52f31af7e1f4a103994bebbcdd7
补丁后 SHA256: 87db218a7724e01db43c8c423ce299e701fcef69838121d1a081735579e729ad
```

本仓库的 `device/tools/patch_bluetoothd.py` 会自动校验 SHA256、改 3 个字节并再次校验；不符合就拒绝。

### 操作步骤

```bash
# 1. 在电脑上取原版 bluetoothd
scp root@<SPEAKER_IP>:/usr/libexec/bluetooth/bluetoothd ./bluetoothd.orig
sha256sum ./bluetoothd.orig
# 必须与上面"原始 SHA256"一致，否则停下来核对固件版本

# 2. 打补丁（在 Linux / macOS / Windows + Python3 都可以）
python3 device/tools/patch_bluetoothd.py ./bluetoothd.orig ./bluetoothd-patched
# 期望输出：patched 0xbd389 ... / SHA256 OK: 87db218a...

# 3. 上传到设备
scp ./bluetoothd-patched root@<SPEAKER_IP>:/userdata/musegadget/bluetoothd-patched
ssh root@<SPEAKER_IP> 'chmod +x /userdata/musegadget/bluetoothd-patched'
```

> **为什么放 `/userdata` 而不是覆盖 `/usr/libexec/bluetooth/bluetoothd`**：rootfs 是只读 squashfs，本来也改不了。我们只在配对时手动用补丁版替换进程，原二进制不动。日常运行不需要蓝牙，所以重启后原厂 `S40bluetoothd` 启动原版也没关系；需要重新配对时再执行下面的脚本即可。

### 启动补丁版 bluetoothd

```sh
# 设备上
/userdata/musegadget/bluetoothd-patched -n -f /userdata/musegadget/bluetooth-main.conf
```

- `bluetooth-main.conf`（本仓库 `device/musegadget/`）只需保留 `[General]` 下的 `ReverseServiceDiscovery = false`（可选）；**不要写 `ExchangeMTU = 256`**，在 5.68 上只会触发 `out of range (> 517)` 警告，起不到作用。
- 需要调试日志时再加 `-d '*'` 并重定向到 `/tmp/btd_debug.log`（日志量较大，仅排障用）。
- 需要让适配器可被发现时：

```sh
bluetoothctl system-alias "Xiaozhi-Muse"      # 只是配对前的系统标签，任意名字
bluetoothctl discoverable on
```

> **手机蓝牙扫描里看到的名字是 `MuseGadgetXXXXXX`，不是上面的 `Xiaozhi-Muse`**：因为 `musegadget pair` 启动 BLE 时会调用 `ble_server.py` 把 BlueZ 的 `Adapter1.Alias` 设为 `local_name`（`MuseGadgetXXXXXX`）并设置广播 `LocalName`（`MuseGadgetXXXXXX`）。请在 App 内扫码列表里找 `MuseGadgetXXXXXX`。

---

## 3.3 坑 B：重配对时写 CCCD 返回 `Invalid Handle (0x01)`

### 现象

设备端 `bluetoothd` 重启后，手机发起连接，第一阶段正常，但写 TX 特征值的 CCCD（handle `0x0020`）时收到 `Invalid Handle`。

### 根因

Android 会在系统层缓存某个蓝牙适配器的 GATT 数据库（没有 root 很难清掉）。首次配对时手机记下的布局是：

```text
真实服务:  service decl 0x001b,  RX 0x001d,  TX 0x001f,  TX CCCD 0x0020
```

而 BlueZ 重启后 `gatt-db` 的 `next_handle` 从 `0x0015` 重新分配，核心服务占掉一部分后，真实服务落到 `0x0015–0x001a`。手机还按缓存的 `0x0020` 写 CCCD，自然找不到 —— 之后每次重连都会失败。

### 解法：6-handle 对齐垫片（pad service）

在 `musegadget` 的 `ble_server.py` 里，真实服务注册**之前**插入一个无害的 6-handle 服务，把真实服务顶回 `0x001b–0x0020`：

```text
pad Service 0000f00d-0000-1000-8000-00805f9b34fb
  char 0000f00d-0001-...  ["write"]           → service/char decl + value = 3 handles
  char 0000f00d-0002-...  ["read","notify"]   → 再 3 handles
合计占 0x0015–0x001a，真实服务回到 0x001b–0x0020
```

本仓库 `device/tools/patch_ble_server.py` 会检查版本并原地修改 `musegadget/ble_server.py`（同时生成 `.bak-时间戳` 备份）。**最简单的做法是在电脑上对要拷进 runtime 的那份 `ble_server.py` 打补丁**（设备本身没有 Python 3 自带的系统 Python，只有 `/userdata/runtime` 里的 `python3.9`）：

```bash
# 电脑端（已按 docs/02 组装好 runtime 目录时）：
python3 device/tools/patch_ble_server.py "$OUT/usr/lib/python3.9/site-packages/musegadget/ble_server.py"

# 如果 runtime 已经上传到设备了，且当前没在跑 muse_voice/pair（内存有余量），可以在设备上直接打补丁：
scp device/tools/patch_ble_server.py root@<SPEAKER_IP>:/tmp/patch_ble_server.py
ssh root@<SPEAKER_IP> '/userdata/runtime/usr/bin/python3.9 /tmp/patch_ble_server.py /userdata/runtime/usr/lib/python3.9/site-packages/musegadget/ble_server.py; rm -f /tmp/patch_ble_server.py'
```

（若设备已经在跑 `muse_voice.py` 且内存很紧，**不要**在设备上再跑 Python 补丁脚本——在电脑端改好后用 `scp` 重新覆盖 `/userdata/runtime/usr/lib/python3.9/site-packages/musegadget/ble_server.py` 即可。）

**关键顺序**：必须**先重启 bluetoothd**（让 `next_handle` 复位到 `0x0015`），**再**启动 `pair`。如果 bluetoothd 没重启就在旧 db 上重新注册，handle 只会继续往后涨（例如 pad 变 `0x001b`、真实服务变 `0x0021`），垫片就失效了。

> 只有你在重配对时真的遇到 `Invalid Handle` 才需要这个垫片；它本身不会影响正常功能。

---

## 3.4 一键脚本：重启补丁版蓝牙 + 打开 20 分钟配对窗口

设备上准备好这些文件（见 `device/README.md` 的路径映射）：

```text
/userdata/musegadget/bluetoothd-patched
/userdata/musegadget/bluetooth-main.conf
/userdata/musegadget/pair.sh
/userdata/musegadget/pair_with_bluetoothd_patch.sh
```

然后：

```sh
sh /userdata/musegadget/pair_with_bluetoothd_patch.sh 1200
```

脚本内容（源码见 `device/tools/pair_with_bluetoothd_patch.sh`）：

1. 停掉任何 `python3.9 -m musegadget` 进程并等它退出；
2. 杀掉原厂 `bluetoothd`；
3. 用 `bluetoothd-patched -n -f /userdata/musegadget/bluetooth-main.conf` 启动补丁版；
4. 设置 alias、`discoverable on`；
5. 调用 `pair.sh 1200` 打开 20 分钟配对窗口（`musegadget pair --timeout 1200`）。

看到日志尾部出现 `advertising as MuseGadgetXXXXXX` 就说明广播已经打开（`XXXXXX` 是你的身份，见 2.4 的 `info` 输出）。

---

## 3.5 手机 Muse App 操作

前置：手机已安装 Muse App 并登录同一账号；在 App 里打开：

```text
设置 → 设备 → 开发者模式 → 允许社区设备（Allow community devices）
```

然后开始配对（不同 App 版本按钮文案可能略有差异）：

1. 打开 `设置 → 设备`，点右上角 **添加设备**；
2. 扫描到你的 `MuseGadgetXXXXXX`，点 **连接**；
3. 弹出「连接 …？按下设备按钮即可确认」一类的确认页，点 **继续**；
4. 如果出现“未经 Meta 验证的社区设备 / 开发者模式已开启”的警告，选择 **仍然继续**；
5. 提示选择 Wi-Fi 时，选你当前的 2.4 GHz 网络（音箱本身已经在线；`provision_v2` 里的 Wi-Fi 字段在后面 `is_online()` 成立时会被丢弃，不需要它来联网）；
6. 等待设备完成配对。

> 如果 App 之前缓存过旧连接，卡在连接页，可以先杀掉 App 重开；**重新配对前务必重跑一次 3.4 的脚本**（它会重启 bluetoothd，让 handle 复位）。

---

## 3.6 验证配对成功

设备上：

```sh
tail -n 30 /userdata/musegadget/pair.log
```

期望末尾类似：

```text
RX pairing_client_hello → TX pairing_ready → pairing_encrypted → ...
pairing confirmed (app consent)
RX wifi_scan → TX wifi_scan_result
RX provision_v2 (encrypted)
TX status: wifi_connecting
TX status: wifi_connected
VM fetch: 1 VMs
TX status: auth_ok  →  setup complete
Paired.
```

以及凭据与身份文件：

```sh
ls -l /userdata/musegadget/pairing.json /userdata/musegadget/identity.json
```

`pairing.json` 约 1 KB、权限 600，内含 `access_token` —— **不要把内容贴到聊天或提交到仓库**。

**配对完成后先把补丁版蓝牙停掉**（可选）：

```sh
kill $(cat /var/run/bluetoothd.pid) 2>/dev/null
sh /userdata/musegadget/serve.sh        # 启动 musegadget 服务（仅控制/命令模式）
```

启动服务后日志出现以下内容即说明云端注册成功：

```text
accepting messages on /userdata/musegadget/musegadget.sock
Noise session established
sent link.register as gadget-xxxxxx
registered with the Muse
```

此时手机 Muse App `设置 → 设备` 应出现 `xiaozhi · 在线 · 社群`。

> 不要同时运行 `serve.sh`（`musegadget run`）和 `voice_start.sh`（`muse_voice.py`）：两者都会连云端并占内存，选一个即可。日常语音模式用 docs/06 的 `muse_voice.py`。`muse_voice.py` 自带 LinkSession，不需要另外跑 `musegadget run`。

---

## 3.7 常见失败对照

| 现象 | 可能原因 | 处理 |
|---|---|---|
| 手机扫不到 `MuseGadgetXXXXXX` | `pair` 没在跑 / 超时；蓝牙被原厂 `speaker_app` 关掉 | 看 `ps w`、`tail pair.log`、`bluetoothctl show`；重跑 3.4 脚本 |
| 一写入就断开，日志停在 `provision_v2` 附近 | 用的还是原厂 `bluetoothd` | 确认进程是 `/userdata/musegadget/bluetoothd-patched`，不是 `/usr/libexec/bluetooth/bluetoothd` |
| 写 CCCD `Invalid Handle` | 手机缓存 handle；pad 垫片没生效或 bluetoothd 没重启 | 确认 `ble_server.py` 已打 pad 补丁；重跑 3.4 脚本（重启 bluetoothd）后再配对 |
| `pair.log` 报 `Root CAs` 或退出码 78 | CA bundle 问题 | 回 docs/02 的 2.5 |
| 配对成功后想换账号/重新配对 | — | App 里解除关联（或 `musegadget unpair`），再重跑 3.4 |

下一步：[04 · Drop-in 命令与设备控制](04-Drop-in命令与设备控制.md)