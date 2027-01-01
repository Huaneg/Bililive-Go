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

// baseRecorder 提供各平台弹幕录制器的公共字段和方法。
type baseRecorder struct {
	mu          sync.Mutex
	running     bool
	count       int
	assWriter   *AssWriter
	rawWriter   *rawWriter // 弹幕原始记录（.danmaku.jsonl），与 ASS 相互独立
	outputFile  string
	cfg         configs.DanmakuConfig
	logger      *logrus.Entry
	startAt     time.Time
	broadcastCb DanmakuBroadcastCallback
}

// rawStartAt 返回用于计算「视频内相对时间」的起点（调用方须持有 b.mu）。
func (b *baseRecorder) rawStartAt() time.Time {
	if b.startAt.IsZero() {
		return time.Now()
	}
	return b.startAt
}

// ensureRawWriter 按需创建弹幕原始记录写入器（调用方须持有 b.mu）。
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

// closeRawWriterLocked 刷盘并关闭原始弹幕记录写入器（调用方须持有 b.mu）。
func (b *baseRecorder) closeRawWriterLocked() {
	if b.rawWriter == nil {
		return
	}
	if cnt := b.rawWriter.Count(); cnt > 0 {
		b.logger.Infof("弹幕原始记录已停止，共 %d 条 -> %s", cnt, b.rawWriter.Path())
	}
	if err := b.rawWriter.Close(); err != nil {
		b.logger.WithError(err).Warn("关闭弹幕原始记录失败")
	}
	b.rawWriter = nil
}

// stopBase 通用停止逻辑：标记停止、清空 writer、返回旧引用供调用方关闭。
func (b *baseRecorder) stopBase() *AssWriter {
	b.mu.Lock()
	if !b.running {
		b.mu.Unlock()
		return nil
	}
	b.running = false
	b.closeRawWriterLocked()
	w := b.assWriter
	b.assWriter = nil
	b.mu.Unlock()
	return w
}

// SetBroadcastCallback 设置弹幕广播回调（用于 SSE 实时推送）
func (b *baseRecorder) SetBroadcastCallback(cb DanmakuBroadcastCallback) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.broadcastCb = cb
}

// displayName 按 show_username 开关决定写入 ASS 与广播到前端的发送人昵称；
// 关闭时返回空串，AssWriter 各 Add* 方法与弹幕面板据此省略昵称。
func (b *baseRecorder) displayName(username string) string {
	if b.cfg.ShowUsername == nil || !*b.cfg.ShowUsername {
		return ""
	}
	return username
}

// addDanmaku 弹幕回调的通用处理：加锁、检查运行状态、写原始记录、写入 ASS、计数。
func (b *baseRecorder) addDanmaku(recvAt time.Time, username, content string, color int) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.running {
		return
	}
	// 原始记录保留未脱敏的发送人，且不依赖 ASS writer 是否已就绪
	b.ensureRawWriter()
	b.rawWriter.writeEvent(b.rawStartAt(), "danmaku", recvAt, username, content, color, 0, 0, "", nil)
	if b.assWriter == nil {
		return
	}
	username = b.displayName(username)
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
		return
	}
	username = b.displayName(username)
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
		return
	}
	username = b.displayName(username)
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
		return
	}
	username = b.displayName(username)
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
