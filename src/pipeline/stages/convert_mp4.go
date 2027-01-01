package stages

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"

	"github.com/bililive-go/bililive-go/src/pipeline"
	bilisentry "github.com/bililive-go/bililive-go/src/pkg/sentry"
	"github.com/bililive-go/bililive-go/src/pkg/utils"
	"github.com/bililive-go/bililive-go/src/tools"
)

// ConvertMp4Stage MP4 转换阶段
type ConvertMp4Stage struct {
	config       pipeline.StageConfig
	deleteSource bool
	commands     []string
	logs         string
}

// NewConvertMp4Stage 创建 MP4 转换阶段工厂
func NewConvertMp4Stage(config pipeline.StageConfig) (pipeline.Stage, error) {
	deleteSource := config.GetBoolOption(pipeline.OptionDeleteSource, false)
	return &ConvertMp4Stage{
		config:       config,
		deleteSource: deleteSource,
	}, nil
}

func (s *ConvertMp4Stage) Name() string {
	return pipeline.StageNameConvertMp4
}

func (s *ConvertMp4Stage) Execute(ctx *pipeline.PipelineContext, input []pipeline.FileInfo) ([]pipeline.FileInfo, error) {
	if len(input) == 0 {
		s.logs = "没有输入文件"
		return input, nil
	}

	ffmpegPath := ctx.FFmpegPath
	if ffmpegPath == "" {
		// FFmpeg 可能仍在后台异步下载（首次启动场景），等待其就绪后再查找，
		// 避免短直播录制结束时后处理任务因 FFmpeg 未下载完成而失败。
		// 等待被中断（如 pipeline ctx 取消）时立即退出，不再启动转码子进程
		if waitErr := tools.WaitFFmpegAsyncInitDone(ctx.Ctx, nil); waitErr != nil {
			s.logs = fmt.Sprintf("等待 FFmpeg 就绪被中断: %s", waitErr.Error())
			return nil, waitErr
		}
		var err error
		ffmpegPath, err = utils.GetFFmpegPath(ctx.Ctx)
		if err != nil {
			s.logs = fmt.Sprintf("ffmpeg 不可用: %s", err.Error())
			return nil, fmt.Errorf("ffmpeg not available: %w", err)
		}
	}

	var output []pipeline.FileInfo
	var failedErrs []error

	for _, file := range input {
		// 只处理视频文件
		if file.Type != pipeline.FileTypeVideo {
			output = append(output, file)
			continue
		}

		// 检查文件是否存在
		if _, err := os.Stat(file.Path); os.IsNotExist(err) {
			s.logs += fmt.Sprintf("文件不存在: %s\n", file.Path)
			continue
		}

		// 如果已经是 MP4 文件，跳过
		ext := strings.ToLower(filepath.Ext(file.Path))
		if ext == ".mp4" {
			s.logs += fmt.Sprintf("文件 %s 已经是 MP4 格式，跳过转换。\n", filepath.Base(file.Path))
			output = append(output, file)
			continue
		}

		// 确定输出文件名
		base := strings.TrimSuffix(file.Path, ext)
		outputPath := base + ".mp4"

		// 临时文件路径
		dir := filepath.Dir(outputPath)
		baseName := filepath.Base(outputPath)
		tempFile := filepath.Join(dir, ".converting_"+baseName)

		ctx.Logger.Infof("转换 MP4: %s -> %s", file.Path, outputPath)

		// 获取视频时长用于进度计算
		duration := s.getVideoDuration(ctx.Ctx, ffmpegPath, file.Path)

		// 构建 ffmpeg 命令
		// ⚠️ 移植上游 78a80045（转 MP4 容错）：直播录制的 FLV/TS 常见损坏包、缺失 PTS、
		// 开头缺关键帧、断网空档等问题，原参数极易转换失败或时间轴错乱。
		// 关键点：
		//   +genpts+discardcorrupt  补缺失 PTS、丢弃损坏包（对应 stderr 里的 corrupt input packet）
		//   -err_detect ignore_err  允许探测阶段继续处理错误
		//   -probesize/-analyzeduration 扩大探测上限，容忍开头缺关键帧、音轨较晚出现
		//   -map 0:v:0? / 0:a?      只映射首路视频和全部音轨，避免字幕/数据流导致 MP4 封装失败
		//   -copytb 1               保留解复用器时间基，减少变帧率流的时间戳舍入问题
		//   -avoid_negative_ts make_zero  平移起始时间戳，保留音视频相对偏移与断网空档
		args := []string{
			"-hide_banner",
			"-nostdin",
			"-nostats",
			"-loglevel", "warning",
			"-y",
		}
		args = append(args, getMp4InputArgs(file.Path)...)
		args = append(args,
			"-map", "0:v:0?",
			"-map", "0:a?",
			"-map_metadata", "0",
			"-map_chapters", "0",
			"-c", "copy",
			"-copytb", "1",
			"-avoid_negative_ts", "make_zero",
			"-movflags", "+faststart",
			"-progress", "pipe:1",
			"-f", "mp4",
			tempFile,
		)

		cmdStr := fmt.Sprintf("%s %s", ffmpegPath, strings.Join(args, " "))
		s.commands = append(s.commands, cmdStr)

		cmd := exec.CommandContext(ctx.Ctx, ffmpegPath, args...)

		stdout, err := cmd.StdoutPipe()
		if err != nil {
			s.logs += fmt.Sprintf("创建输出管道失败: %s\n", err.Error())
			return nil, fmt.Errorf("failed to create stdout pipe: %w", err)
		}

		stderr, err := cmd.StderrPipe()
		if err != nil {
			s.logs += fmt.Sprintf("创建错误管道失败: %s\n", err.Error())
			return nil, fmt.Errorf("failed to create stderr pipe: %w", err)
		}

		if err := cmd.Start(); err != nil {
			s.logs += fmt.Sprintf("启动 ffmpeg 失败: %s\n", err.Error())
			return nil, fmt.Errorf("failed to start ffmpeg: %w", err)
		}

		// 解析进度（后台）
		bilisentry.GoWithContext(ctx.Ctx, func(goCtx context.Context) {
			s.parseProgress(goCtx, stdout, duration)
		})

		// 读取 stderr：必须持续排空管道防止 ffmpeg 写满缓冲区挂起，
		// 但只保留前 16 KiB —— 直播录制损坏包很多时警告可达数 MB，
		// 全量 ReadAll 会撑大内存与任务日志（移植上游 f499f35d 的思路）。
		stderrBytes := drainLimited(stderr, 16*1024)

		// 等待命令完成
		if err := cmd.Wait(); err != nil {
			os.Remove(tempFile)
			s.logs += fmt.Sprintf("ffmpeg 转换失败: %s - %s\n", file.Path, err.Error())
			if len(stderrBytes) > 0 {
				s.logs += fmt.Sprintf("ffmpeg stderr: %s\n", string(stderrBytes))
			}
			if ctx.Ctx.Err() != nil {
				return nil, fmt.Errorf("ffmpeg conversion failed for %s: %w", file.Path, err)
			}
			// 单个分段的媒体错误不应阻断后续独立分段的转换；保留失败源文件并记录错误继续处理。
			// （移植上游 957ba8e2 / PR #1288）
			ctx.Logger.Warnf("MP4 转换失败，保留源文件并继续处理其余分段: %s (%v)", file.Path, err)
			failedErrs = append(failedErrs, fmt.Errorf("ffmpeg conversion failed for %s: %w", file.Path, err))
			continue
		}

		// 检查临时文件
		if _, err := os.Stat(tempFile); os.IsNotExist(err) {
			s.logs += fmt.Sprintf("临时文件未创建: %s\n", tempFile)
			return nil, fmt.Errorf("temp file was not created: %s", tempFile)
		}

		// 重命名临时文件
		if err := os.Rename(tempFile, outputPath); err != nil {
			os.Remove(tempFile)
			return nil, fmt.Errorf("failed to rename temp file: %w", err)
		}

		// 添加输出文件
		output = append(output, pipeline.FileInfo{
			Path:       outputPath,
			Type:       pipeline.FileTypeVideo,
			SourcePath: file.Path,
		})

		// 标记原始文件为可删除（由 Executor 在管道全部成功后统一删除）
		if s.deleteSource && file.Path != outputPath {
			file.Deletable = true
			s.logs += fmt.Sprintf("已标记原始文件待删除: %s\n", file.Path)
			ctx.Logger.Infof("已标记原始文件待删除: %s", file.Path)
		}
		output = append(output, file)

		s.logs += fmt.Sprintf("转换完成: %s -> %s\n", filepath.Base(file.Path), filepath.Base(outputPath))
		ctx.Logger.Infof("MP4 转换完成: %s", outputPath)
	}

	if len(failedErrs) > 0 {
		return output, errors.Join(failedErrs...)
	}

	return output, nil
}

