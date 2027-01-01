# Program Overview — bililive-go 定制版程序概览

> 本文档说明程序**整体架构、运行机制与本项目的定制改动**。
> 上手/编译/部署请先看 `AGENTS.md`，快速开始见 `README.md`。

---

## 一、定位

多平台直播录制工具（Go 编写，单二进制 + 内嵌 Web 界面）。本仓库是**面向家用 NAS（群晖 Docker）长期挂机录制**的定制分支，主打：

- 录制 B站 / 抖音直播（含**弹幕**实时落盘为 `.ass`）
- 录制完成后**自动转 MP4 + 移动到归档目录**（本项目新增）
- 尽量保住高画质（原画/2K）、尽量避免断流（本项目修补）

**运行环境**：群晖 DS918+（Intel Celeron J1900 / 3.7G 内存 / DSM 7.2.2），Docker 容器 `bililive-go`。

---

## 二、架构总览

```
                    ┌──────────────────────────────────────┐
   Web 界面 (React)  │  src/webapp  → embed 进二进制          │
                    └──────────────┬───────────────────────┘
                                   │ HTTP :8080 (src/servers)
                    ┌──────────────┴───────────────────────┐
                    │            instance（全局实例）          │
                    │  Lives / Cache / RecorderManager /     │
                    │  ListenerManager / PipelineManager     │
                    └──────┬──────────────┬────────────────┘
                           │              │
              ┌────────────┴───┐   ┌──────┴─────────────┐
              │ src/listeners  │   │ src/recorders      │
              │ 轮询直播间状态   │──▶│ 拉流 + 弹幕录制      │
              └────────┬───────┘   └──────┬─────────────┘
                       │                  │ 录制结束
              ┌────────┴───────┐   ┌──────┴─────────────┐
              │ src/live       │   │ src/pipeline       │
              │ 各平台 API 适配  │   │ 后处理管道（阶段式）    │
              └────────────────┘   └──────┬─────────────┘
                                          │
                             ┌────────────┴─────────────┐
                             │ fix_flv → convert_mp4 →  │
                             │ move_to_dir → (可选其它)   │
                             └──────────────────────────┘
```

### 主要模块

| 目录 | 职责 |
|------|------|
| `src/live/` | 平台适配层：每个平台一个子包（bilibili、douyin、douyu、huya…），负责房间信息、流地址解析 |
| `src/recorders/` | 录制器：`recorder.go` 是核心状态机（轮询→开录→录制→结束处理），`danmaku/` 是各平台弹幕客户端 |
| `src/pkg/parser/` | 流下载器：`ffmpeg/`（默认）、`native/flv/`、`bililive_recorder/`（B站录播姬） |
| `src/pipeline/` | 后处理管道：`stages/` 下每个文件是一个阶段（修 FLV、转 MP4、移动、烧字幕、封面、上传、自定义命令） |
| `src/configs/` | 配置系统：全局 / 平台级 / 直播间级**三级覆盖** |
| `src/servers/` | HTTP API + Web 界面静态资源 |
| `src/webapp/` | React 前端源码（`build/` 产物会被 embed 进二进制） |
| `src/notify/` | 通知推送（Telegram、Bark、ntfy、WxPusher 等） |
| `src/tools/` | 内置工具管理（ffmpeg / node / dotnet / bililive-recorder 等自动下载） |

---

## 三、录制与后处理流程

### 1. 录制阶段

1. `listeners` 按 `interval` 轮询每个直播间是否开播
2. 开播 → 创建 `recorder` → 拿流地址 → 启动下载器（默认 ffmpeg）写文件
3. 弹幕录制并行启动，实时写入同名 `.ass`（B站/抖音/斗鱼支持）
4. 录制中每 N 秒更新状态、可随时被 `Stop()` 优雅停止

