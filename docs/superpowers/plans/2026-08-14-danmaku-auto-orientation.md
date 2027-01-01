# 弹幕字幕竖屏自动适配实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为弹幕录制新增"自动适配竖屏"开关（默认开启），竖屏直播时自动交换 ASS 画布宽高。

**Architecture:** `DanmakuConfig` 新增 `auto_orientation *bool`；`recorder.go` 的弹幕录制器工厂通过 `resolutionGetter` 回调注入视频探测结果（`r.actualStreamInfo` 的宽高）；`baseRecorder` 异步等待探测结果后创建 ASS writer，等待期间弹幕内存缓冲；竖屏（高>宽）时用 `swapResolution` 交换 `cfg.Resolution` 的宽高。前端在弹幕配置表单加开关。

**Tech Stack:** Go 1.25、React/antd、configs 层级配置系统。

**参考文档：** `docs/superpowers/specs/2026-08-14-danmaku-auto-orientation-design.md`

---

### Task 1: 配置层新增 auto_orientation 字段

**Files:**
- Modify: `src/configs/config.go:79-114`（DanmakuConfig 结构体、defaultDanmakuConfig）
- Modify: `src/configs/config.go:146-209`（SetDefaultsWithPlatform）
- Modify: `config.docker.yml`

- [ ] **Step 1: DanmakuConfig 结构体加字段**

在 `src/configs/config.go` 的 `DanmakuConfig` 结构体（约 92 行，`ScPosition` 字段之后）添加：

```go
	ScPosition      string `yaml:"sc_position,omitempty" json:"sc_position"`           // SC位置: bottom-left, bottom-right, top-left, top-right
	AutoOrientation *bool  `yaml:"auto_orientation,omitempty" json:"auto_orientation,omitempty"` // 自动适配竖屏（默认 true）
```

- [ ] **Step 2: 默认值**

`defaultDanmakuConfig`（约 99-114 行）末尾添加：

```go
	ScPosition:      "bottom-left",
	AutoOrientation: BoolPtr(true),
```

- [ ] **Step 3: SetDefaultsWithPlatform 兜底**

在 `SetDefaultsWithPlatform`（`src/configs/config.go`，`d.Opacity` 兜底之后、B站专属字段之前）添加：

```go
	if d.AutoOrientation == nil {
		d.AutoOrientation = BoolPtr(true)
	}
```

- [ ] **Step 4: config.docker.yml**

`config.docker.yml` 的 `danmaku:` 段添加：

```yaml
    auto_orientation: true
```

- [ ] **Step 5: 编译验证**

Run: `go run build.go dev`（工作目录 `E:\Vibe Coding\Bililive-go`，`GOPROXY=https://goproxy.cn,direct`）
Expected: `EXIT=0`，`bin/bililive-windows-amd64.exe` 生成

- [ ] **Step 6: 提交**

```bash
git add src/configs/config.go config.docker.yml
git commit -m "feat(danmaku): add auto_orientation config field"
```

（项目非 git repo 时跳过 commit，见 AGENTS.md 禁止擅自提交，此步由用户决定）

---

### Task 2: ass.go 新增 swapResolution 辅助函数（TDD）

**Files:**
- Modify: `src/recorders/danmaku/ass.go:34-45`（parseResolution 附近）
- Create: `src/recorders/danmaku/ass_test.go`

- [ ] **Step 1: 写失败测试**

创建 `src/recorders/danmaku/ass_test.go`：

```go
package danmaku

import "testing"

func TestSwapResolution(t *testing.T) {
	cases := []struct {
		in, want string
	}{
		{"1920x1080", "1080x1920"},
		{"1080x1920", "1920x1080"},
		{"1280x720", "720x1280"},
		{"2560x1440", "1440x2560"},
		{"", ""},
		{"abc", "abc"},
		{"1920", "1920"},
	}
	for _, c := range cases {
		if got := swapResolution(c.in); got != c.want {
			t.Errorf("swapResolution(%q) = %q, want %q", c.in, got, c.want)
		}
	}
}
```