// getVideoDuration 获取视频时长（秒）
func (s *ConvertMp4Stage) getVideoDuration(ctx context.Context, ffmpegPath, inputFile string) float64 {
	cmd := exec.CommandContext(ctx, ffmpegPath,
		"-i", inputFile,
		"-hide_banner",
	)

	output, _ := cmd.CombinedOutput()

	// 解析 Duration: HH:MM:SS.ms
	re := regexp.MustCompile(`Duration: (\d{2}):(\d{2}):(\d{2})\.(\d{2})`)
	matches := re.FindStringSubmatch(string(output))
	if len(matches) < 5 {
		return 0
	}

	hours, _ := strconv.ParseFloat(matches[1], 64)
	minutes, _ := strconv.ParseFloat(matches[2], 64)
	seconds, _ := strconv.ParseFloat(matches[3], 64)
	ms, _ := strconv.ParseFloat(matches[4], 64)

	return hours*3600 + minutes*60 + seconds + ms/100
}

// getMp4InputArgs 返回 MP4 转换的输入侧参数（必须放在 -i 之前）。
// 移植自上游 78a80045：直播录制的 FLV/TS 常缺失 PTS、含损坏包、开头缺关键帧，
// 不补这些参数会导致 ffmpeg 转换失败（"corrupt input packet"）或时间轴错乱。
func getMp4InputArgs(inputFile string) []string {
	return []string{
		// 只补缺失的 PTS，并丢弃被解复用器标记为损坏的包，不重写已有时间戳。
		"-fflags", "+genpts+discardcorrupt",
		// 允许探测阶段的解码继续处理错误；流复制本身不解码，不能据此修复坏帧。
		"-err_detect", "ignore_err",
		// 扩大探测上限，容忍录制开头缺少关键帧、音轨较晚出现等情况。
		"-probesize", "32M",
		// 输入探测最多分析 10 秒媒体时间（单位微秒），并非进程超时。
		"-analyzeduration", "10000000",
		"-i", inputFile,
	}
}

