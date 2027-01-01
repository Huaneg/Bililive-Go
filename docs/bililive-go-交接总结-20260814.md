# bililive-go 项目交接总结（2026-08-14）

> 本总结覆盖本对话全部关键信息，用于切换到新工作目录后继续工作。

---

## 一、项目概况

- **项目**：bililive-go（Go 写的多平台直播录制工具，支持 B站/抖音/斗鱼/虎牙等）
- **定制内容**：新增「录制完成后移动文件到指定目录」功能（官方版本没有）
- **部署目标**：用户黑群晖 NAS 上的 Docker 容器
- **本地源码**：`Bililive-go/`（含全部改动；用户总文件夹叫 Vibe Coding，Bililive-go 只是其中一个子项目）

---

## 二、群晖 NAS 关键信息

| 项目 | 值 |
|------|-----|
| 型号/系统 | DS918+（黑群晖）DSM 7.2.2 Update 9 |
| 地址 | http://192.168.31.31/（SSH 端口 22） |
| 账号 | nas / 123456（需 sudo） |
| Docker 命令 | `/usr/local/bin/docker`（群晖 Docker 套件路径） |

### 部署现状（容器运行中）
- **镜像**：`bililive-go:custom`（自定义版，含新功能）
- **容器**：`bililive-go`，端口 8080，`--restart unless-stopped`
- **挂载**（重建容器时必须保留！）：
  - `/volume1/docker/bililive/config.yml` → `/etc/bililive-go/config.yml`
  - `/volume1/docker/bililive/Videos` → `/srv/bililive`（录制目录）
  - `/volume2/WD 18T/录播` → `/volume2/WD 18T/录播`（移动目标，挂载到同路径）
- **配置备份**：`/volume1/docker/bililive/config.yml.bak-0814`
- **web 界面**：http://192.168.31.31:8080
- **录制目录**：`/volume1/docker/bililive/Videos/平台/主播/`
- **归档目录**：`/volume2/WD 18T/录播/平台/主播/`

---

## 三、已完成：移动文件功能

### 配置项（在 设置→录制完成后动作）
```yaml
on_record_finished:
  move_to_dir_enable: true
  move_to_dir_path: /volume2/WD 18T/录播
```

### 行为
- 录制完成 → 修复FLV → 转MP4 → 删FLV → **移动文件到指定目录**
- 保持 `平台/主播/文件名` 目录结构，**同名 .ass 弹幕文件一起移动**
- 跨卷（volume1→volume2）自动降级为复制+删除

### 代码改动文件（共 7 个，已部署，务必保留）
1. `src/configs/config.go` — OnRecordFinished 新增 MoveToDirEnable/MoveToDirPath 字段+默认值+Verify 校验
2. `src/pipeline/config.go` — StageNameMoveToDir 常量 + OptionMoveToDirPath + ConvertLegacyConfig 插入阶段
3. `src/pipeline/stages/move_to_dir.go` — 新阶段核心实现
4. `src/pipeline/stages/register.go` — 注册新阶段
5. `src/servers/handler.go` — 配置保存解析新字段
6. `src/webapp/src/component/config-info/index.tsx` — 前端设置界面（开关+路径输入框+校验）
7. `config.docker.yml` — 部署配置示例
- 附带修复：`src/webapp/src/component/live-list/index.tsx` onFilter 类型（antd 6 兼容）

---

## 四、已修复故障（重要经验）

### 故障：移动文件后"原始目录文件消失"
- **根因1**：move_to_dir_path 填宿主机路径但**容器没挂载该目录** → 文件被移入容器内部虚拟目录，宿主机看不到
  - ✅ 已修复：重建容器加挂载 `/volume2/WD 18T/录播` → 同路径
- **根因2**：out_put_tmpl 开头有空格 `' {{` → 平台目录名变成 ` 抖音`（带空格）
  - ✅ 已修复：sed 去掉模板开头空格
- **抢救**：容器内 tar 打包 → docker cp 拷出 → 宿主机解压（视频 747M + 弹幕 13K 全部找回）

### 经验教训
- **容器内填的移动目标路径必须是已挂载路径**，否则文件进容器内部（重建容器=数据丢失）
- 重建容器含空格/中文路径时，把 docker run 写成脚本文件执行（直接 -v 引号会解析失败）
- docker cp 对含空格/中文路径失败 → 用 tar 两段式
- 跨卷移动：程序已做 EXDEV 降级处理

---

## 五、B站画质问题（Cookie）

- **现象**：B站录制最高 720P，无法录原画/1080P
- **原因**：未配置 Cookie。B站 API 未登录最高只返回 720P；原画需要**大会员**
- **程序内置入口**：web 界面 → 设置 → Cookie 管理 → B站（扫码登录 或 手动粘贴）
- **需要字段**：`SESSDATA`（核心，30天有效）、`bili_jct`、`DedeUserID`、`DedeUserID__ckMd5`、`sid`
- **有效期**：约 30 天（跨设备/异地 IP/改密会提前失效）；每月瞄一眼画质，掉回 720P 就更新
- **验证方式**：界面「重新验证」按钮 → 显示"Cookie 验证通过，可正常抓取原画流"
- **手动获取**：浏览器登录 B站 → F12 → 网络 → 复制 Cookie 值粘贴

---

## 六、构建部署方法（可复用）

### 环境（本地 Windows）
- Go 1.25.2 交叉编译（GOOS=linux GOARCH=amd64 CGO_ENABLED=0）
- 前端：npm install + `npx react-scripts build`（不带 CI=true）
- 前端类型坑：npm 装 `@types/react@^18.3` + `@types/react-dom@^18.3` 解决 recharts/antd 类型冲突；yarn install 会失败（有 git SSH 依赖）

### 部署流程
1. 本地交叉编译 → `bin/bililive-linux-amd64`（55M 静态二进制）
2. base64 分块上传群晖（SFTP 不可用）
3. **不重新拉基础镜像**（群晖连 Docker Hub 不通）：写 Dockerfile.custom
   ```dockerfile
   FROM chigusa/bililive-go:v0.8.0-rc.11
   COPY bililive-go /usr/bin/bililive-go
   RUN chmod +x /usr/bin/bililive-go
   ```
4. 群晖 `docker build -t bililive-go:custom .`（秒完成）
5. 重建容器（保留三个挂载 + PUID=0 PGID=0 HOME=/srv/bililive TZ=Asia/Shanghai）

### 群晖上的构建残留
- `/volume1/docker/bililive-custom/`（二进制 + Dockerfile，已无临时文件）

---

## 七、目录结构现状

```
C:\Users\huaneg\Downloads\bililive-go-master (2)\
├── Bililive-go\        ← 恢复的源码（含全部改动，已验证 7 个关键文件齐全）
└── .workbuddy\         ← 工作数据（含日志/记忆）
```

---

## 八、待办/注意事项

1. **B站 Cookie 待用户配置**（按第五节操作，原画需大会员）
2. 容器若重建：**必须保留三个挂载**，否则移动功能再次失效
3. 新对话后建议先确认：容器状态、config.yml 中 move_to_dir 配置、B站 Cookie 是否已加
4. 弹幕录制功能正常（B站/抖音 .ass 实时写入）
