# AGENTS.md — AI 作业指南

> 本文件是**本项目 AI 指示的唯一源文件**。任何 AI 协作规范变更都先改这里。
> 上游项目另有 `.agent/`、`.gemini/`、`.github/copilot-instructions.md` 等同步文件，那是上游维护的；**本项目以本文件为准**。

## 语言要求

**永远使用中文**交流，包括代码注释、文档、日志说明。与用户对话也用中文。

---

## 一、这个项目是什么

`bililive-go` 的**定制分支**，跑在用户的群晖 NAS（Docker）上做直播录制，主要用途是录制 B站 / 抖音直播。

相对上游，本项目有 **5 处定制修改**（详见 `Program_Overview.md`），**其中部分是对上游 bug 的修补**。改动容易被上游代码覆盖，修改相关文件时必须留意。

---

## 二、环境（Windows + Git Bash，自包含）

| 项 | 说明 |
|----|------|
| Go 工具链 | **`.tools/go/bin/go.exe`**（Go 1.25.2，已随包附带，**不要依赖系统 PATH 里的 go**） |
| 编译缓存 | `.build-cache/`（由 `scripts/build.sh` 自动创建，可随时删除） |
| Node/前端 | 前端依赖在 `src/webapp/node_modules`（已随包附带）；构建产物 `src/webapp/build` 也已附带 |
| 目标平台 | **linux/amd64**（群晖 DS918+，Intel Celeron J1900，**不支持 H.265 硬编**） |
| 部署目标 | 群晖 `192.168.31.31`，用户 `nas`，Docker 命令 `/usr/local/bin/docker` |

> ⚠️ 系统 `go` 可能不存在或版本不符。**所有 Go 命令都必须显式用 `.tools/go/bin/go.exe`**，或用封装好的 `scripts/build.sh`。

---

## 三、编译（必须验证）

### 推荐方式：一键脚本

```bash
./scripts/build.sh              # 交叉编译 linux/amd64 → dist/bililive-linux-amd64
./scripts/build.sh web          # 顺带重建前端（改了前端代码时必须）
```

### 手动方式

```bash
export PATH="$PWD/.tools/go/bin:$PATH"
export GOCACHE="$PWD/.build-cache"
export GOPROXY=https://goproxy.cn,direct

# 仅后端（常用）
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -tags release -o dist/bililive-linux-amd64 ./src/cmd/bililive

# 改了前端：必须先构建前端（release tag 需要 src/webapp/build 存在）
cd src/webapp && npx react-scripts build && cd ../..
```

### 编译验证铁律

1. **改完代码必须编译通过**，未验证不得声称完成。
2. `-tags release` 要求 `src/webapp/build` 存在；缺失会报 `pattern build: no matching files found`。
3. 前端类型坑：npm 依赖需 `@types/react@^18.3` + `@types/react-dom@^18.3`（否则 recharts/antd 类型冲突）；`yarn install` 会因 git SSH 依赖失败，**用 npm**。
4. 不要用 `go build ./...`（会连带编译测试/工具目标失败），只编 `./src/cmd/bililive`。

---

## 四、部署到群晖

```bash
./scripts/deploy.py             # 自动：base64 分块上传 → 替换容器内二进制 → 重启 → 验证
```

脚本做的事（**不要手工删掉容器**）：

1. 二进制 base64 分块（40KB/块）走 SSH 上传 —— 群晖 **SFTP 子系统不可用**，不能用 scp/sftp
2. 备份容器内旧二进制为 `/usr/bin/bililive-go.bak-<日期>`
3. `docker cp` 替换 `/usr/bin/bililive-go` + `chmod +x`
4. `docker restart bililive-go` → 检查 HTTP 200

**容器重建时必须保留的挂载**（漏了会导致功能异常）：

```
/volume1/docker/bililive/config.yml  → /etc/bililive-go/config.yml
/volume1/docker/bililive/Videos      → /srv/bililive
/volume2/WD 18T/录播                  → /volume2/WD 18T/录播      ← 移动归档目标，必须挂载
```

---

## 五、定制改动清单（改这些文件前先读 `Program_Overview.md`）

