package stages

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"github.com/bililive-go/bililive-go/src/configs"
	"github.com/bililive-go/bililive-go/src/pipeline"
)

// MoveToDirStage 移动文件到指定目录阶段
// 在 fix_flv / convert_mp4 等后处理完成后，将最终文件移动（剪切）到用户指定的目录，
// 并保持录制时的目录结构（平台/主播/文件名）。同名 .ass 弹幕文件也会一并移动。
type MoveToDirStage struct {
	config    pipeline.StageConfig
	targetDir string
	logs      string
}

// NewMoveToDirStage 创建移动文件阶段工厂
func NewMoveToDirStage(config pipeline.StageConfig) (pipeline.Stage, error) {
	targetDir := config.GetStringOption(pipeline.OptionMoveToDirPath, "")
	if targetDir == "" {
		return nil, fmt.Errorf("move_to_dir stage requires 'move_to_dir_path' option")
	}
	return &MoveToDirStage{
		config:    config,
		targetDir: targetDir,
	}, nil
}

func (s *MoveToDirStage) Name() string {
	return pipeline.StageNameMoveToDir
}

func (s *MoveToDirStage) Execute(ctx *pipeline.PipelineContext, input []pipeline.FileInfo) ([]pipeline.FileInfo, error) {
	if len(input) == 0 {
		s.logs = "没有输入文件"
		return input, nil
	}

	// 获取输出路径（录制根目录），用于计算相对路径保持目录结构
	baseDir := s.getBaseDir()

	var output []pipeline.FileInfo
	movedSet := make(map[string]bool) // 防止 .ass 等关联文件被重复处理

	for _, file := range input {
		if movedSet[file.Path] {
			output = append(output, file)
			continue
		}

		// 跳过已标记待删除的中间产物（如 convert_mp4 标记的原始 FLV），
		// 它们由 Executor 在管道全部成功后统一删除，不需要移动。
		if file.Deletable {
			output = append(output, file)
			continue
		}

		if _, err := os.Stat(file.Path); os.IsNotExist(err) {
			s.logs += fmt.Sprintf("文件不存在，跳过: %s\n", file.Path)
			output = append(output, file)
			continue
		}

		// 计算目标路径（保持目录结构）
		destPath, err := s.computeDestPath(baseDir, file.Path)
		if err != nil {
			s.logs += fmt.Sprintf("计算目标路径失败: %s - %s\n", file.Path, err.Error())
			ctx.Logger.Warnf("move_to_dir: 计算目标路径失败 %s: %s", file.Path, err)
			output = append(output, file)
			continue
		}

		// 创建目标目录
		destDir := filepath.Dir(destPath)
		if err := os.MkdirAll(destDir, 0o755); err != nil {
			s.logs += fmt.Sprintf("创建目标目录失败: %s - %s\n", destDir, err.Error())
			ctx.Logger.Warnf("move_to_dir: 创建目标目录失败 %s: %s", destDir, err)
			output = append(output, file)
			continue
		}

		// 执行移动（剪切）
		ctx.Logger.Infof("move_to_dir: 移动文件 %s -> %s", file.Path, destPath)
		if err := moveFile(file.Path, destPath); err != nil {
			s.logs += fmt.Sprintf("移动文件失败: %s - %s\n", file.Path, err.Error())
			ctx.Logger.Warnf("move_to_dir: 移动文件失败 %s: %s", file.Path, err)
			output = append(output, file)
			continue
		}
		s.logs += fmt.Sprintf("已移动: %s -> %s\n", file.Path, destPath)
		movedSet[file.Path] = true

		// 同时移动同名的 .ass 弹幕文件（若存在）
		s.moveCompanionAss(file.Path, destPath, ctx)

		// 更新文件信息，让后续阶段（若有）引用新路径
		file.Path = destPath
		output = append(output, file)
	}

	return output, nil
}

// getBaseDir 获取录制输出根目录，用于计算相对路径
func (s *MoveToDirStage) getBaseDir() string {
	if cfg := configs.GetCurrentConfig(); cfg != nil {
		return cfg.OutPutPath
	}
	return ""
}

// computeDestPath 计算移动目标路径：目标目录 + 相对输出根目录的相对路径
// 若无法计算相对路径（文件不在输出目录内），则退化为仅保留文件名放到目标目录根下
func (s *MoveToDirStage) computeDestPath(baseDir, srcPath string) (string, error) {
	if baseDir != "" {
		absBase, err1 := filepath.Abs(baseDir)
		absSrc, err2 := filepath.Abs(srcPath)
		if err1 == nil && err2 == nil {
			if rel, relErr := filepath.Rel(absBase, absSrc); relErr == nil && !strings.HasPrefix(rel, "..") {
				return filepath.Join(s.targetDir, rel), nil
			}
		}
	}
	// 退化方案：仅保留文件名
	return filepath.Join(s.targetDir, filepath.Base(srcPath)), nil
}

// companionSuffixes 与视频同名的伴侣文件后缀（弹幕字幕 + 弹幕原始记录）
var companionSuffixes = []string{".ass", ".danmaku.jsonl"}

// moveCompanionAss 移动与视频同名的伴侣文件：
//   - .ass          渲染用弹幕字幕
//   - .danmaku.jsonl 弹幕原始记录（每行一条 JSON，保留原始字段）
func (s *MoveToDirStage) moveCompanionAss(srcVideo, destVideo string, ctx *pipeline.PipelineContext) {
	srcBase := strings.TrimSuffix(srcVideo, filepath.Ext(srcVideo))
	destBase := strings.TrimSuffix(destVideo, filepath.Ext(destVideo))
	for _, suffix := range companionSuffixes {
		srcPath := srcBase + suffix
		if _, err := os.Stat(srcPath); os.IsNotExist(err) {
			continue
		}
		destPath := destBase + suffix
		ctx.Logger.Infof("move_to_dir: 移动伴侣文件 %s -> %s", srcPath, destPath)
		if err := moveFile(srcPath, destPath); err != nil {
			s.logs += fmt.Sprintf("移动伴侣文件失败: %s - %s\n", srcPath, err.Error())
			ctx.Logger.Warnf("move_to_dir: 移动伴侣文件失败 %s: %s", srcPath, err)
			continue
		}
		s.logs += fmt.Sprintf("已移动伴侣文件: %s -> %s\n", srcPath, destPath)
	}
}

// moveFile 移动（剪切）文件：
// 优先使用 os.Rename（同文件系统内为原子操作）；
// 若跨文件系统（EXDEV），降级为复制 + 删除源文件。
func moveFile(src, dest string) error {
	if err := os.Rename(src, dest); err == nil {
		return nil
	}

	// 跨文件系统：复制后删除
	if err := copyFile(src, dest); err != nil {
		return fmt.Errorf("跨文件系统移动失败（复制阶段）: %w", err)
	}
	if err := os.Remove(src); err != nil {
		return fmt.Errorf("跨文件系统移动失败（删除源文件阶段）: %w", err)
	}
	return nil
}

// copyFile 复制文件内容与权限
func copyFile(src, dest string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()

	out, err := os.Create(dest)
	if err != nil {
		return err
	}
	defer out.Close()

	if _, err := io.Copy(out, in); err != nil {
		return err
	}

	// 复制权限位
	if fi, statErr := in.Stat(); statErr == nil {
		_ = os.Chmod(dest, fi.Mode().Perm())
	}
	return out.Sync()
}

func (s *MoveToDirStage) GetCommands() []string {
	return nil
}

func (s *MoveToDirStage) GetLogs() string {
	return s.logs
}