**B站必须注意的两点**（本项目已处理，见第五节）：
- 流地址带 `expires` 签名（约 1 小时），过期后 CDN 返回 403
- 高画质（原画/2K）需要**有效 Cookie**（含大会员），否则 B站只下发 720P 转码流

### 2. 后处理管道（on_record_finished）

录制结束后按配置的阶段顺序执行：

| 阶段 | 作用 | 本项目状态 |
|------|------|-----------|
| `fix_flv` | 修复 FLV 时间戳/坏帧 | 默认关闭 |
| `convert_mp4` | FLV/TS → MP4（**`-c copy` 流复制，不重编码，几乎不占内存**） | 开启 |
| `move_to_dir` | **移动到归档目录（本项目新增）**，保持 `平台/主播/文件名` 结构，`.ass` 一并移动 | 开启 |
| `burn_subtitles` | 弹幕烧进画面（需重新编码，J1900 软编较慢） | 关闭 |
| `extract_cover` / `cloud_upload` / `custom_command` | 封面、云上传、自定义命令 | 关闭 |

> `convert_mp4` 与 `move_to_dir` 组合即：录完 → 转 MP4 → 删 FLV → MP4+ASS 移到 `/volume2/WD 18T/录播/...`

---

## 四、配置体系（三级覆盖）

优先级：**直播间级 > 平台级 > 全局**

```yaml
# 全局
stream_preference:        # 流偏好（画质/属性筛选）
  quality: 原画真彩
  attributes:
    codec: h265
    format_name: flv
on_record_finished:       # 后处理
  convert_to_mp4: true
  move_to_dir_enable: true
  move_to_dir_path: /volume2/WD 18T/录播
cookies:                  # 平台 Cookie（按域名存）
  live.bilibili.com: "SESSDATA=...; bili_jct=...;"
  live.douyin.com: "..."
platform_configs:         # 平台级
  bilibili:
    interval: 30
room_configs:             # 直播间级
  "https://live.bilibili.com/xxxx":
    stream_preference: { quality: 原画真彩 }
```

**B站画质档位（qn）对照**：

| qn | 名称 | 说明 |
|----|------|------|
| 30000 | 杜比 | 需大会员 |
| **25000** | **原画真彩** | **源流挂此档**，程序默认请求值 |
| 20000 / 15000 | 4K / 2K | 需大会员 |
| 10000 | 原画 | 老档位；HEVC 在此档会拿到转码流 |
| 400 / 250 / 150 / 80 | 蓝光 / 超清 / 高清 / 流畅 | 1080P / 720P 等 |

> ⚠️ B站流 URL 后缀含义：**无后缀 = 源流（高画质）**；`_2500`、`minihevc` = 低画质转码流。

---

## 五、本项目的 5 处定制改动

### ① 录制完成自动移动文件（核心功能）

- **新增** `src/pipeline/stages/move_to_dir.go`
- 接入：`configs/config.go`（字段）、`pipeline/config.go`（阶段+legacy 转换）、`stages/register.go`（注册）、`servers/handler.go`（配置读写）、前端 `config-info/index.tsx`
- 行为：保持原目录结构移动视频；同名 `.ass` 弹幕一起移动；跨卷自动降级为"复制+删除"

### ② 修：录制结束后处理被跳过（上游 bug）

- **文件**：`src/recorders/recorder.go`
- **问题**：主动停止录制（下播/手动停）时 ffmpeg 返回 `signal: killed`，上游代码把任何解析错误都当"录制失败"直接 `return`，**跳过转 MP4 和移动**
- **修法**：报错时先检查录制文件是否存在且非空，存在则继续走后续阶段

### ③ 修：B站主播信息接口 412 风控（上游 bug）

- **文件**：`src/live/bilibili/bilibili.go`
- **问题**：`userApiUrl`（get_anchor_in_room）请求**漏带 Cookie**，无登录态高频请求被 B站风控返回 `412`
- **修法**：补 `requests.Cookies(cookieKVs)`；并修正默认 `qn=25000` 注释说明