- [ ] **Step 2: 运行测试确认失败**

Run: `go test ./src/recorders/danmaku/ -run TestSwapResolution -v`
Expected: FAIL（`undefined: swapResolution`）

- [ ] **Step 3: 实现**

在 `src/recorders/danmaku/ass.go` 的 `parseResolution` 函数后面添加：

```go
// swapResolution 交换分辨率字符串的宽高："1920x1080" -> "1080x1920"
// 非法格式返回原值
func swapResolution(res string) string {
	x, y := parseResolution(res)
	// parseResolution 非法时返回 1920,1080，需要先判断原始格式是否合法
	if !strings.Contains(res, "x") {
		return res
	}
	return fmt.Sprintf("%dx%d", y, x)
}
```

注意：`strings` 与 `fmt` 已在 ass.go 的 import 中（第 5、3 行）。

- [ ] **Step 4: 运行测试确认通过**

Run: `go test ./src/recorders/danmaku/ -run TestSwapResolution -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/recorders/danmaku/ass.go src/recorders/danmaku/ass_test.go
git commit -m "feat(danmaku): add swapResolution helper"
```

---

### Task 3: baseRecorder 支持异步 ASS 创建与弹幕缓冲

**Files:**
- Modify: `src/recorders/danmaku/base.go`

- [ ] **Step 1: 新增 pendingEvent 结构与字段**

`src/recorders/danmaku/base.go` 中 `baseRecorder` 结构体（约 17-27 行）扩展：

```go
// pendingEvent 等待 ASS writer 创建期间缓冲的弹幕事件
type pendingEvent struct {
	kind     string // danmaku / gift / super_chat / guard
	recvAt   time.Time
	username string
	content  string
	color    int
	num      int
	price    int
	coinType string
}

// baseRecorder 提供三个平台弹幕录制器的公共字段和方法。
type baseRecorder struct {
	mu               sync.Mutex
	running          bool
	assWriter        *AssWriter
	outputFile       string
	cfg              configs.DanmakuConfig
	logger           *logrus.Entry
	startAt          time.Time
	broadcastCb      DanmakuBroadcastCallback
	resolutionGetter func() (int, int, bool)
	pendingEvents    []pendingEvent
	assCreating      bool
}
```

- [ ] **Step 2: 新增 SetResolutionGetter 与 createAssWriterAsync**

在 `base.go` 的 `SetBroadcastCallback` 之后添加：

