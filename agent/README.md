# Muse PC Agent

本地常驻代理（文件/命令/GUI 操作 + 白名单、权限分档、逐次确认、
审计）。完整说明见仓库根目录 `README.md` / `README.en.md`，接入
流程见 `SKILL.md`。

要点：

- 默认零公网暴露：只绑 127.0.0.1，远程使用绑 Tailscale/局域网
  接口 IP；绑 0.0.0.0 且未显式 `allow_public_bind` 时拒绝启动。
- 密钥只走 `X-Key` 请求头（URL 带密钥不认）；配对码发放的是可
  撤销的绑定凭证，不是主密钥。零密码：没有 PIN 门。
- **Windows 新装默认 `shell_mode=sandbox`（双门槛）**：受限
  令牌沙箱 2026-12-30 已在真实 Windows 11 机器经正式 /exec
  通道验证跑通（PowerShell 子进程执行成功、工作区写成、读
  密钥被拒、越界写被拒）；向导收紧安装/数据目录 ACL（只留
  本人+SYSTEM+Administrators、按 SID 枚举移除、复核通过）
  时新装默认 sandbox，收紧失败保持 direct 并明示，存量配置
  不翻转。verified 标签证据门控：DACL 宽授权/不可读即降回
  unverified 升 unsafe。显式切 sandbox 始终 fail-closed
  （命令不执行、绝不静默降级 direct）。Linux bubblewrap 写
  限制已验证，POSIX 新装默认 sandbox。
- 连接器有独立的 /mcp-only 回环端口（默认主端口+1），该端口除
  `/mcp` 外全部 404；Tailscale Serve/Funnel 只转发这个端口并
  挂到 `/mcp`，不要转发代理主端口。
