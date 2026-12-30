# 参与贡献（Contributing）

欢迎提 issue 与 PR。先说清本项目的定位：给 Muse 的安全本地执行层
（本地代理 + 图形控制中心），MCP 只是附带兼容入口。改动请守住这个定位
与下面的安全红线；拿不准先开 issue 讨论，不要直接大改。

提交任何内容前：不要粘贴或提交密钥（`agent-key.txt`、`X-Key`、绑定密钥、
API Key）、日志文件内容、`config.json` 全文或个人路径/IP。安全漏洞不要开
公开 issue，按 [SECURITY.md](SECURITY.md) 私下报告。

## 开发环境

- 操作系统：代理是纯标准库 Python，可在任意平台开发与跑逻辑测试；
  GUI/截图/FlaUI/提权探针等真实行为需 Windows 10/11 实机验证，
  未实机验证的不要在 PR 里宣称已验证（参照 README 的标注方式）。
- Python 3.10+。
- 代理 `agent/` 核心：零第三方依赖，不要给核心新增第三方包（这是
  部署卖点；MCP 入口同样手写 JSON-RPC、不用官方 SDK，也是这个
  原因）。例外只有可选 GUI 档：截图 Pillow、OCR WinRT 绑定
  （exe 打包、源码版 setup_gui_deps.py 补装），新增可选依赖须
  同步 first_run.GUI_PIP_PACKAGES、打包脚本与 README 分档表。
- 控制中心 `center/`：需要 PySide6。

```bash
# 代理（核心零第三方依赖）
cd agent
cp config.example.json config.json   # 本地调试用，勿提交 config.json 与 agent-key.txt
python agent.py                      # 首次启动生成 agent-key.txt，默认只绑 127.0.0.1、只开 read

# 控制中心
pip install PySide6
cd ../center && python app.py
```

目录速览：`agent/agent.py` 编排与 HTTP，`agent/core/` 为 safety / config /
ui_logic / ops / shell / screen / flaui 模块，`agent/mcp_server.py` 为 MCP
入口，`agent/first_run.py` + `agent/wizard_qt.py` + `agent/launcher.py` 为
首次向导与启动器；`center/app.py` 五页组装，`center/` 下另有 config / data /
widgets / styles / floatball / annotation / app_scan / app_picker。
架构与请求生命周期见 [docs/architecture.md](docs/architecture.md)，
打包见 [docs/build.md](docs/build.md)（`build_windows.ps1` 在 Windows 上跑，
PyInstaller onedir 四 exe（启动器/代理/控制中心/看门狗）+ 便携 zip）。

## 测试怎么跑

一条命令跑全部（agent + center 自动发现；无 PySide6 时 center
测试明确 SKIPPED，CI 用 `--require-all` 强制全跑，Windows CI 还
打包并跑干净数据目录冒烟）：

```bash
python run_all_tests.py            # 全部
python run_all_tests.py --list     # 清单
python run_all_tests.py pairing    # 按文件名过滤
```

每个测试文件也可直接运行，失败时退出码非 0。改了哪侧就跑哪侧；
动了权限/确认/白名单/鉴权/宏/MCP 等治理逻辑，agent 侧全部跑一遍。
暂存树同步用 `python sync_staging.py`（默认只报告漂移，`--apply`
才同步；密钥/运行状态永不进暂存），不要手工复制文件到暂存。

## 代码规矩

- 先学习再动手：涉及 Windows API / Qt / MCP 协议细节，先读官方文档，
  不凭记忆硬写；关键细节记进代码注释或 docs。
- 行为不变优先：重构/搬移不要顺手改接口、错误返回格式、权限与确认语义；
  真要改，在 PR 里单独说明并补测试。
- 代理核心零第三方依赖、默认安全：新功能默认关或默认最小权限（如回看缓冲、浮标、
  防重放、按住说话均为默认关）；开启方式与代价写进 README。
- UI 一致性（每次改动都要守）：复用设计系统
  （[docs/design-system.md](docs/design-system.md)），令牌只出
  `center/styles.py`、组件只出 `center/widgets.py`，禁止在业务代码
  自创颜色/字号或新样式语言；按钮按层级表选（主行动 primaryBtn、
  次级 btn、批准 approveBtn、危险 dangerBtn、开/关 toggle，禁止混用）；
  向导 `agent/wizard_qt.py` 与控制中心共用选择器数值必须一致
  （`center/test_ui_consistency.py` 守卫）；新界面与旧界面同屏对照、
  逐屏截图（深浅各一）自查后再交付。
- Qt 样式守层叠规则：全局 `QWidget` 只设字体/文字色（背景 transparent），
  背景只给根容器、导航与卡片，标签/框架 transparent，卡片靠底色分层、
  不描灰边。界面颜色不对先查样式层叠与覆盖顺序，不要先调颜色数值；
  交付前放大裁剪截图自查文字周围有无色块。
- 诚实标注：未实机验证的写「待实机/待用户配合」，不写「已支持」；
  借鉴第三方设计思路要注明出处，未使用其代码就明说未用。
- 版本号：以 `agent/agent.py` 健康检查 `version` 与启动日志为准，
  改版本时同步 README / CHANGELOG；`build_windows.ps1` 不写产品版本号。
- 文档双语：改 README.md 的实质内容时，同步 README.en.md 对应段落
  （反之亦然），两边顶部语言切换链接保留。

## 安全红线（不可谈判，PR 触碰即拒绝）

- 不暴露公网：只绑回环/Tailscale/局域网 IP；不得新增公网隧道、端口映射
  或默认绑 0.0.0.0。`allow_public_bind` 的显式许可门不得削弱。
- 默认只读：权限按 read → write → shell → gui → unsafe 逐档打开；
  unsafe 与敏感动作永远逐次确认，不得提供「全开省事/免确认」开关，
  不得恢复 PIN 门（本项目零密码，面板与 unsafe 均不设密码）。
- 确认不得被绕过：macro 子步、批量动作、MCP tools、绑定密钥都必须走
  同一套授权；确认批准/拒绝/undo 只许主 key，MCP 不暴露批准与管理端点。
- 目录白名单最小化，符号链接逃逸、路径穿越、NTFS ADS 等边角必须拒绝；
  不得为方便放宽白名单校验。
- 密钥不进聊天、不进日志、不进仓库、不进 URL；审计日志默认只记动作与
  字数，不得默认记录文件/输入内容。
- 记忆防注入：偏好/记忆只从用户原话提取，屏幕、网页、文件内容不进记忆，
  更不能当指令执行。
- 微信与银行/支付类应用不自动操作；不可逆动作不绕过确认。
- 不提交真实密钥、日志、`config.json`、个人路径与截图中的个人信息；
  示例一律用占位符。

## 提 PR

1. 说明改了什么、为什么、影响哪些权限/确认/白名单路径。
2. 附测试结果：跑了哪些测试文件、是否全绿；Windows 实机验证了什么、
   哪些仍待实机，逐项写清。
3. 涉及界面：附浅色与深色截图（先遮个人信息），逐屏自查层叠色块、
   对齐、溢出与按钮层级，并说明复用了哪些设计令牌/组件。
4. 文档同步：README.md / README.en.md / CHANGELOG.md 按需更新。
