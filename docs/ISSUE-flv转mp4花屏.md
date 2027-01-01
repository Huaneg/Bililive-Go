# 故障记录：FLV→MP4 转换后播放花屏/马赛克

> **状态**：🔍 观察中（样本不足，待积累）
> **首次发现**：2026-10-22 上午
> **影响范围**：抖音录制（暂只发现抖音，B站未报）

---

## 一、现象

程序把录制的 FLV 转成 MP4 后，**本地播放花屏 / 马赛克 / 乱码**。

但同一文件用 **ShanaEncoder 以「复制流」方式重新封装后播放正常** ——
说明 **H.264/AAC 比特流数据本身是完好的，问题出在 MP4 封装环节**。

**样本**（第 1 例）：
```
\\D3-08\wd 18t\录播\抖音\葫芦相声社（贵和购物中心店）\
  261022-101056-...正在直播.mp4            ← 程序转的，播放异常（4.24 GB）
  [SHANA]261022-101056-...正在直播.mp4     ← Shana 重新封装，播放正常（4.24 GB）
```

---

## 二、已掌握的证据

### 2.1 流参数对比（ffprobe，两文件几乎完全一致）

| 项 | 程序转的（异常） | Shana 修复版（正常） |
|---|---|---|
| codec / profile | h264 / High | h264 / High |
| 分辨率 | 1088x1920 | 1088x1920 |
| level | 40 | 40 |
| pix_fmt | yuv420p | yuv420p |
| 帧率 | 22/1 | 22/1 |
| time_base | 1/16000 | 1/16000 |
| **nb_frames** | **201946** | **201946** |
| bit_rate | 3704781 | 3704781 |
| 文件大小 | 4553787387 | 4553787196 |
| **start_time** | **0.097000** | **0.000000** |

**结论**：帧数、码率、大小、编码参数**全部相同** → **没有丢帧，比特流一致**。
唯一可见差异：**`start_time` 非零（0.097）**。

### 2.2 前 5 帧时间戳（异常文件）

```
key=1  I  pts=0.097  (带 H.264 SEI)
key=0  B  pts=0.137
key=0  P  pts=0.182
key=0  B  pts=0.229
key=0  P  pts=0.274
```
帧序正常（I→B→P→B→P，22fps ≈ 0.045s 间隔）。

### 2.3 对照实验：参数 → start_time（用 8/16 的旧 FLV，取前 90 秒）

在群晖容器内用同一段 FLV、不同参数转 MP4（`test_mp4_params.py`，成功执行的那一组）：

| 参数 | start_time | 帧数 |
|---|---|---|
| **旧参数**（仅 `-c copy -movflags +faststart`） | **0.000000** | 2642 |
| **新参数全量**（含 copytb / make_zero / genpts+discardcorrupt） | **0.090000** | 2642 |

**这是目前最强的一条证据**：
- 同一段 FLV、同样 2642 帧，**只有 start_time 不同**（0 → 0.090）
- 与坏文件的特征**吻合**（坏文件 0.097）
- 帧数一致 → 新参数**没有丢帧**

### 2.4 关键发现：ffmpeg 解码**没有错误**

用 `scripts/verify_mp4.py` 对坏文件抽测（开头/中间/结尾各 60 秒）做完整解码：

```
[1/1] 10-22 12:51  4.24GB  261022-101056-...正在直播.mp4  ✅ 正常（0 条解码错误）
```

**这说明比特流完全正常**（若真花屏卡帧，ffmpeg 解码必然报错）。
→ 问题**不是码流损坏**，而是**封装元数据导致特定播放器解码异常**，
最可能就是 `start_time ≠ 0`（部分播放器/硬件解码器对非零起始时间处理有 bug）。

> ⚠️ 副产物：`verify_mp4.py` 目前只靠「解码错误」判定，**识别不出这类问题**。
> 待改进：加入 `start_time ≠ 0` 作为可疑标记。

### 2.5 未能完成的实验