### ④ 新增：流地址到期前主动续期

- **文件**：`src/pkg/parser/ffmpeg/ffmpeg.go`（`parseExpires` / `scheduleProactiveRenew`）
- **问题**：B站流地址 `expires` 约 1 小时，到期后 403 硬断流；被动重连时可能拿到降级流（HLS prohevc 720P）
- **修法**：解析 URL 的 `expires`，**到期前 60 秒主动优雅停止 ffmpeg**，让 recorder 重连并按流偏好重新取源流

### ⑤ 新增：B站 Cookie 失效自动检测

- **文件**：`src/cmd/bililive/cookie_monitor.go`
- **问题**：Cookie 被 B站提前作废（改密、他处登录、风控）后，程序静默降级画质，用户无从察觉
- **修法**：启动时 + 每 6 小时调 `nav` 接口校验；有效打 info，失效打 **error 告警**提示更新 Cookie

### ⑥ 移植上游：FFmpeg 请求头位置修复（关键）

- **文件**：`src/pkg/parser/ffmpeg/ffmpeg.go`、新增 `buildExtraHeaders`
- **上游 commit**：`f722eef3`（2026-09-25）
- **问题**：`-headers` 原先被追加在 `-i` 之后，FFmpeg 把输入文件之后的选项当"输出选项"**静默丢弃**
  → 服务端只收到 `-user_agent` / `-referer`，**收不到 Cookie**，带登录态取流形同不存在
  → B站把拉流请求当游客，只下发低画质转码流（720P）
- **修法**：`-user_agent` / `-referer` / `-headers` 全部前置到 `-i` 之前；
  多个头合并成**单个** `-headers`（`\r\n` 分隔）——该选项是整体赋值型，传多次只保留最后一个

### ⑦ 移植上游：转 MP4 容错能力

- **文件**：`src/pipeline/stages/convert_mp4.go`（新增 `getMp4InputArgs` / `drainLimited`）
- **上游 commit**：`78a80045` + `f499f35d`（2026-10-06）
- **问题**：直播录制文件常有**损坏包、缺失 PTS、开头缺关键帧、断网空档**，
  原参数只有 `-i ... -c copy`，转换容易失败（`corrupt input packet`）或时间轴错乱
- **修法**：
  - 输入侧：`-fflags +genpts+discardcorrupt`、`-err_detect ignore_err`、`-probesize 32M`、`-analyzeduration 10000000`
  - 输出侧：显式 `-map 0:v:0?` / `-map 0:a?`（避免字幕/数据流导致封装失败）、
    `-copytb 1`（保留时间基）、`-avoid_negative_ts make_zero`（保留音视频偏移与断网空档）、`-f mp4`
  - stderr：**持续排空**管道防 ffmpeg 挂起，但只保留前 16 KiB（坏包警告可达数 MB）

### ⑧ 移植上游：HLS 代理 keep-alive 被掐断

- **文件**：`src/pkg/hlsproxy/proxy.go`
- **上游 commit**：`b615ca67`（2026-09-25）
- **问题**：Go 的 `ReadTimeout` 同时是 keep-alive 空闲上限，而 ffmpeg 的 HLS demuxer
  复用同一连接轮询播放列表（间隔可空闲几十秒）→ 连接被服务端关闭 →
  `WSAECONNABORTED` / ffmpeg `Error number -10053` → 录制中断
- **修法**：改用 `ReadHeaderTimeout`，写超时留空

### ⑨ 移植上游：配置快照并发 fatal 崩溃

- **文件**：`src/configs/config.go`、`src/servers/handler.go`
- **上游 commit**：`1a629df6`（2026-09-03）
- **问题**：`GetLiveRoomByUrl` 在索引未命中时会 `RefreshLiveRoomIndexCache()` **写共享快照的 map**；
  该函数被列表接口、录制、监听等大量 goroutine 高频并发调用 →
  `concurrent map read and map write` → **Go fatal error，整个进程直接退出**
  （表现为"开始录制后一段时间莫名崩溃"）
