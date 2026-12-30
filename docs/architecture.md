# 架构说明

给 Muse 的安全本地执行层：云端 Muse 经 Tailscale 内网调用装在 Windows 电脑上的代理，代理在白名单/权限/确认治理下执行动作，控制中心让用户看得见、停得下。十分钟读完本文即可定位任何功能在哪。

## 模块图

```mermaid
flowchart LR
    Muse[Muse 云端] -->|Tailscale 内网 + X-Key| Agent[agent.py<br/>HTTP 入口/鉴权/确认/编排]
    MCP[mcp_server.py<br/>MCP 附带入口] --> Agent
    Center[center/app.py<br/>控制中心五页] --> Agent
    Agent --> Safety[core/safety.py<br/>点击守卫/演练/隐私日志/指针租借/停止/防重放]
    Agent --> Config[core/config.py<br/>热设置/配置校验]
    Agent --> Ops[core/ops.py<br/>自检/撤销/指标/宏/桥]
    Agent --> Shell[core/shell.py<br/>常驻 Shell 池]
    Agent --> Screen[core/screen.py<br/>截图/OCR]
    Agent --> FlaUI[core/flaui.py<br/>UIA 桥客户端]
    Agent --> UILogic[core/ui_logic.py<br/>精确点击/DPI/区域压缩/UIA 路由]
    Launcher[launcher.py + first_run.py<br/>双击启动/首次向导] --> Agent
    Launcher --> Center
```

| 位置 | 职责 |
|---|---|
| `agent/agent.py` | 唯一入口：配置加载、密钥鉴权、白名单、确认队列、`authorize` 权限判定、`execute` 编排、HTTP 路由、main |
| `agent/core/safety.py` | 安全机制纯逻辑：ClickGuard、DryRunExecutor、PrivacyLog、ElevationDetector、PointerLease、StopHotkey、BoundKeyStore、BudgetLedger、AntiReplay |
| `agent/core/config.py` | HotSettings、配置 schema 校验、ConfigGuard（坏配置回退 last-good） |
| `agent/core/ui_logic.py` | PreciseClick、DisplayLayout（DPI/多屏）、区域截图压缩、UiaRouter |
| `agent/core/ops.py` | SelfCheck、Deployer/Acceptance、Watchdog、UndoStack、Metrics、MacroRecorder、Bridge、ReplayBuffer、SpeculativeQueue、PushToTalk（默认关） |
| `agent/core/shell.py` / `screen.py` / `flaui.py` | 常驻 Shell 池、截图/OCR、FlaUI UIA 桥客户端 |
| `agent/enhancements.py`、`enhancements2.py` | 兼容 shim，仅 re-export core，新代码不要再 import 它们 |
| `agent/mcp_server.py` | MCP stdio 入口，转发同一代理，不暴露批准/管理端点 |
| `agent/first_run.py`、`launcher.py` | 首次向导（生成密钥/安全默认配置/Tailscale 引导）、单实例启动器 |
| `center/config.py` | 控制中心集中配置（环境变量覆盖） |
| `center/data.py` | 数据层：agent 通信、projects、审计日志、探活，不碰 Qt |
| `center/widgets.py` / `styles.py` | 组件与样式集中处（样式守层叠规则：全局只设字体文字色、背景只给根容器与卡片、标签透明） |
| `center/app.py` | Center 五页组装 + 入口 + 单实例 |
| `center/floatball.py`、`annotation.py` | 状态浮标（默认关）、标注教学 |

## 请求生命周期

1. 请求带 `X-Key` 头到达（密钥永不进 URL）；开启签名时再验防重放。
2. `authorize` 判定：紧急停止 → 动作类别 → 权限档（read/write/shell/gui/unsafe）→ 审批模式（逐条/会话/全部允许）→ 路径/工作目录白名单 → 需确认的类别进确认队列返回 `pending_confirmation`，不执行。
3. 用户在控制中心批准后，执行前**重新**判定权限，再 `execute`。
4. `execute` 包一层指标计时与撤销记录；内部按类型分发到文件/Shell/UIA/截图/OCR/剪贴板等；演练模式与点击守卫在此拦截。
5. 审计日志只记动作类型与大小，不记内容；结果以 `{"ok": ..., ...}` 返回，错误统一 `{"ok": false, "error": "..."}`。

## 安全边界

- 只绑回环/Tailscale 内网地址，默认拒绝公网绑定；不暴露公网。
- 默认只读，write/shell/gui/unsafe 默认关且逐次确认；白名单外路径一律 403。
- 密钥自动生成、本地保存、可轮换；零密码指用户不用输 PIN，密钥是防冒充的暗号。
- MCP 入口不暴露确认批准与管理端点，客户端不能自批。
- 浮标、回看缓冲、按住说话默认关，启用需用户同意。
- 预算/回看/绑定密钥/精确点击已接主流程并实机验证；低层钩子双击 Esc 真实输入待用户配合验证。

## 测试

`agent/` 下：test_agent（端到端）、test_bugfix（对抗审查回归）、test_enhancements、test_round2、test_wiring、test_mcp、test_first_run、test_metrics_detail、test_structure（模块结构冒烟），共 241 项。`center/` 下：test_app_scan、test_bugfix、test_floatball_annotation、test_floatball_detail、test_floatball_drag、test_floatball_wiring、test_shortcuts、test_structure_smoke，共 55 项（需 PySide6，offscreen 运行）。