| 文件 | 改动 | 目的 |
|------|------|------|
| `src/pipeline/stages/move_to_dir.go` | 新增后处理阶段 | 录制完成后把视频+弹幕移动到指定目录 |
| `src/configs/config.go` | `OnRecordFinished` 加 `MoveToDirEnable` / `MoveToDirPath` | 配置字段 + 默认值 + 校验 |
| `src/pipeline/config.go` | `StageNameMoveToDir` 常量 + 阶段注册 + legacy 配置转换 | 接入后处理管道 |
| `src/pipeline/stages/register.go` | 注册 `move_to_dir` 阶段 | 同上 |
| `src/servers/handler.go` | ①保存/解析新配置 ②`getPlatformStats` 返回 `stream_preference` | 配置生效 + 前端回显 |
| `src/webapp/src/component/config-info/index.tsx` | 设置界面加开关/路径输入 | 可视化配置 |
| `src/recorders/recorder.go` | `ParseLiveStream` 报错时若录制文件存在则继续后处理 | **修上游 bug**：主动停止时 ffmpeg 返回 `signal: killed`，导致转 MP4 / 移动被跳过 |
| `src/live/bilibili/bilibili.go` | ①`userApiUrl` 请求补 Cookie ②默认 qn=25000 | **修上游 bug**：主播信息接口漏带 Cookie 触发 412 风控 |
| `src/pkg/parser/ffmpeg/ffmpeg.go` | ①`scheduleProactiveRenew`：`expires` 到期前 60 秒主动续期 ②**移植上游 f722eef3**：`-headers` 前置到 `-i` 之前并合并为单个（Cookie 才能真正发出） | 避免 1 小时 403 断流；修复"CFFmpeg 拿不到 Cookie 导致 B站降画质" |
| `src/cmd/bililive/cookie_monitor.go` | 新增：每 6 小时检测 B站 Cookie 有效性 | Cookie 失效时日志告警，避免静默降画质 |
| `src/pipeline/stages/convert_mp4.go` | **移植上游 78a80045**：`+genpts+discardcorrupt`、扩大探测、显式 `-map`、`-copytb 1`、`-avoid_negative_ts make_zero`；stderr 排空但限存 16KiB | 修复直播录制坏包/缺 PTS/断网空档导致的转 MP4 失败与时间轴错乱 |
| `src/pkg/hlsproxy/proxy.go` | **移植上游 b615ca67**：`ReadTimeout` → `ReadHeaderTimeout` | Go 的 ReadTimeout 会掐断 ffmpeg 复用的 keep-alive 连接（HLS 轮询间隔几十秒），导致 `-10053` 中断 |
| `src/configs/config.go` + `src/servers/handler.go` | **移植上游 1a629df6**：`GetLiveRoomByUrl` 改为只读线性扫描兜底；去掉对共享快照调用 `RefreshLiveRoomIndexCache` | 消除 `concurrent map read and map write` 的 **fatal 崩溃**（多直播间并发时进程直接退出） |
| `src/recorders/danmaku/raw.go` + `base.go` | **新增**：弹幕原始记录 `<视频名>.danmaku.jsonl`（JSONL，每行一条，保留 msgType/时间戳/发送人/内容/颜色/平台字段），配置 `danmaku.save_raw`（默认 true） | 现在只存渲染后的 .ass 会丢失原始信息，无法转 B站 XML 或做分析 |
| `src/pipeline/stages/move_to_dir.go` | 伴侣文件列表加入 `.danmaku.jsonl`（原只移动 `.ass`） | 归档时原始弹幕跟着走 |
| `scripts/danmaku2xml.py` | **新增工具**：`.danmaku.jsonl` → B站标准弹幕 XML | 需要 XML 格式（弹弹play/PotPlayer）时手动转换 |
| `scripts/danmaku_to_ass.py` + `scripts/ass_emoji.py` | **新增工具**：`.danmaku.jsonl` → 抖音式底部堆叠 ASS，并把 emoji 拆成 COLR 矢量图层做成**彩色** | libass 不支持彩色字体，只能走 `\p1` 矢量绘图这条唯一可行的路（原理见 `ass_emoji.py`） |
| `scripts/burn_danmaku.py` + `scripts/danmaku_layer.py` + `烧录弹幕.bat` | **一体化烧录**（推荐日常用这个）：选 MP4 → 自动配 `.danmaku.jsonl` → Pillow 渲染 2fps 透明图层 → ffmpeg overlay + NVENC。**全程不产生 ASS** | libass 逐帧烧字幕单线程只有 103fps；预渲染成 2fps 图层后 overlay 实测 277fps（纯转码上限 299），且彩色 emoji、圆角背景条都白送 |
| `extension/` | **新增浏览器扩展**（MV3）：访问 B站时自动读 Cookie → 校验 nav → PATCH 推送到本程序 | 解决 B站 Cookie 频繁被提前作废、手动复制麻烦的问题 |
| `scripts/sync_bili_cookie.py` | **备用方案**：Playwright 独立 profile 同步 Cookie（扩展不可用时用） | 兜底 |
| `extension/` | **新增浏览器扩展**（MV3）：访问 B站时自动读 Cookie → 推送（详见 README） | 解决 Cookie 频繁失效 |
| `src/recorders/recorder.go` | **新增源流优先**：`isSourceStreamURL()` + `selectPreferredStream` 对源流加 +200 权重（高于 qn 匹配 +100） | 源流用哪个 codec 取决于主播推流编码，硬绑 `codec=h265` 在 H.264 主播处会掉到转码流（实测码率少一半） |
| `src/servers/handler.go` | **新增**：`applyConfigUpdates` 支持 `cookies` 字段 PATCH（之前完全没处理，推送被静默忽略） | 供浏览器扩展/脚本自动同步 Cookie |
| `scripts/check_quality.py` | **新增排查工具**：读程序内 Cookie → 确认身份（是否大会员）→ 逐档位实测码率 → 标出源流/转码 | **画质变差时先用它定位，不要靠猜**（脚本头部写了判读要点） |