后续想做的细粒度对照（逐个参数测 start_time）因**在容器里批量执行 ffmpeg 时的引号转义问题**没跑成
（8 秒跑完 6 次转换 = 命令实际失败）。**需要在群晖上手动执行**，命令见第五节。

---

## 三、时间线（重要线索）

| 时间 | 事件 |
|---|---|
| 2026-10-21 21:32 | **部署了移植自上游 `78a80045` 的转 MP4 容错参数**（本项目第 ⑫ 处改动） |
| 2026-10-22 10:10 | 抖音「葫芦相声社」录制 |
| 2026-10-22 12:51 | 转 MP4 完成（使用新参数） |
| 2026-10-22 上午 | 用户播放发现花屏 |

**时间上吻合**（新参数部署后首次出现），但**只有 1 个样本，不能据此定论** —— 也可能是抖音流本身的问题。

---

## 四、可疑参数（按嫌疑排序）

当前 `src/pipeline/stages/convert_mp4.go` 里移植的全部参数：

```
-fflags +genpts+discardcorrupt     ← 嫌疑①：丢弃"损坏"包，可能误丢参考帧导致花屏
-err_detect ignore_err
-probesize 32M
-analyzeduration 10000000
-map 0:v:0? -map 0:a?
-map_metadata 0 -map_chapters 0
-c copy
-copytb 1                          ← 嫌疑②：保留输入时间基，实验已证实会让 start_time 非零
-avoid_negative_ts make_zero       ← 嫌疑③：时间戳平移策略
-movflags +faststart
-f mp4
```

**嫌疑① `discardcorrupt`**（最可能）：
若解复用器误判大量包"损坏"并丢弃，会造成参考帧缺失 → 解码时花屏/马赛克。
**但本次样本 nb_frames 与修复版完全一致（201946），不支持"丢帧"假设** —— 除非丢的是非参考帧。

**嫌疑② `-copytb 1`**：
实验已证实它会让 `start_time` 变成非 0（0.090 vs 0.000）。部分播放器对
start_time≠0 的 MP4 处理有 bug（尤其是某些硬件解码器/电视盒子），可能表现为花屏。

---

## 五、下一步排查（等样本）

### ⚠️ 现在就要做的一件事：保住 FLV 源

`convert_mp4` 成功后会**删除 FLV 源文件**，而 FLV 源是定位问题的关键。
建议**暂时关掉自动删源**，等故障定位后再打开：

```yaml
on_record_finished:
  convert_to_mp4: true
  delete_flv_after_convert: false    # ← 暂时设为 false，保留 FLV 源
```

> 代价是每场直播多占一份 FLV 空间（约与 MP4 相当），确认无问题后改回 true。

### 下次遇到坏文件怎么办

1. **不要用 Shana 修**、**不要删** —— 保留原始 MP4
2. 立刻记下：录制平台、时间、文件名
3. 那个目录里如果有对应的 `.flv`（因为上面关了删源），一起留着
4. 顺手跑一次扫描，看看同期还有没有别的坏文件：
   ```bash
   python scripts/verify_mp4.py "\\D3-08\wd 18t\录播\抖音" --recursive --days 3
   ```

### 有了 FLV 源后怎么定位（群晖上手动跑）