// drainLimited 持续排空 r（避免 ffmpeg 因 stderr 管道写满而挂起），
// 但只保留前 limit 字节作为诊断信息，超出部分丢弃。
func drainLimited(r io.Reader, limit int) []byte {
	kept := make([]byte, 0, limit)
	buf := make([]byte, 4096)
	for {
		n, err := r.Read(buf)
		if n > 0 {
			if room := limit - len(kept); room > 0 {
				if n > room {
					kept = append(kept, buf[:room]...)
				} else {
					kept = append(kept, buf[:n]...)
				}
			}
		}
		if err != nil {
			break
		}
	}
	return kept
}

// parseProgress 解析 ffmpeg 进度输出
func (s *ConvertMp4Stage) parseProgress(ctx context.Context, stdout io.Reader, totalDuration float64) {
	scanner := bufio.NewScanner(stdout)
	re := regexp.MustCompile(`out_time_us=(\d+)`)

	for scanner.Scan() {
		select {
		case <-ctx.Done():
			return
		default:
		}

		line := scanner.Text()
		matches := re.FindStringSubmatch(line)
		if len(matches) >= 2 && totalDuration > 0 {
			timeUs, _ := strconv.ParseFloat(matches[1], 64)
			currentTime := timeUs / 1000000
			progress := (currentTime / totalDuration) * 100
			_ = progress // 可以通过回调上报进度
		}
	}
}

func (s *ConvertMp4Stage) GetCommands() []string {
	return s.commands
}

func (s *ConvertMp4Stage) GetLogs() string {
	return s.logs
}
