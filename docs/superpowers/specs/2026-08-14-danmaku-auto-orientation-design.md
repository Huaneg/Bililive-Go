# 弹幕字幕竖屏自动适配（AutoOrientation）设计文档

> 日期：2026-08-14
> 状态：已批准

## 背景

弹幕录制配置中的"播放分辨率"（ASS 字幕画布尺寸）目前只有 1920x1080、1280x720、2560x1440、3840x2160 等横屏选项。抖音直播很多是竖屏（如 1080x1920），横屏画布导致字幕位置错乱。

## 目标

- 新增"自动适配竖屏"开关，默认开启
- 开启时：竖屏直播自动交换画布宽高（如 1920x1080 → 1080x1920），横屏不变
- **设定的分辨率值保持不变**，开关只决定是否根据视频方向交换宽高
- 关闭时：行为与现在完全一致

## 行为定义

录制启动后，弹幕录制器等待视频流探测结果（最多 8 秒）：

| 视频方向 | 结果 |
|---------|------|
| 横屏（宽 ≥ 高） | 使用设定的分辨率 |
| 竖屏（高 > 宽） | 交换宽高：`WxH` → `HxW` |
| 探测失败/超时/无结果 | 使用设定的分辨率（不交换） |
| 开关关闭 | 使用设定的分辨率（不交换） |

等待探测结果期间收到的弹幕/礼物/SC/上舰消息先缓冲在内存，ASS 创建后按接收时间顺序写入，**不丢失弹幕**。

## 配置层

`src/configs/config.go`：

- `DanmakuConfig` 新增字段：

```go
AutoOrientation *bool `yaml:"auto_orientation,omitempty" json:"auto_orientation,omitempty"` // 自动适配竖屏（默认 true）
```

- `defaultDanmakuConfig`：`AutoOrientation: BoolPtr(true)`
- `SetDefaultsWithPlatform`：`if d.AutoOrientation == nil { d.AutoOrientation = BoolPtr(true) }`
- `Validate` 无需改动（bool 类型）
- `config.docker.yml`：增加 `auto_orientation: true`

## 探测结果传递

`src/recorders/recorder.go`：

- `danmakuRecorderFactory` 签名增加参数：

```go
type danmakuRecorderFactory func(roomID, cookies, outputFile string, cfg configs.DanmakuConfig,
    logger *logrus.Entry, resolutionGetter func() (int, int, bool)) danmakuRecorder
```

- `startDanmakuRecorder` 内构造 getter：

```go
resolutionGetter := func() (int, int, bool) {
    info := r.actualStreamInfo.Load()
    if info == nil || info.Width <= 0 || info.Height <= 0 {
        return 0, 0, false
    }
    return info.Width, info.Height, true
}
```

- `r.actualStreamInfo` 已有 FLV 探测代理（OnProbed）与 HLS 异步探测 goroutine 写入（`recorder.go:470-566`），无需新增探测逻辑
- 三个平台（B站/抖音/斗鱼）调用处同步更新

## 弹幕录制器

`src/recorders/danmaku/base.go`：

- `baseRecorder` 新增字段：

```go
resolutionGetter func() (int, int, bool)
pendingEvents    []pendingEvent   // 等待 ASS 创建期间的缓冲
```

- `pendingEvent` 结构：类型（danmaku/gift/super_chat/guard）+ 原始参数（recvAt、username、content、color 等），按接收顺序追加
- 新增 `SetResolutionGetter(g func() (int, int, bool))` 供工厂注入
- 新增 `createAssWriterAsync(title string)`：
  - goroutine 内每 200ms 调用 `resolutionGetter`，直到返回可用结果或 8 秒超时
  - 若 `cfg.AutoOrientation` 为 true 且探测结果为竖屏（height > width）→ 用 `swapResolution` 交换画布
  - 调用 `NewAssWriter` 创建 ASS
  - 加锁写入 `assWriter`，将 `pendingEvents` 按顺序 flush（调用各 add 方法或直接写 writer）
- `addDanmaku` / `addGift` / `addSuperChat` / `addGuard`：`assWriter == nil` 时（等待期）将事件追加到 `pendingEvents`，不丢弃
- `stopBase`：若停止时 `assWriter == nil` 且存在缓冲事件，先用默认方向立即创建 ASS 再 flush，保证弹幕不丢；然后正常关闭

`src/recorders/danmaku/ass.go`：

- 新增辅助函数：

```go
// swapResolution 交换分辨率字符串的宽高："1920x1080" -> "1080x1920"
func swapResolution(res string) string
```

- 非法格式返回原值（保持现有 `parseResolution` 的容错风格）

三个平台录制器 `danmaku.go` / `douyin_recorder.go` / `douyu_recorder.go`：

- Start 中不再同步创建 ASS writer；在弹幕客户端连接成功后调用 `go r.createAssWriterAsync("X Danmaku")`
- 其余逻辑（running 标志、回调注册、Stop）不变

## 前端

`src/webapp/src/component/danmaku-config/index.tsx`：

- `DanmakuConfig` interface 增加 `auto_orientation: boolean`
- `DEFAULT_DANMAKU` 增加 `auto_orientation: true`
- "播放分辨率" Form.Item 旁新增：

```tsx
<Form.Item label="自动适配竖屏" name={['danmaku', 'auto_orientation']} valuePropName="checked">
  <Switch />
</Form.Item>
```

- 说明文案：竖屏直播（如抖音）时自动交换画布宽高，如 1920x1080 → 1080x1920

## 错误处理

- 探测超时/失败：不阻塞录制，使用设定分辨率（现有兜底）
- ASS 创建失败：记录日志，弹幕消息静默丢弃（与现状一致，不阻塞视频录制）
- 缓冲事件在停止时：若无法创建 ASS（IO 错误），记录日志后丢弃

## 测试

- `swapResolution` 单元测试：正常交换、非法格式、已竖屏格式
- `configs` 的 DanmakuConfig 默认值测试（如已有测试框架则补充）
- 编译验证：`make build-web dev`（前端有改动，按 AGENTS.md 要求）

## 部署

- 交叉编译 release 版（linux/amd64）→ base64 分块上传群晖 → `docker cp` 覆盖 `/usr/bin/bililive-go`（旧二进制备份为 `.bak-0815`）→ 重启容器 → 验证
- 配置无需迁移：`auto_orientation` 默认 true，由 `SetDefaultsWithPlatform` 兜底
- 验证方式：录制抖音竖屏房间，检查 ASS 文件头部 `PlayResX/PlayResY` 为 `1080x1920`（设定 1920x1080 + 竖屏）
