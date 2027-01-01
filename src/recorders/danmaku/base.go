package danmaku

import (
	"sync"
	"time"

	"github.com/sirupsen/logrus"

	"github.com/bililive-go/bililive-go/src/configs"
)

// DanmakuBroadcastCallback 弹幕实时广播回调函数类型
// 当设置时，每条弹幕/礼物/SC/舰长消息都会同时通过此回调广播
type DanmakuBroadcastCallback func(msgType, username, content string, extra map[string]interface{})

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
	count            int
	assWriter        *AssWriter
	rawWriter        *rawWriter // 弹幕原始记录（.danmaku.jsonl），与 ASS 相互独立
	outputFile       string
	cfg              configs.DanmakuConfig
	logger           *logrus.Entry
	startAt          time.Time
	broadcastCb      DanmakuBroadcastCallback
	resolutionGetter func() (int, int, bool)
	pendingEvents    []pendingEvent
	assCreating      bool
}

// rawStartAt 返回用于计算「视频内相对时间」的起点（调用方须持有 b.mu）。
// startAt 由各平台 Start 设置；若尚未设置（异常路径），用当前时间兜底避免出现巨大偏移。
func (b *baseRecorder) rawStartAt() time.Time {
	if b.startAt.IsZero() {
		return time.Now()
	}
	return b.startAt
}

// ensureRawWriter 按需创建弹幕原始记录写入器（调用方须持有 b.mu）。
// 与 ASS writer 相互独立：ASS 需要等分辨率探测才能创建，而原始记录不依赖画布，
// 因此可以立即落盘，避免探测期间的消息只进内存缓冲。
func (b *baseRecorder) ensureRawWriter() {
	if b.rawWriter != nil {
		return
	}
	if b.cfg.SaveRaw != nil && !*b.cfg.SaveRaw {
		return
	}
	if b.outputFile == "" {
		return
	}
	w, err := newRawWriter(RawDanmakuPath(b.outputFile))
	if err != nil {
		b.logger.WithError(err).Warn("创建弹幕原始记录失败，本次录制不保存原始弹幕")
		// 用非 nil 的占位避免每次消息都重试创建
		b.rawWriter = &rawWriter{closed: true}
		return
	}
	b.rawWriter = w
	b.logger.Infof("弹幕原始记录已创建: %s", w.Path())
}

// RawOutputFile 返回弹幕原始记录文件路径（未启用或创建失败时返回空串）
func (b *baseRecorder) RawOutputFile() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.rawWriter == nil {
		return ""
	}
	return b.rawWriter.Path()
}

func (b *baseRecorder) OutputFile() string {
	return b.outputFile
}

func (b *baseRecorder) GetCount() int {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.count
}

func (b *baseRecorder) IsRunning() bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.running
}

func (b *baseRecorder) GetStatus() map[string]interface{} {
	b.mu.Lock()
	defer b.mu.Unlock()

	status := map[string]interface{}{
		"danmaku_running": b.running,
		"danmaku_count":   b.count,
		"danmaku_output":  b.outputFile,
	}
	if b.running {
		status["danmaku_start_time"] = b.startAt.Format(time.RFC3339)
	}
	return status
}

// stopBase 通用停止逻辑：标记停止、清空 writer、返回旧引用供调用方关闭。
func (b *baseRecorder) stopBase() *AssWriter {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.running {
		return nil
	}
	b.running = false
	// 关闭弹幕原始记录（刷盘）。放在这里确保任何停止路径都不会漏掉收尾。
	if b.rawWriter != nil {
		if cnt := b.rawWriter.Count(); cnt > 0 {
			b.logger.Infof("弹幕原始记录已停止，共 %d 条 -> %s", cnt, b.rawWriter.Path())
		}
		if err := b.rawWriter.Close(); err != nil {
			b.logger.WithError(err).Warn("关闭弹幕原始记录失败")
		}
		b.rawWriter = nil
	}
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

// SetBroadcastCallback 设置弹幕广播回调（用于 SSE 实时推送）
func (b *baseRecorder) SetBroadcastCallback(cb DanmakuBroadcastCallback) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.broadcastCb = cb
}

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

// addDanmaku 弹幕回调的通用处理：加锁、检查运行状态、写入 ASS、计数。
func (b *baseRecorder) addDanmaku(recvAt time.Time, username, content string, color int) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.running {
		return
	}
	// 原始记录与会话状态无关（不等 ASS 画布），先落盘避免丢数据
	b.ensureRawWriter()
	b.rawWriter.writeEvent(b.rawStartAt(), "danmaku", recvAt, username, content, color, 0, 0, "", nil)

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

// addGift 礼物回调的通用处理。
func (b *baseRecorder) addGift(recvAt time.Time, username, giftName string, num int, price int, coinType string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.running {
		return
	}
	b.ensureRawWriter()
	b.rawWriter.writeEvent(b.rawStartAt(), "gift", recvAt, username, giftName, 0, num, price, coinType, nil)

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
			"gift_name": giftName,
			"num":       num,
			"price":     price,
			"coin_type": coinType,
			"timestamp": recvAt.Unix(),
		})
	}
}

// addSuperChat SC 回调的通用处理。
func (b *baseRecorder) addSuperChat(recvAt time.Time, username, message string, price int) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.running {
		return
	}
	b.ensureRawWriter()
	b.rawWriter.writeEvent(b.rawStartAt(), "super_chat", recvAt, username, message, 0, 0, price, "", nil)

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
			"price":     price,
			"timestamp": recvAt.Unix(),
		})
	}
}

// addGuard 舰长回调的通用处理。
func (b *baseRecorder) addGuard(recvAt time.Time, username, giftName string, price int) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.running {
		return
	}
	b.ensureRawWriter()
	b.rawWriter.writeEvent(b.rawStartAt(), "guard", recvAt, username, giftName, 0, 0, price, "", nil)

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
			"gift_name": giftName,
			"price":     price,
			"timestamp": recvAt.Unix(),
		})
	}
}