```go
// SetResolutionGetter 设置视频流分辨率获取器（由 recorder 注入探测结果）
func (b *baseRecorder) SetResolutionGetter(g func() (int, int, bool)) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.resolutionGetter = g
}

// waitForResolution 等待探测结果，最多 waitMs 毫秒；返回 (宽, 高, 是否可用)
func (b *baseRecorder) waitForResolution(waitMs int) (int, int, bool) {
	deadline := time.Now().Add(time.Duration(waitMs) * time.Millisecond)
	for {
		b.mu.Lock()
		g := b.resolutionGetter
		b.mu.Unlock()
		if g != nil {
			if w, h, ok := g(); ok && w > 0 && h > 0 {
				return w, h, true
			}
		}
		if time.Now().After(deadline) {
			return 0, 0, false
		}
		time.Sleep(200 * time.Millisecond)
	}
}

// resolveAssResolution 根据探测结果决定实际使用的分辨率字符串：
// 开启 auto_orientation 且视频为竖屏（高>宽）时交换宽高。
func (b *baseRecorder) resolveAssResolution() string {
	res := b.cfg.Resolution
	if b.cfg.AutoOrientation != nil && *b.cfg.AutoOrientation {
		if w, h, ok := b.waitForResolution(8000); ok && h > w {
			b.logger.Infof("检测到竖屏视频 %dx%d，交换 ASS 画布: %s -> %s", w, h, res, swapResolution(res))
			return swapResolution(res)
		}
	}
	return res
}

// flushPendingEvents 将缓冲的事件按顺序写入 ASS writer
func (b *baseRecorder) flushPendingEvents(w *AssWriter) {
	for _, e := range b.pendingEvents {
		switch e.kind {
		case "danmaku":
			w.AddDanmaku(e.recvAt, e.username, e.content, e.color)
		case "gift":
			w.AddGift(e.recvAt, e.username, e.content, e.num, e.price, e.coinType)
		case "super_chat":
			w.AddSuperChat(e.recvAt, e.username, e.content, e.price)
		case "guard":
			w.AddGuard(e.recvAt, e.username, e.content, e.price)
		}
	}
	b.pendingEvents = nil
}

// createAssWriterAsync 异步创建 ASS writer（等待探测结果决定画布方向），
// 创建后写入缓冲的弹幕事件。
func (b *baseRecorder) createAssWriterAsync(title string) {
	b.mu.Lock()
	if b.assCreating || b.assWriter != nil {
		b.mu.Unlock()
		return
	}
	b.assCreating = true
	b.mu.Unlock()

	res := b.resolveAssResolution()

	b.mu.Lock()
	defer b.mu.Unlock()
	b.assCreating = false
	if b.assWriter != nil || !b.running {
		return
	}
	// 临时替换配置中的分辨率，让 NewAssWriter 按解析后的画布创建
	origRes := b.cfg.Resolution
	b.cfg.Resolution = res
	w, err := NewAssWriter(b.outputFile, b.startAt, b.cfg, title)
	b.cfg.Resolution = origRes
	if err != nil {
		b.logger.WithError(err).Error("创建 ASS writer 失败")
		return
	}
	b.assWriter = w
	b.flushPendingEvents(w)
	b.logger.Infof("ASS 字幕文件已创建: %s (画布 %s)", b.outputFile, res)
}
```

- [ ] **Step 3: 修改四个 add 方法支持缓冲**

`addDanmaku` / `addGift` / `addSuperChat` / `addGuard` 中，`b.assWriter == nil` 时不再直接 return，改为缓冲：

```go
func (b *baseRecorder) addDanmaku(recvAt time.Time, username, content string, color int) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.running {
		return
	}
	if b.assWriter == nil {
		b.pendingEvents = append(b.pendingEvents, pendingEvent{
			kind: "danmaku", recvAt: recvAt, username: username, content: content, color: color,
		})
		return
	}
	b.assWriter.AddDanmaku(recvAt, username, content, color)
	b.count++
	if b.broadcastCb != nil {
		b.broadcastCb("danmaku", username, content, map[string]interface{}{
			"color":     color,
			"timestamp": recvAt.Unix(),
		})
	}
}
```

同样改写其余三个：

```go
func (b *baseRecorder) addGift(recvAt time.Time, username, giftName string, num int, price int, coinType string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.running {
		return
	}
	if b.assWriter == nil {
		b.pendingEvents = append(b.pendingEvents, pendingEvent{
			kind: "gift", recvAt: recvAt, username: username, content: giftName, num: num, price: price, coinType: coinType,
		})
		return
	}
	b.assWriter.AddGift(recvAt, username, giftName, num, price, coinType)
	b.count++
	if b.broadcastCb != nil {
		b.broadcastCb("gift", username, giftName, map[string]interface{}{
			"gift_name": giftName, "num": num, "price": price, "coin_type": coinType, "timestamp": recvAt.Unix(),
		})
	}
}

func (b *baseRecorder) addSuperChat(recvAt time.Time, username, message string, price int) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.running {
		return
	}
	if b.assWriter == nil {
		b.pendingEvents = append(b.pendingEvents, pendingEvent{
			kind: "super_chat", recvAt: recvAt, username: username, content: message, price: price,
		})
		return
	}
	b.assWriter.AddSuperChat(recvAt, username, message, price)
	b.count++
	if b.broadcastCb != nil {
		b.broadcastCb("super_chat", username, message, map[string]interface{}{
			"price": price, "timestamp": recvAt.Unix(),
		})
	}
}

func (b *baseRecorder) addGuard(recvAt time.Time, username, giftName string, price int) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.running {
		return
	}
	if b.assWriter == nil {
		b.pendingEvents = append(b.pendingEvents, pendingEvent{
			kind: "guard", recvAt: recvAt, username: username, content: giftName, price: price,
		})
		return
	}
	b.assWriter.AddGuard(recvAt, username, giftName, price)
	b.count++
	if b.broadcastCb != nil {
		b.broadcastCb("guard", username, giftName, map[string]interface{}{
			"price": price, "timestamp": recvAt.Unix(),
		})
	}
}
```

