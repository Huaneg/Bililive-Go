# Bililive-go（自包含定制版）

多平台直播录制工具 —— **本项目是为群晖 NAS 长期挂机录制而定制的自包含版本**，开箱即可编译、推送。

- 上游项目：[bililive-go/bililive-go](https://github.com/bililive-go/bililive-go)（MIT License）· 上游原始说明见 [`README.upstream.md`](README.upstream.md)
- 运行平台：群晖 DS918+（DSM 7.2.2）/ Docker
- 主要用途：B站、抖音直播录制（含弹幕）

---

## ✨ 相对上游的定制功能

| 功能 | 说明 |
|------|------|
| **录制完成自动移动归档** | 录完 → 转 MP4 → 按 `平台/主播/文件名` 移动到指定目录（默认 `/volume2/WD 18T/录播`），同名 `.ass` 弹幕一并移动 |
| **修复：录完不转 MP4 / 不移动** | 上游在"主动停止录制"时误判为失败，跳过后处理，已修 |
| **修复：B站主播信息 412 风控** | 上游主播信息接口漏带 Cookie，已补 |
| **流地址到期前主动续期** | B站流地址约 1 小时过期，到期前 60 秒主动切换，避免 403 断流与降画质 |
| **Cookie 失效自动检测** | 每 6 小时校验 B站 Cookie，失效时日志告警，避免静默降画质 |
| **弹幕原始记录** | 除 `.ass` 外额外保存 `<视频名>.danmaku.jsonl`（JSON Lines，含时间戳/发送人/内容/颜色等原始字段），可用 `scripts/danmaku2xml.py` 转成 B站 XML |
| **移植上游 4 处修复** | FFmpeg `-headers` 位置（Cookie 真正发出）、转 MP4 容错、HLS keep-alive、配置并发崩溃 |

> 详细技术说明见 [`Program_Overview.md`](Program_Overview.md)；AI/开发作业规范见 [`AGENTS.md`](AGENTS.md)。

---

## 🚀 快速开始

### 环境要求

- Windows + Git Bash（本包已自带 Go 工具链与前端依赖，无需另装 Go/Node）
- 目标部署机：群晖（SSH 可达）

### 1. 编译

```bash
./scripts/build.sh              # 交叉编译 linux/amd64 → dist/bililive-linux-amd64
./scripts/build.sh web          # 改了前端代码时，同时重建前端产物
```

### 2. 部署到群晖

```bash
./scripts/deploy.py             # 上传 → 替换容器内二进制 → 重启 → 健康检查
```

### 3. 访问

浏览器打开 `http://<群晖IP>:8080`

---

## 📁 目录结构

```
Bililive-go/
├── AGENTS.md                 # AI 作业指南（编译验证铁律、部署约束、禁忌）
├── Program_Overview.md       # 程序架构、录制/后处理流程、定制改动详解
├── README.md                 # 本文件
├── README.upstream.md        # 上游原始 README（备查）
├── .tools/go/                # 自带 Go 1.25.2 工具链（勿删）
├── .build-cache/             # 编译缓存（可删，删后首次编译变慢）
├── dist/                     # 编译输出（bililive-linux-amd64）
├── scripts/
│   ├── build.sh              # 一键编译（自动设置 PATH/GOCACHE/GOPROXY）
│   └── deploy.py             # 一键部署到群晖
├── src/                      # Go 源码
│   ├── live/                 # 各平台适配（bilibili / douyin / douyu / huya …）
│   ├── recorders/            # 录制器状态机 + 弹幕录制
│   ├── pipeline/stages/      # 后处理阶段（含本项目新增 move_to_dir.go）
│   ├── pkg/parser/ffmpeg/    # ffmpeg 下载器（含主动续期）
│   ├── configs/              # 三级配置系统
│   ├── servers/              # HTTP API
│   ├── cmd/bililive/         # 主程序入口 + cookie_monitor.go
│   └── webapp/               # React 前端（build/ 已附带）
├── config.docker.yml         # Docker 部署用配置示例
└── Dockerfile / Dockerfile.custom
```

---

## ⚙️ 关键配置示例

```yaml
# 录制完成后：转 MP4 并移动到归档目录
on_record_finished:
  convert_to_mp4: true
  delete_flv_after_convert: true
  move_to_dir_enable: true
  move_to_dir_path: /volume2/WD 18T/录播

# 流偏好：优先原画真彩（B站源流挂 25000 档）+ HEVC + FLV
stream_preference:
  quality: 原画真彩
  attributes:
    codec: h265
    format_name: flv

# 平台 Cookie（B站建议配好，否则画质会被限制）
cookies:
  live.bilibili.com: "SESSDATA=xxx; bili_jct=xxx; DedeUserID=xxx;"
```

> 配置层级：**直播间级 > 平台级 > 全局**，后者被前者覆盖。
> Web 界面「设置 → 平台配置 / 直播间」可直接编辑。

---

## 🔧 群晖容器挂载（重建容器时必须保留）

```
/volume1/docker/bililive/config.yml  → /etc/bililive-go/config.yml
/volume1/docker/bililive/Videos      → /srv/bililive
/volume2/WD 18T/录播                  → /volume2/WD 18T/录播
```

> 归档目标目录**必须**挂载进容器，否则文件会被"移动"到容器内部而宿主机看不到。

---

## 📝 常用命令

```bash
# 查看容器状态
ssh nas@192.168.31.31 'echo <密码> | sudo -S /usr/local/bin/docker ps --filter name=bililive-go'

# 实时日志
ssh nas@192.168.31.31 'echo <密码> | sudo -S /usr/local/bin/docker logs -f --tail 50 bililive-go'

# 日志文件（宿主机）
/volume1/docker/bililive/Videos/bililive-go-YYYY-MM-DD.log
```

---

## ⚠️ 已知限制

- **B站高画质依赖有效 Cookie**：无有效 Cookie 时 B站只下发 720P 转码流（程序已加失效告警）
- **B站流地址约 1 小时过期**：程序会主动续期，但 B站仍可能在下发时降档，非程序可控
- **J1900 无 H.265 硬编**：弹幕烧录（`burn_subtitles`）走软件编码，非必要不建议开启
- **NAS 内存 3.7G**：避免多路高码率同时后处理

---

## 📄 License

继承上游 MIT License，见 [LICENSE](LICENSE)。
