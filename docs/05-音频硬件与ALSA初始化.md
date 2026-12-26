# 05 · 音频硬件与 ALSA 混音器初始化

绕开原厂 `speaker_app` 之后，硬件不会自动帮你把麦克风增益、偏置、音箱开关配好。这一章记录这台 RK3308 小智音箱的**实测音频参数**和“冷启动没声音/录不到人声”的根因。文件位置：混音器初始化写在 `/oem/bin/speaker_app` 包装脚本（见 docs/07 和 `device/oem/speaker_app`），语音采集逻辑在 `muse_voice.py`。

---

## 5.1 ALSA 设备与 8 通道麦克风映射（实测）

声卡 0 是 RK3308 的 `vad-acodec-sound`（i2s_8ch_2 + acodec），8 通道采集 16 kHz / S16_LE：

```sh
arecord -D hw:0,0 -f S16_LE -c 8 -r 16000 -t wav -d 5 /tmp/mic8.wav
```

实测（播放已知提示音时录制、逐通道看峰值）：

| 通道 | 内容 | 实测说明 |
|---|---|---|
| ch0 | 真实麦克风 | 语音峰值约 26k～32k（S16 满幅 32767） |
| **ch1** | **真实麦克风（灵敏度最高）** | 后续唤醒/录音默认只用 ch1 |
| ch2 | 真实麦克风 | 可用，但比 ch1 低 |
| ch3 | 真实麦克风 | 最低 |
| ch4 | 空 / 未接（曾以为是 AEC 回采） | 只有个位数电平 |
| ch5～ch7 | 空 / 未接 | 只有个位数电平 |

> 关键结论：**这台机器没有可用的 AEC 参考回采**，ch0～ch3 共 4 颗真麦，ch4～ch7 是空的。4 麦高度共模（噪声相关系数 0.7–0.9），所以“多麦降噪”的理论收益有限（详见 docs/08）。

`muse_voice.py` 的采集命令（8 通道 16 kHz raw，每帧 40 ms = 640 采样 × 8 通道 × 2 字节 = 10 240 字节）：

```text
arecord -q -D hw:0,0 -f S16_LE -c 8 -r 16000 -t raw --period-time=40000 --buffer-time=200000
```

然后在用户态用 `extract_channel()` 把 ch1 抽出来直喂 16 kHz 唤醒引擎（零重采样）。若你想用 `plughw:0,0 -c 1` 单声道默认只取 ch0，效果通常比 ch1 差。

---

## 5.2 必须由 wrapper 完成的 ALSA 初始化

### 根因：绕过原厂 `speaker_app` 后，冷启动麦克风只有 2～7 RMS

原厂 `speaker_app.orig` 启动时会初始化 4 组 ADC（Group 0～3）。如果我们直接跑 `muse_voice.py`，只初始化 Group 0 的话：

- 冷启动后 ch1 空闲 RMS 仅 **2～7**，人声峰值也达不到 VAD 门限；
- 现象：说 “Hey Muse”/按按键能听到唤醒提示音，但等 6 秒后只听到“嘟”声（`no speech after wake`），不会发送语音。

把 wrapper 初始化补全为和原厂一致后，实测：

```text
mic warmup noise_rms=126.8 (ch=1)
mic idle rms=32 noise=47          # 恢复到正常电平（约 41～51 区间）
```

### 初始化参数（`device/oem/speaker_app` 中的命令）