- [ ] **Step 4: stopBase 支持缓冲 flush**

`stopBase`（`base.go:61-72`）改为：停止时若 `assWriter == nil` 且有缓冲事件，先用默认分辨率立即创建 ASS 再 flush：

```go
func (b *baseRecorder) stopBase() *AssWriter {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.running {
		return nil
	}
	b.running = false
	w := b.assWriter
	if w == nil && len(b.pendingEvents) > 0 {
		// 停止时仍在等待探测：用设定分辨率立即创建，保证弹幕不丢
		w, err := NewAssWriter(b.outputFile, b.startAt, b.cfg, "Danmaku")
		if err != nil {
			b.logger.WithError(err).Error("停止时创建 ASS writer 失败，缓冲的弹幕将被丢弃")
		} else {
			b.flushPendingEvents(w)
		}
	}
	b.assWriter = nil
	b.pendingEvents = nil
	return w
}
```

- [ ] **Step 5: 编译验证**

Run: `go run build.go dev`
Expected: `EXIT=0`

- [ ] **Step 6: 提交**

```bash
git add src/recorders/danmaku/base.go
git commit -m "feat(danmaku): async ASS creation with pending buffer"
```

---

### Task 4: recorder.go 工厂注入分辨率获取器

**Files:**
- Modify: `src/recorders/recorder.go:250-265`（danmakuRecorder 接口区域，仅工厂定义）
- Modify: `src/recorders/recorder.go:800-826`（startDanmakuRecorder）

- [ ] **Step 1: 修改工厂签名与调用**

`recorder.go:250-265` 的 `danmakuRecorder` 接口添加方法：

```go
type danmakuRecorder interface {
	Start(ctx context.Context) error
	Stop()
	OutputFile() string
	GetCount() int
	IsRunning() bool
	GetStatus() map[string]interface{}
	SetBroadcastCallback(cb danmaku.DanmakuBroadcastCallback)
	SetResolutionGetter(getter func() (int, int, bool))
}
```

（三个实现 `DanmakuRecorder` / `DouyinDanmakuRecorder` / `DouyuDanmakuRecorder` 内嵌 `baseRecorder`，自动获得该方法，无需单独实现。）

`recorder.go:801` 的工厂类型：

```go
type danmakuRecorderFactory func(roomID, cookies, outputFile string, cfg configs.DanmakuConfig, logger *logrus.Entry, resolutionGetter func() (int, int, bool)) danmakuRecorder
```

- [ ] **Step 2: startDanmakuRecorder 构造 getter 并传参**

`recorder.go:804` 的 `startDanmakuRecorder` 中，在 `cookies := extractCookiesString(r.Live)` 之后添加：

```go
	// 视频流探测结果获取器（FLV 探测代理 / HLS 异步探测写入 actualStreamInfo）
	resolutionGetter := func() (int, int, bool) {
		info := r.actualStreamInfo.Load()
		if info == nil || info.Width <= 0 || info.Height <= 0 {
			return 0, 0, false
		}
		return info.Width, info.Height, true
	}
```

