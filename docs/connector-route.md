# 官方自定义连接器接入路线调研（2026-12-30）

结论先行：**可行，且不必暴露公网**。推荐路线是 Tailscale Serve
（仅 Tailnet 内网）+ MagicDNS HTTPS + MCP streamable HTTP 端点 +
绑定令牌作 API key；现有 Tailscale 内网 + 配对码保留为引导与
兜底，连接器作为可选的更顺滑入口，不替代现有接入。双模式已实现（2026-12-30）：关闭（默认）/内网 Serve/公网
Funnel，用户在控制中心自选，公网需二次确认；真实 Muse
连接器注册待实机验证。

## 规范要点（公开资料）

- Muse 自定义连接器没有设置表单：用户在对话里请 Muse 构建，
  Muse 在其云端 VM 上用官方 MCP SDK 连到一个**公网可达的
  HTTPS MCP 端点（streamable HTTP）**，发现工具后保存为技能/
  连接器。来源：CData、Sprites 的 Muse MCP 接入文档
  （2026-12 抓取）。
- 传输形状：streamable HTTP 可靠；SSE-only 不可靠；本地 stdio、
  localhost、私网 IP 地址从 Muse 云端不可达。
- 鉴权形状：Bearer/API-key 头可用（用户在安全录入流程填，
  不进聊天，Muse 只持替身、真密钥在网络边缘注入）；OAuth 2.0
  可用但需浏览器跳转；无鉴权只适合公开只读服务。
- 关键例外（Muse 官方 custom-connector 技能文档）：用户
  Tailscale 网络上的服务，若以完整 MagicDNS 名
  （如 `pc.tail1234.ts.net`）提供**公开可信证书的 HTTPS**，
  可以注册为自定义连接器主机；请求经 Tailscale 代理端口走，
  不出 Tailnet。凭证永不注入 IP 地址或明文 http 请求。

## 与本项目现状对照

| 项 | 现状 | 连接器路线需要 |
|---|---|---|
| 传输 | 本地代理 HTTP API + stdio MCP（本机客户端） | 新增 MCP streamable HTTP 端点（复用现有 18 工具定义与治理） |
| 地址 | Tailscale IP:8101（IP，http） | MagicDNS 名 + HTTPS（Tailscale Serve 提供证书） |
| 鉴权 | 主密钥 / 配对发放绑定凭证 | 绑定令牌作 API key 头，经安全录入流程填入 |
| 暴露面 | 仅 Tailnet 内网 | Serve 同样仅 Tailnet；Funnel 才是公网（不推荐默认） |
| 治理 | 白名单/权限/逐次确认/审计/沙箱 | 原样保留，连接器只是新入口不绕过 |

## 暴露面评估

- **Serve（推荐）**：入口只在用户自己的 Tailnet 内，公网扫不到；
  令牌再加一层。代价：Muse 云端 VM 必须已加入同一 Tailnet
  （本项目用户现状即如此；新用户需先完成 Tailscale 配对引导）。
- **Funnel（不推荐默认）**：公网可达、靠令牌鉴权，MuseLink
  默认走这条。便利但把桌面控制入口放到公网，令牌泄露后果
  更重；只应作为用户知情选择的可选项并强提示。
- **Cloudflare 命名隧道**：需自有域名，适合已有域名用户，
  暴露面同 Funnel。

## 与配对码的关系

配对码解决「第一次怎么安全地把凭证交给 Muse」；连接器解决
「之后 Muse 怎么原生调用」。两者互补：向导生成配对码 →
Muse 提交、本机点同意 → 发放绑定令牌 → 用户把令牌填入
Muse 安全录入流程完成连接器注册。主密钥全程不出现。

## 实施状态（用户已拍板双模式自选）

1. 代理加 MCP streamable HTTP 端点（`/mcp`），工具集与 stdio
   版一致，确认批准/admin 端点不暴露，防自批。
2. 向导/控制中心加「连接器接入」引导：检测 Tailscale Serve
   状态、显示 MagicDNS 地址、一键复制给 Muse 的话（含地址
   与工具说明，不含令牌；令牌走安全录入）。
3. 默认 Serve，Funnel 只作高级选项并标注公网风险。
4. 实机验证：真实 Muse 账号注册连接器、工具发现、只读调用、
   确认拦截、令牌撤销后失效。

未验证项：MagicDNS+Serve/Funnel 在真实 Muse 账号下的注册与
调用（需实机+账号配合）；streamable HTTP 端点已实现并通过
本地端到端测试（握手/工具/鉴权隔离/限流/模式关闭 404）。