---

## 六、禁忌

- ❌ **不要删除** `.tools/`（Go 工具链）、`src/webapp/node_modules`、`src/webapp/build` —— 删了就得重下几百 MB
- ❌ **不要 `git commit` / `git push`**，除非用户明确要求
- ❌ **不要在用户没确认时执行破坏性操作**（删容器、清目录、批量改文件）
- ❌ **不要凭猜测下结论**：涉及"画质降级 / 录制异常 / Cookie"问题，**先看日志和 API 实测数据**再判断（历史上多次误判为 Cookie 问题）
- ❌ 不要用 `sudo` 之外的 `docker` 路径 —— 群晖必须 `/usr/local/bin/docker`

---

## 七、排障速查

```bash
# 容器状态 / 日志
ssh nas@192.168.31.31   # 密码由用户提供，不落盘
echo '<密码>' | sudo -S /usr/local/bin/docker ps --filter name=bililive-go
echo '<密码>' | sudo -S /usr/local/bin/docker logs --tail 80 bililive-go

# 日志文件（宿主机）
/volume1/docker/bililive/Videos/bililive-go-YYYY-MM-DD.log

# 录制目录 / 归档目录
/volume1/docker/bililive/Videos/<平台>/<主播>/
/volume2/WD 18T/录播/<平台>/<主播>/

# 配置
/volume1/docker/bililive/config.yml          # 当前生效
/volume1/docker/bililive/config.yml.bak-*    # 历史备份
```

**常见问题定位**：

| 现象 | 先查什么 |
|------|---------|
| 录完没转 MP4 / 没移动 | 日志里 `Record End` 后是否有 `pipeline task enqueued`；有无 `signal: killed` |
| B站画质只有 720P | ①`[B站Cookie检测]` 日志是否报失效 ②直接请求 `getRoomPlayInfo` 看 `current_qn`/`base_url` 后缀（`minihevc`/`_2500`=低画质，无后缀=源流） |
| 约 1 小时断流 | 流地址 `expires` 到期，属正常；`scheduleProactiveRenew` 应提前 60 秒续期，查日志有无"流地址即将过期" |
| 移动后文件"消失" | 检查目标目录是否挂载进容器（见上）；容器内路径未挂载 = 文件进了容器内部 |