- [ ] **Step 3: 更新三个平台的 factory 调用**

三个调用（`recorder.go:590-602`）的 lambda 增加 `resolutionGetter` 参数，并注入：

```go
		case "哔哩哔哩":
			r.startDanmakuRecorder(ctx, fileName, "哔哩哔哩", resolvedConfig,
				func(rid, cookies, assFile string, cfg configs.DanmakuConfig, logger *logrus.Entry) danmakuRecorder {
					return danmaku.NewDanmakuRecorder(extractRoomIDFromUrl(r.Live.GetRawUrl()), cookies, assFile, cfg, logger)
				})
```

改为：

```go
		case "哔哩哔哩":
			r.startDanmakuRecorder(ctx, fileName, "哔哩哔哩", resolvedConfig,
				func(rid, cookies, assFile string, cfg configs.DanmakuConfig, logger *logrus.Entry) danmakuRecorder {
					return danmaku.NewDanmakuRecorder(extractRoomIDFromUrl(r.Live.GetRawUrl()), cookies, assFile, cfg, logger)
				}, resolutionGetter)
		case "抖音":
			r.startDanmakuRecorder(ctx, fileName, "抖音", resolvedConfig,
				func(rid, cookies, assFile string, cfg configs.DanmakuConfig, logger *logrus.Entry) danmakuRecorder {
					return danmaku.NewDouyinDanmakuRecorder(rid, cookies, assFile, cfg, logger)
				}, resolutionGetter)
		case "斗鱼":
			r.startDanmakuRecorder(ctx, fileName, "斗鱼", resolvedConfig,
				func(rid, cookies, assFile string, cfg configs.DanmakuConfig, logger *logrus.Entry) danmakuRecorder {
					return danmaku.NewDouyuDanmakuRecorder(rid, cookies, assFile, cfg, logger)
				}, resolutionGetter)
```

- [ ] **Step 4: startDanmakuRecorder 内调用 SetResolutionGetter**

`recorder.go:826` `rec := factory(...)` 之后：

```go
	rec := factory(roomID, cookies, assFile, resolvedConfig.Danmaku, r.getLogger().Entry, resolutionGetter)
	rec.SetResolutionGetter(resolutionGetter)
```

- [ ] **Step 5: 编译验证**

Run: `go run build.go dev`
Expected: `EXIT=0`

- [ ] **Step 6: 提交**

```bash
git add src/recorders/recorder.go
git commit -m "feat(recorder): inject stream resolution getter into danmaku recorder"
```

---

### Task 5: 三个平台录制器改为异步创建 ASS

**Files:**
- Modify: `src/recorders/danmaku/danmaku.go:36-94`（B站 Start）
- Modify: `src/recorders/danmaku/douyin_recorder.go:35-68`（抖音 Start）
- Modify: `src/recorders/danmaku/douyu_recorder.go`（斗鱼 Start，同样模式）

- [ ] **Step 1: 修改 B站 Start 与 Stop（danmaku.go）**

`Start` 中删除同步创建 ASS 的代码段：

```go
	assWriter, err := NewAssWriter(d.outputFile, d.startAt, d.cfg, "Bilibili Danmaku")
	if err != nil {
		return fmt.Errorf("failed to create ass writer: %w", err)
	}
	d.assWriter = assWriter
```

改为在客户端启动成功后异步创建：

```go
	if err := c.Start(); err != nil {
		return fmt.Errorf("failed to start bilibili danmaku client: %w", err)
	}

	d.client = c
	d.running = true
	d.logger.Info("弹幕录制已启动")

	go d.createAssWriterAsync("Bilibili Danmaku")
```

（原 `Start` 尾部已有 `go func() { <-ctx.Done(); d.Stop() }()`，保留；原函数开头的 `d.startAt = time.Now()` 保留）