- **修法**：改为**只读**线性扫描兜底；删除 `putConfig` / `putRawConfig` 里对共享快照的刷新调用

### ⑩ 新增：弹幕原始记录（.danmaku.jsonl）

- **文件**：`src/recorders/danmaku/raw.go`（新增）、`base.go`（四处 addXxx 集成 + ensureRawWriter + stopBase 收尾）
- **配置**：`danmaku.save_raw`（`*bool`，**默认 true**），前端「弹幕配置 → 保留弹幕原始记录」开关
- **问题**：原先弹幕只落盘为渲染用的 `.ass`，**原始信息全部丢失**（消息类型、精确时间戳、发送人、
  颜色、礼物数量/金额、平台字段），无法事后转成 B站 XML、重新生成字幕或做数据分析
- **实现**：
  - 与 `.ass` 同名输出 `<视频名>.danmaku.jsonl`，**JSON Lines**，每行一条：
    ```json
    {"seq":1,"kind":"danmaku","ts":1.234,"recv_at":"2026-10-21T17:54:58.123+08:00",
     "user":"某人","text":"弹幕内容","color":16777215}
    ```
  - `ts` = 相对开录的秒数（视频时间轴），`recv_at` = 墙钟时间
  - `kind` 覆盖 `danmaku` / `gift` / `super_chat` / `guard`
  - **与 ASS 解耦**：ASS 要等分辨率探测才能建，原始记录**立即创建**，探测期间的消息也不会丢
  - 每 32 条刷盘一次，异常退出最多丢 31 条；停止时统一 Close 刷盘
  - 平台无关：B站 / 抖音 / 斗鱼共用同一格式
- **归档**：`move_to_dir` 的伴侣文件列表已加入 `.danmaku.jsonl`，与 `.ass` 一起移动到归档目录
- **格式转换**：`scripts/danmaku2xml.py` 可把 JSONL 转成 **B站标准弹幕 XML**
  （`<d p="时间,模式,字号,颜色,时间戳,池,用户hash,ID,重量">文本</d>`，特殊字符自动转义，
  跳过礼物/SC 等非弹幕类型），供弹弹play / PotPlayer 等直接加载

### ⑪ 新增：浏览器扩展自动同步 B站 Cookie（`extension/`）

- **背景**：B站会**提前作废** Cookie（改密、他处登录、风控），SESSDATA 里写的"6 个月有效期"不可靠；
  一旦失效，B站把 ffmpeg 拉流当游客 → 只给 720P。手动复制 Cookie 很烦。
- **方案对比**（实测）：
  | 方案 | 结果 |
  |---|---|
  | 直接读 Chrome/Edge 的 Cookies SQLite | ❌ 浏览器运行时**独占锁**（`WinError 32`），`immutable=1` 也打不开 |
  | Playwright 独立 profile | ✅ 可行（已保留为备用 `scripts/sync_bili_cookie.py`），但要额外养一个浏览器 profile |
  | **浏览器扩展（采用）** | ✅ `chrome.cookies` API 直接读现有登录态，零解密、零额外浏览器 |
- **实现**（MV3，`extension/manifest.json`）：
  - 权限：`cookies` / `tabs` / `storage` / `alarms`；host：`*://*.bilibili.com/*` + `http://*/*`
  - **触发**：①打开 B站页面 ②SESSDATA/bili_jct/DedeUserID 变化 ③浏览器启动 ④每 6 小时兜底 ⑤手动
  - **流程**：`chrome.cookies.getAll({domain:'bilibili.com'})` → 白名单字段拼装 →
    调 B站 `nav` 校验登录 → `PATCH /api/config` 推送到本程序
  - **只推白名单字段**并跳过含引号的脏字段（`bmg_af_sc={"..."}`），避免 Go 的 `http.Cookie` 解析丢弃
  - **节流**：默认 3 分钟内不重复推送
  - popup 显示：Cookie 字段数、SESSDATA 是否存在、编码有效期、登录昵称/大会员、上次同步时间与触发原因

