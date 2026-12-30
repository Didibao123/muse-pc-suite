# 代码签名与自动更新（材料清单）

现状：exe 未签名，Windows SmartScreen 会提示未知发布者，需用户
手动「仍要运行」。更新检查已实现（只提示不自动安装）；仓库
发布后在配置填 `update_repo: owner/name` 即可比对 GitHub
Releases 最新版。

## SignPath Foundation 免费签名申请清单

SignPath Foundation 为开源项目提供免费代码签名（MuseLink 已
申请同路线）。申请前准备：

- [ ] GitHub 公开仓库（源码、许可证 MIT、README 齐全）
- [ ] 发布流程可复现：GitHub Actions 构建 exe 并产出工件，
      签名在 CI 中经 SignPath 完成（不在本地手工签）
- [ ] 代码签名政策文件 CODE_SIGNING_POLICY.md：谁可批准发布、
      构建来源、签名范围（exe/安装包）
- [ ] 项目主页/README 说明签名由 SignPath Foundation 提供
- [ ] 维护者身份与联系方式（申请表要求）
- [ ] 发布工件命名与版本号规则（与 CHANGELOG 一致）
- [ ] 申请通过后：CI 接入 SignPath、验证签名链、更新 README
      下载说明（SmartScreen 提示随信誉积累逐渐消失）

注意：签名解决「发布者可信」提示，不等于免杀毒误报；新签名
证书初期仍可能弹 SmartScreen，靠下载量与时间积累信誉。

## 自动更新口径

- 只检查、只提示，永不静默下载安装（update_policy:
  notify_only / disabled，无 auto）。
- 检查失败不影响使用，文案如实说明。
- 覆盖安装保留配置与令牌（数据目录与程序目录分离）。
