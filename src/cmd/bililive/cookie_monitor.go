package main

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/hr3lxphr6j/requests"

	"github.com/bililive-go/bililive-go/src/configs"
	"github.com/bililive-go/bililive-go/src/interfaces"
	bilisentry "github.com/bililive-go/bililive-go/src/pkg/sentry"
)

// B站 Cookie 失效自动检测
// 背景：B站 Cookie（SESSDATA）虽然编码了较长的过期时间（约 6 个月），
// 但 B站服务端可能提前作废（如账号在别处重新登录、风控等），
// 导致程序以"未登录"身份请求流地址，被降级到低画质（如 720P）而不自知。
// 本模块定时调用 B站 nav 接口检测 Cookie 有效性，失效时记录日志提醒。
//
// 检测频率：每 6 小时一次（避免高频请求触发风控），并在启动后立即检测一次。

const (
	cookieMonitorInterval  = 6 * time.Hour
	cookieMonitorNavURL    = "https://api.bilibili.com/x/web-interface/nav"
	cookieMonitorBiliHost  = "live.bilibili.com"
	cookieMonitorLogPrefix = "[B站Cookie检测] "
)

// startBiliCookieMonitor 启动 B站 Cookie 失效检测（后台协程）。
// 仅在配置了 B站 Cookie 时生效。
func startBiliCookieMonitor(ctx context.Context, logger *interfaces.Logger) {
	cfg := configs.GetCurrentConfig()
	if cfg == nil {
		return
	}
	biliCookie, ok := cfg.Cookies[cookieMonitorBiliHost]
	if !ok || strings.TrimSpace(biliCookie) == "" {
		logger.Debugf(cookieMonitorLogPrefix + "未配置 B站 Cookie，跳过失效检测")
		return
	}

	bilisentry.GoWithContext(ctx, func(goCtx context.Context) {
		// 启动后立即检测一次
		checkBiliCookie(goCtx, logger, biliCookie)

		ticker := time.NewTicker(cookieMonitorInterval)
		defer ticker.Stop()
		for {
			select {
			case <-goCtx.Done():
				return
			case <-ticker.C:
				// 每次检测读取最新配置，避免用户已更新 Cookie 后仍用旧值
				cfg := configs.GetCurrentConfig()
				if cfg == nil {
					continue
				}
				curCookie, ok := cfg.Cookies[cookieMonitorBiliHost]
				if !ok || strings.TrimSpace(curCookie) == "" {
					continue
				}
				checkBiliCookie(goCtx, logger, curCookie)
			}
		}
	})
}

// checkBiliCookie 调用 nav 接口检查 B站 Cookie 是否有效。
func checkBiliCookie(ctx context.Context, logger *interfaces.Logger, cookie string) {
	resp, err := requests.Get(cookieMonitorNavURL,
		requests.Header("Cookie", cookie),
		requests.Header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
	)
	if err != nil {
		logger.Warnf(cookieMonitorLogPrefix+"验证请求失败: %v（可能网络问题，稍后重试）", err)
		return
	}
	body, err := resp.Bytes()
	if err != nil {
		logger.Warnf(cookieMonitorLogPrefix+"读取响应失败: %v", err)
		return
	}

	var result struct {
		Code    int    `json:"code"`
		Message string `json:"message"`
		Data    struct {
			IsLogin   bool   `json:"isLogin"`
			Uname     string `json:"uname"`
			VipStatus int    `json:"vipStatus"`
		} `json:"data"`
	}
	if err := json.Unmarshal(body, &result); err != nil {
		logger.Warnf(cookieMonitorLogPrefix+"响应解析失败: %v", err)
		return
	}

	if result.Code == 0 && result.Data.IsLogin {
		logger.Infof(cookieMonitorLogPrefix+"Cookie 有效（用户: %s）", result.Data.Uname)
	} else {
		// Cookie 失效！记录醒目的警告日志
		msg := result.Message
		if msg == "" {
			msg = "未登录"
		}
		logger.Errorf(cookieMonitorLogPrefix+
			"⚠️ B站 Cookie 已失效（%s）！录制将被降级到低画质。请到 设置 → Cookie 管理 → B站 重新扫码或粘贴 Cookie 更新。", msg)
	}
}
