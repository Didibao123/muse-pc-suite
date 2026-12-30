# 打包说明：点击就用的 Windows 软件

> 状态：打包流水线已写好并在 Linux VM 上测过逻辑；**exe 本体待在
> Windows 实机打包验证**（VM 打不出 Windows exe，不要把本文当已验证）。

## 用户双击后发生什么

1. 双击 `MusePCSuite.exe`（启动器，单实例，重复双击不会开第二份）。
2. 首次运行向导自动完成：生成密钥文件（已有绝不覆盖）、写默认
   config（只读权限、写/命令/GUI/unsafe 逐次确认、白名单默认
   `文档\MusePCSuiteFiles`、不绑公网、端口被占自动顺延）、
   检测 Tailscale（有则绑其内网 IP，没有则绑 127.0.0.1 并给出
   安装引导）、显示连接地址与密钥文件位置，可勾选开机自启
   （启动文件夹方式，免管理员；也支持计划任务方式）。
3. 启动器拉起代理（后台最小化）+ 看门狗（健康检查连续失败自动
   重启代理，`--no-watchdog` 可关）+ 控制中心（可见面板，含托盘），
   日志落数据目录；关启动器先停看门狗、再请代理退出、回收子进程。
   向导/启动输出会报告 GUI 能力分档（截图/OCR/UI 控件点击各自
   是否可用及补装方法）。
4. 数据目录默认 `%LOCALAPPDATA%\MusePCSuite`（免管理员）；
   可用环境变量 `MUSE_PC_SUITE_HOME` 改到任意盘（如 E 盘）。

零密码：没有 PIN/密码门。安全靠白名单 + 权限分档 + 逐次确认 +
审计日志；unsafe 按审批模式（逐条/会话/全部允许），首次运行不默认开 write/shell/gui。

## 打包（Windows 上一条命令）

前置：Python 3.10+（勾选 Add to PATH）。PyInstaller、PySide6、
Pillow 与 WinRT OCR 绑定脚本会自动 pip 安装；Pillow/WinRT 打进
MusePCAgent.exe，干净环境双击即有截图/OCR。UI 控件树/按控件
点击需外部 FlaUI 桥进程（127.0.0.1:8100，独立 .NET 组件、
本仓库无源码），不打包、需另行部署；缺失时 ui_* 明确报错，
其余功能不受影响。

```powershell
powershell -ExecutionPolicy Bypass -File build_windows.ps1
```

产物：`dist\MusePCSuite\`（四个 exe 同目录：启动器/代理/控制中心/看门狗）+
`dist\MusePCSuite-portable.zip` + `dist\SHA256SUMS.txt`。
脚本带前置检查、失败即停、产物存在与大小校验。

## 选型取舍：onedir 而非 onefile

- onedir：启动快（不每次解压临时目录）、杀软误报率低、增量更新
  方便；代价是文件夹体积大（PySide6 约百 MB 级）、须整包分发。
- onefile：单个文件好看，但启动慢、临时解压行为最容易触发杀软
  启发式拦截。点击就用的体验优先，选 onedir + zip 分发。

## 常见问题

- **SmartScreen「未知发布者」**：exe 未做代码签名（签名证书要钱
  要主体），Windows 会拦一下：点「更多信息 → 仍要运行」。这是
  所有未签名开源软件的共同待遇；介意的话用源码版自己打包，
  产物校验和在 SHA256SUMS.txt。
- **杀软误报**：PyInstaller 打包的程序偶发误报。源码全公开、
  可自行打包复现；误报时把文件加入白名单或改用源码版。
- **Muse 连不上**：确认 Tailscale 已登录同一账号且连接中；
  向导显示的地址应为 100.x 内网 IP，不是 127.0.0.1。
- **端口被占**：首次运行自动顺延（8101 起），以向导/控制中心
  显示的地址为准。

## 实机打包验证清单（回宿舍后）

1. Windows 电脑上跑 `build_windows.ps1 -SmokeTest`，确认四 exe 与
   zip 产物，且干净数据目录冒烟通过（代理健康 + 杀代理后看门狗
   自愈；注意 Windows 端口 TIME_WAIT 可能让自愈等待更久）。
2. 双击 `MusePCSuite.exe`：向导出现、密钥/config 生成、控制
   中心显示已连接。
3. 只读调用成功；写调用被确认拦截；重复双击不启第二份。
4. 勾选自启后注销重登，确认自动启动；关启动器子进程全回收。
