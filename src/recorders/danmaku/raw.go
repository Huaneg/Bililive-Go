package danmaku

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

// rawWriter 弹幕原始记录写入器（JSON Lines 格式）。
//
// 背景：录制弹幕后只保留渲染用的 .ass 会丢失原始信息（消息类型、精确时间戳、
// 发送人、颜色、平台原始字段等），无法事后转换为 B站 XML 等其它格式或做分析。
// 本写入器与 .ass 同名输出 `<视频名>.danmaku.jsonl`，每行一条 JSON：
//
//	{"seq":1,"kind":"danmaku","ts":1.234,"recv_at":"2026-10-21T17:54:58.123+08:00",
//	 "user":"某人","text":"弹幕内容","color":16777215,"extra":{...}}
//
// 其中 ts 为相对录制开始的秒数（视频内时间轴）、recv_at 为墙钟时间。
// 平台无关：B站/抖音/斗鱼的弹幕、礼物、SC、上舰都写同一格式。
type rawWriter struct {
	mu     sync.Mutex
	file   *os.File
	buf    *bufio.Writer
	seq    int
	path   string
	closed bool
}

// rawRecord 单条原始记录（JSONL 的一行）。
type rawRecord struct {
	Seq    int                    `json:"seq"`                 // 递增序号，便于去重/定位
	Kind   string                 `json:"kind"`                // danmaku / gift / super_chat / guard
	TS     float64                `json:"ts"`                  // 相对开录的秒数（视频时间轴）
	RecvAt string                 `json:"recv_at"`             // 墙钟时间（RFC3339，含毫秒）
	User   string                 `json:"user,omitempty"`      // 发送人
	Text   string                 `json:"text,omitempty"`      // 内容（弹幕文本 / 礼物名 / SC内容）
	Color  int                    `json:"color,omitempty"`     // 弹幕颜色（十进制 RGB）
	Num    int                    `json:"num,omitempty"`       // 礼物数量
	Price  int                    `json:"price,omitempty"`     // 金额（分/电池等，按平台原值）
	Coin   string                 `json:"coin_type,omitempty"` // 货币类型
	Extra  map[string]interface{} `json:"extra,omitempty"`     // 平台原始附加字段
}

// newRawWriter 创建原始弹幕记录写入器。
// path 建议与 .ass 同名、后缀改为 .danmaku.jsonl。
func newRawWriter(path string) (*rawWriter, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return nil, fmt.Errorf("创建弹幕原始记录目录失败: %w", err)
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644)
	if err != nil {
		return nil, fmt.Errorf("创建弹幕原始记录文件失败: %w", err)
	}
	return &rawWriter{
		file: f,
		buf:  bufio.NewWriterSize(f, 64*1024),
		path: path,
	}, nil
}

// Path 返回原始记录文件路径。
func (w *rawWriter) Path() string {
	if w == nil {
		return ""
	}
	return w.path
}

// writeEvent 写入一条记录。startAt 为录制开始时间，用于计算视频内相对秒数。
func (w *rawWriter) writeEvent(startAt time.Time, kind string, recvAt time.Time, username, content string, color, num, price int, coinType string, extra map[string]interface{}) {
	if w == nil {
		return
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.closed {
		return
	}

	w.seq++
	rec := rawRecord{
		Seq:    w.seq,
		Kind:   kind,
		TS:     recvAt.Sub(startAt).Seconds(),
		RecvAt: recvAt.Format(time.RFC3339Nano),
		User:   username,
		Text:   content,
		Color:  color,
		Num:    num,
		Price:  price,
		Coin:   coinType,
		Extra:  extra,
	}
	line, err := json.Marshal(rec)
	if err != nil {
		return
	}
	_, _ = w.buf.Write(line)
	_ = w.buf.WriteByte('\n')
	// 直播录制可能持续数小时，定期刷盘避免异常退出时丢太多数据；
	// 每 32 条刷一次，兼顾 IO 开销与可靠性。
	if w.seq%32 == 0 {
		_ = w.buf.Flush()
	}
}

// Count 已写入的记录条数。
func (w *rawWriter) Count() int {
	if w == nil {
		return 0
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.seq
}

// Close 刷盘并关闭文件。可重复调用。
func (w *rawWriter) Close() error {
	if w == nil {
		return nil
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.closed {
		return nil
	}
	w.closed = true
	var firstErr error
	if w.buf != nil {
		if err := w.buf.Flush(); err != nil && firstErr == nil {
			firstErr = err
		}
	}
	if w.file != nil {
		if err := w.file.Close(); err != nil && firstErr == nil {
			firstErr = err
		}
	}
	return firstErr
}

// RawDanmakuPath 由 .ass 路径推导原始记录文件路径：<base>.danmaku.jsonl
func RawDanmakuPath(assPath string) string {
	base := strings.TrimSuffix(assPath, filepath.Ext(assPath))
	return base + ".danmaku.jsonl"
}
