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
		FontSize:        36,
		FontName:        "Microsoft YaHei",
		ScrollArea:      "full",
		ScrollTime:      10,
		Resolution:      res,
		Outline:         configs.IntPtr(1),
		Opacity:         configs.IntPtr(128),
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