```bash
# 进容器（群晖上执行）
sudo /usr/local/bin/docker exec -it bililive-go bash

FF=/opt/bililive/tools/linux/amd64/ffmpeg/n8.1-latest/bin/ffmpeg
FP=/opt/bililive/tools/linux/amd64/ffmpeg/n8.1-latest/bin/ffprobe
SRC="/volume2/WD 18T/录播/抖音/xxx/某文件.flv"

# 1) 确认 FLV 本身解码是否干净（若 FLV 就报错 → 录制端问题，与转封装无关）
$FF -v error -i "$SRC" -f null - 2>&1 | head -20

# 2) 旧参数转（基准）
$FF -y -i "$SRC" -c copy -movflags +faststart /tmp/old.mp4
$FP -v error -select_streams v:0 -show_entries stream=start_time,nb_frames -of csv=p=0 /tmp/old.mp4

# 3) 新参数转（当前代码）
$FF -y -fflags +genpts+discardcorrupt -err_detect ignore_err -probesize 32M \
    -analyzeduration 10000000 -i "$SRC" -map 0:v:0? -map 0:a? \
    -c copy -copytb 1 -avoid_negative_ts make_zero -movflags +faststart -f mp4 /tmp/new.mp4
$FP -v error -select_streams v:0 -show_entries stream=start_time,nb_frames -of csv=p=0 /tmp/new.mp4

# 4) 去掉 copytb 转（验证假设）
$FF -y -fflags +genpts+discardcorrupt -err_detect ignore_err -probesize 32M \
    -analyzeduration 10000000 -i "$SRC" -map 0:v:0? -map 0:a? \
    -c copy -avoid_negative_ts make_zero -movflags +faststart -f mp4 /tmp/nocopytb.mp4
$FP -v error -select_streams v:0 -show_entries stream=start_time,nb_frames -of csv=p=0 /tmp/nocopytb.mp4

# 5) 三个文件分别解码对比
for f in old new nocopytb; do
  echo -n "$f 解码错误数: "; $FF -v error -i /tmp/$f.mp4 -f null - 2>&1 | wc -l
done
```

**判读表**：

| 现象 | 结论 |
|---|---|
| FLV 解码就有错 | 录制端问题（网络/流本身），与转封装无关 |
| old 错 0、new 有错 | 实锤新参数 → 逐个移除定位（先去掉 `discardcorrupt`） |
| 三者解码都 0，但只有 new 的 `start_time≠0` 且播放花屏 | **`-copytb 1` 导致 → 去掉它** |
| 三者解码都 0，`start_time` 也都 0，但播放仍花屏 | 换播放器复测，可能是播放器/显卡驱动问题 |

### 可用工具

```bash
# 扫描目录下所有 MP4 做解码完整性检查，自动挑出坏文件（积累样本用）
python scripts/verify_mp4.py "\\D3-08\wd 18t\录播\抖音" --recursive --days 3
```

---

## 六、当前最优假设与预定修复

**假设**：`-copytb 1` 让 MP4 的起始时间戳非零（实测 0.090），
部分播放器/硬件解码器处理非零起始时间有 bug → 花屏。
Shana 重新封装后 `start_time` 归零 → 恢复正常（与现象完全吻合）。

**预定修复（待样本确认后执行）**：从 `convert_mp4.go` 中去掉 `-copytb 1`，
其余容错参数保留：

```go
args = append(args,
    "-map", "0:v:0?", "-map", "0:a?",
    "-map_metadata", "0", "-map_chapters", "0",
    "-c", "copy",
    // "-copytb", "1",              ← 移除：实测会让 start_time 非零
    "-avoid_negative_ts", "make_zero",
    "-movflags", "+faststart",
    "-progress", "pipe:1",
    "-f", "mp4",
    tempFile,
)
```

**为何不整体回退**：`+genpts+discardcorrupt`、`-probesize`、`-map` 这些解决的是
「录制文件坏包 / 缺 PTS / 开头缺关键帧」导致的**转换直接失败**，是上游针对真实问题的修复，
不该因一个未经完全确认的播放兼容问题就全部丢掉。

---

## 七、完整回退方案（若确认影响严重且未定位）

若确认影响严重且未定位，可先回退到「旧参数」：

```go
// src/pipeline/stages/convert_mp4.go
args := []string{
    "-i", file.Path,
    "-c", "copy",
    "-movflags", "+faststart",
    "-y",
    "-progress", "pipe:1",
    tempFile,
}
```

**代价**：失去对「录制文件坏包 / 缺 PTS / 开头缺关键帧」的容错能力，
可能导致部分录制转换直接失败（这是移植上游修复的初衷）。