`Stop`（danmaku.go:97-121）改为使用 `stopBase()`（保证停止时缓冲 flush）：

```go
// Stop 停止弹幕录制
func (d *DanmakuRecorder) Stop() {
	w := d.stopBase()
	c := d.client
	d.client = nil
	if c != nil {
		c.Stop()
	}
	if w != nil {
		w.Close()
	}
	count := d.GetCount()
	if count > 0 {
		d.logger.Infof("弹幕录制已停止，共录制 %d 条弹幕 -> %s", count, d.outputFile)
	} else {
		d.logger.Info("弹幕录制已停止，未收到弹幕")
	}
}
```

- [ ] **Step 2: 修改抖音 Start（douyin_recorder.go）**

删除同步创建 ASS 段，客户端启动成功后异步创建：

```go
	r.client = douyin.NewDouyinClient(r.roomID, r.cookies, r.onDanmaku, onGift, r.logger)

	if err := r.client.Start(ctx); err != nil {
		return err
	}

	r.running = true
	r.logger.Info("抖音弹幕录制已启动")

	go r.createAssWriterAsync("Douyin Danmaku")
```

（原代码 `assWriter.Close()` 在客户端启动失败时的清理不再需要，因为 ASS 尚未创建）

- [ ] **Step 3: 修改斗鱼 Start（douyu_recorder.go）**

`Start`（douyu_recorder.go:35-70）删除同步创建 ASS 段（45-50 行）：

```go
	startAt := time.Now()

	assWriter, err := NewAssWriter(r.outputFile, startAt, r.cfg, "Douyu Danmaku")
	if err != nil {
		return err
	}
	r.assWriter = assWriter
	r.startAt = startAt
```

改为：

```go
	r.startAt = time.Now()
```

客户端启动成功后异步创建（61-64 行的 `if err := r.client.Start(ctx); err != nil { assWriter.Close(); return err }` 改为）：

```go
	if err := r.client.Start(ctx); err != nil {
		return err
	}

	r.running = true
	r.logger.Info("斗鱼弹幕录制已启动")

	go r.createAssWriterAsync("Douyu Danmaku")
```

- [ ] **Step 4: 编译验证**

Run: `go run build.go dev`
Expected: `EXIT=0`

- [ ] **Step 5: 运行全部弹幕包测试**

Run: `go test ./src/recorders/danmaku/...`
Expected: 全部 PASS（含 Task 2 的 TestSwapResolution）

- [ ] **Step 6: 提交**

```bash
git add src/recorders/danmaku/danmaku.go src/recorders/danmaku/douyin_recorder.go src/recorders/danmaku/douyu_recorder.go
git commit -m "feat(danmaku): async ASS creation in platform recorders"
```

---

### Task 6: 前端弹幕配置加开关

**Files:**
- Modify: `src/webapp/src/component/danmaku-config/index.tsx:10-25`（DEFAULT_DANMAKU）
- Modify: `src/webapp/src/component/danmaku-config/index.tsx:27-42`（DanmakuConfig interface）
- Modify: `src/webapp/src/component/danmaku-config/index.tsx:186-195`（播放分辨率 Form.Item）

- [ ] **Step 1: interface 与默认值**

`DanmakuConfig` interface 加：

```ts
  auto_orientation: boolean;
```

`DEFAULT_DANMAKU` 加：

```ts
  auto_orientation: true,
```

- [ ] **Step 2: 分辨率旁加开关**

`播放分辨率` Form.Item（186-195 行）改为同一 grid 行追加开关：