| 控件（`amixer -c 0`） | 值 | 说明 |
|---|---|---|
| `Speaker` / `Headphone` | `on` | 打开功放/耳机通路 |
| `Main Mic Switch` | `1` | 主麦通路 |
| `ADC MICBIAS1` / `ADC MICBIAS2` | `on` | 麦克风偏置 |
| `ADC Main MICBIAS` | `1` | 主麦偏置 |
| `ADC ALC Group 0..3 Left/Right Volume` | `24 / 12 / 14 / 14` | 自动电平控制音量（与原厂一致） |
| `ADC MIC Group 0..3 Left/Right Gain` | `3 / 1 / 3 / 3` | 模拟增益，其中 Group 0 = 3（+20 dB），对应 ch0/ch1 那颗高灵敏麦 |
| `ADC MIC Group 0..3 Left/Right Switch` | `0` | `0` = Work（工作态） |
| `ADC Group 0..3 HPF Cut-off` | `1` | 打开高通，滤掉直流/低频噪声 |
| `DAC HPOUT Left/Right Volume` | `22` | 耳机/输出模拟音量（冷启动播报音量适中） |

随后通过 `speaker_post` 应用初始音量（默认 `{"level":70}`），把结果写入 `/tmp/muse_volume`。

> `amixer` 命令都带 `|| true`：如果某个控件在当前内核/驱动里不存在，不会让整个 wrapper 失败。不同固件若控件名不同，以 `amixer -c 0 controls` 实际列表为准。

---

## 5.3 输出通路、音量与 TTS 的坑

### 播放命令

- 唤醒提示音（“叮”）与结束音（“嘟”）：`muse_voice.py` 用 `wave` 在 `/tmp` 生成 24 kHz WAV，再用 `aplay -q -D default` 播放；
- 对话回复：Muse 云端 `stream_tts` 返回的是 **MP3**，直接管道给 `mpg123 -q -o alsa -a default -` 流式播放。

### 音量控制（纯 Muse 模式）

`speaker_post /api/v1/volume` 在 `speaker_app` 不在时的映射：

| 请求 `level` | 动作 |
|---|---|
| 0 | `Speaker Switch off`、`Master Playback Volume 0,0`、`DAC HPOUT 0` |
| 1..100 | `Speaker Switch on`、`Master Playback Volume = level*99/100`、`DAC HPOUT = 8 + level*20/100`（上限 30） |

注意：`Master Playback Volume` 由 ALSA 的 `softvol` 插件在**第一次通过 `default` 设备播放声音**时动态挂载（比如第一次唤醒提示音），刚启动就 `amixer` 查不到它属正常现象。

### 原厂 `speaker_app` 的两个音频限制（重要）

1. **`prompt` 通道只播 WAV，不解码 MP3**：实测原厂 WAV（开机音）和 `mpg123` 转码的 16k/48k WAV 在 `sources.prompt` 里是 `active: True, gain 0.85, level 768~6144`；而百度 TTS 返回的 MP3（无论改什么后缀）始终 `active: False, level 0`。所以原厂模式下要播 `speaker.announce`，要么配好 `tts_url` 并让它是 WAV（较难），要么干脆使用纯 Muse 语音模式（`mpg123` 播 MP3）。
2. **`/api/v1/announce` 依赖 `voice.tts_url`**，为空时返回 `400 Bad Request`，见 docs/04 的 4.5。

---

## 5.4 自检命令

```sh
# 设备上
amixer -c 0 controls | head -30
amixer -c 0 cget name='ADC MIC Group 0 Left Gain'
amixer -c 0 cget name='Master Playback Volume' 2>/dev/null || echo "softvol 尚未挂载（正常）"

# 录 3 秒 8 通道原始数据到 /tmp（tmpfs，不占 flash）
arecord -q -D hw:0,0 -f S16_LE -c 8 -r 16000 -t raw -d 3 /tmp/test8.raw
ls -l /tmp/test8.raw                       # 3s * 16000 * 8ch * 2B ≈ 768000 字节
rm -f /tmp/test8.raw

# 听扬声器（在设备上用 prompt 或 aplay 测试；播放前确保没有其他进程独占声卡）
```

如果 `amixer` 报 `Cannot open mixer device` 之类的错误，先确认 `speaker_app`/`muse_voice.py` 是否在跑、没有别的进程把声卡扯坏；设备无 `/dev/snd` 异常时可能需要重启音频相关进程。

下一步：[06 · 语音唤醒与对话](06-语音唤醒与对话.md)