### ⑫ 新增：源流优先选流（关键画质修复）

- **文件**：`src/recorders/recorder.go`（`isSourceStreamURL` + `selectPreferredStream` 加权）
- **背景（2026-10-21 实测数据）**：

  | 房间 | 主播编码 | qn=25000 时各路表现 | 码率 |
  |---|---|---|---|
  | 大肉嘎 | HEVC | **hevc = `we2ku.flv`（源流）** | **15680 kbps** |
  | 大肉嘎 | — | avc = `_bluray.flv`（转码） | 4195 kbps |
  | 1361615 | AVC | **avc = `zjvw.flv`（源流）** | **9829 kbps** |
  | 1361615 | — | hevc = `_prohevc.flv`（转码） | 5028 kbps |

- **问题**：源流挂在 `qn=25000`，但**源流走哪个 codec 取决于主播推流编码**。
  用户配置硬绑 `codec: h265` 时，遇到 H.264 主播只能拿到 `_prohevc` 转码流，**码率少一半**。
  另外实测：`qn=10000/15000/20000` 一律只给 `_bluray` 转码（约 2.4 Mbps），
  只有 ≥25000 才给源流（9~16 Mbps），差 3.9 倍。
- **修法**：不猜档位、不绑 codec，**直接按 URL 文件名识别源流**：
  - 无后缀（`live_xxx.flv` / `live_xxx.m3u8`）= 源流
  - 转码后缀：`_prohevc` / `_minihevc` / `_hevc` / `_2500` / `_4000` / `_1500` / `_bluray` / `_hd` / `_sd` / `_orig`
  - 源流在 `selectPreferredStream` 里 **+200 权重**（高于 qn 档位匹配的 +100）
  - **仅对 B站 CDN**（域名含 `bilivideo`）生效，其它平台行为不变

---

## 六、部署形态（群晖 Docker）

| 项 | 值 |
|----|-----|
| 镜像 | `bililive-go:custom`（基于 `chigusa/bililive-go:v0.8.0-rc.11` + COPY 自编译二进制） |
| 容器 | `bililive-go`，端口 `8080`，`--restart unless-stopped` |
| 挂载 | config.yml / `/srv/bililive`（录制中）/ `/volume2/WD 18T/录播`（归档） |
| 环境变量 | `PUID=0 PGID=0 HOME=/srv/bililive TZ=Asia/Shanghai` |
| 配置备份 | `/volume1/docker/bililive/config.yml.bak-<日期>` |
| 二进制备份 | 容器内 `/usr/bin/bililive-go.bak-<日期>` |

**只更新程序时**：`scripts/deploy.py`（替换容器内二进制 + 重启），**不需要重建镜像**。
**需要重建镜像时**：群晖访问 Docker Hub 受限，走 `Dockerfile.custom`（FROM 已有基础镜像 + COPY 二进制），本地 build 秒级完成。

---

## 七、已知限制

- **J1900 无 H.265 硬编**：`burn_subtitles`（烧弹幕）用软编会很慢，非必要不开。H.264 硬编可用（QSV）
- **内存 3.7G**：曾因 B站录播姬（dotnet）吃 2.5G 触发 OOM；当前 B站走 ffmpeg 路径，风险已降低，但仍避免多路高清同时后处理
- **B站 Cookie**：`SESSDATA` 自带约 6 个月有效期，但**可能被服务端提前作废**——本项目已加自动检测告警
- **B站流分配不由程序决定**：即使请求 `qn=25000`，B站也可能只下发 720P；程序能做的是"用有效 Cookie + 请求源流档 + 到期前续期"