```tsx
        <Form.Item
          label={<span>播放分辨率 <span style={{ fontWeight: 400, fontSize: 12, color: '#999' }}>ASS 字幕的画布尺寸，建议与视频分辨率一致</span></span>}
          name={['danmaku', 'resolution']}>
          <Select options={[
            { label: '1920x1080 (1080p)', value: '1920x1080' },
            { label: '1280x720 (720p)', value: '1280x720' },
            { label: '2560x1440 (2K)', value: '2560x1440' },
            { label: '3840x2160 (4K)', value: '3840x2160' },
          ]} />
        </Form.Item>
        <Form.Item
          label={<span>自动适配竖屏 <span style={{ fontWeight: 400, fontSize: 12, color: '#999' }}>竖屏直播（如抖音）时自动交换画布宽高，如 1920x1080 → 1080x1920</span></span>}
          name={['danmaku', 'auto_orientation']}
          valuePropName="checked">
          <Switch />
        </Form.Item>
```

- [ ] **Step 3: 前端构建**

Run: `npx react-scripts build`（工作目录 `src/webapp`）
Expected: `The build folder is ready to be deployed.`

- [ ] **Step 4: 全量编译验证**

Run: `go run build.go dev`
Expected: `EXIT=0`

- [ ] **Step 5: 提交**

```bash
git add src/webapp/src/component/danmaku-config/index.tsx
git commit -m "feat(web): add auto orientation switch to danmaku config"
```

---

### Task 7: 单元测试补充与最终验证

**Files:**
- Create: `src/recorders/danmaku/auto_orientation_test.go`（可选，若 baseRecorder 测试复杂则只测 swapResolution）

- [ ] **Step 1: 写 baseRecorder 缓冲行为测试**

创建 `src/recorders/danmaku/base_test.go`：

```go
package danmaku

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/sirupsen/logrus"

	"github.com/bililive-go/bililive-go/src/configs"
)

func newTestRecorder(t *testing.T, res string, auto *bool) *baseRecorder {
	t.Helper()
	dir := t.TempDir()
	out := filepath.Join(dir, "test.ass")
	cfg := configs.DanmakuConfig{
		FontSize:       36,
		FontName:       "Microsoft YaHei",
		ScrollArea:     "full",
		ScrollTime:     10,
		Resolution:     res,
		Outline:        configs.IntPtr(1),
		Opacity:        configs.IntPtr(128),
		AutoOrientation: auto,
	}
	b := &baseRecorder{
		outputFile: out,
		cfg:        cfg,
		startAt:    time.Now(),
		logger:     logrus.NewEntry(logrus.New()),
	}
	b.running = true
	return b
}

// waitAss 等待 ASS writer 创建完成（createAssWriterAsync 是异步的）
func waitAss(b *baseRecorder, timeout time.Duration) *AssWriter {
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		b.mu.Lock()
		w := b.assWriter
		b.mu.Unlock()
		if w != nil {
			return w
		}
		time.Sleep(50 * time.Millisecond)
	}
	return nil
}

// 竖屏视频 + 自动开启：ASS 头部 PlayRes 应为 1080x1920
func TestAutoOrientationVertical(t *testing.T) {
	b := newTestRecorder(t, "1920x1080", configs.BoolPtr(true))
	b.SetResolutionGetter(func() (int, int, bool) { return 1080, 1920, true })

	// 缓冲一条弹幕
	b.addDanmaku(time.Now(), "user", "hello", 16777215)

	go b.createAssWriterAsync("Test Danmaku")
	w := waitAss(b, 5*time.Second)
	if w == nil {
		t.Fatal("ASS writer 未创建")
	}
	w.Close()
	b.mu.Lock()
	b.assWriter = nil
	b.mu.Unlock()

	data, err := os.ReadFile(b.outputFile)
	if err != nil {
		t.Fatal(err)
	}
	content := string(data)
	if !strings.Contains(content, "PlayResX: 1080") || !strings.Contains(content, "PlayResY: 1920") {
		t.Errorf("竖屏自动适配失败，ASS 头部: %s", content[:200])
	}
	if !strings.Contains(content, "hello") {
		t.Error("缓冲的弹幕未写入 ASS")
	}
}

// 横屏视频 + 自动开启：使用设定分辨率
func TestAutoOrientationHorizontal(t *testing.T) {
	b := newTestRecorder(t, "1920x1080", configs.BoolPtr(true))
	b.SetResolutionGetter(func() (int, int, bool) { return 1920, 1080, true })
	go b.createAssWriterAsync("Test Danmaku")
	w := waitAss(b, 5*time.Second)
	if w == nil {
		t.Fatal("ASS writer 未创建")
	}
	w.Close()
	b.mu.Lock()
	b.assWriter = nil
	b.mu.Unlock()

	data, _ := os.ReadFile(b.outputFile)
	content := string(data)
	if !strings.Contains(content, "PlayResX: 1920") || !strings.Contains(content, "PlayResY: 1080") {
		t.Error("横屏应使用设定分辨率")
	}
}

// 开关关闭：竖屏视频也不交换
func TestAutoOrientationDisabled(t *testing.T) {
	b := newTestRecorder(t, "1920x1080", configs.BoolPtr(false))
	b.SetResolutionGetter(func() (int, int, bool) { return 1080, 1920, true })
	go b.createAssWriterAsync("Test Danmaku")
	w := waitAss(b, 5*time.Second)
	if w == nil {
		t.Fatal("ASS writer 未创建")
	}
	w.Close()
	b.mu.Lock()
	b.assWriter = nil
	b.mu.Unlock()

	data, _ := os.ReadFile(b.outputFile)
	content := string(data)
	if !strings.Contains(content, "PlayResX: 1920") || !strings.Contains(content, "PlayResY: 1080") {
		t.Error("关闭开关时不应交换分辨率")
	}
}
```

注意：如 `createAssWriterAsync` 内部实现与测试假设不符（如锁顺序），执行时按实际编译错误调整测试。

- [ ] **Step 2: 运行测试**

Run: `go test ./src/recorders/danmaku/ -v`
Expected: 全部 PASS（TestSwapResolution、TestAutoOrientationVertical/Horizontal/Disabled）

- [ ] **Step 3: 全量单测**

Run: `go run build.go test`
Expected: 全部 PASS

- [ ] **Step 4: 提交**

```bash
git add src/recorders/danmaku/base_test.go
git commit -m "test(danmaku): auto orientation behavior tests"
```

---

### Task 8: 部署到群晖并验证

**Files:**
- 无（部署流程）

- [ ] **Step 1: 交叉编译 release 版**

Run: `go run build.go release --platform=linux --arch=amd64 --no-telemetry --version=v0.8.0-rc.11-custom`
Expected: `EXIT=0`，`bin/bililive-linux-amd64` 更新

- [ ] **Step 2: 上传并替换容器二进制**

复用 `C:\Users\huaneg\AppData\Local\Temp\opencode\nas_deploy.py`（修改备份后缀为 `.bak-0815`）：
- base64 分块上传 → 解码校验 md5 → 容器内备份 `/usr/bin/bililive-go.bak-0815` → `docker cp` 覆盖 → `docker restart bililive-go`
- 验证 `/api/info` 返回新 build_time

- [ ] **Step 3: 确认配置默认值**

GET `/api/config` 确认 `danmaku.auto_orientation` 为 `true`（SetDefaults 兜底，无需手动配置）

- [ ] **Step 4: 验证竖屏效果**

- 录制一个抖音竖屏房间（如 `live.douyin.com/645105240123` 若为竖屏）
- 观察日志出现 `检测到竖屏视频 ...，交换 ASS 画布`
- 打开生成的 ASS 文件，确认头部 `PlayResX: 1080` / `PlayResY: 1920`
- 横屏房间（B站）确认 `PlayResX: 1920` / `PlayResY: 1080` 不变

- [ ] **Step 5: 回滚预案（如需）**

```bash
docker exec bililive-go cp /usr/bin/bililive-go.bak-0815 /usr/bin/bililive-go
docker restart bililive-go
```
