---
name: Bug 报告
about: 报告一个可复现的问题
title: "[Bug] "
labels: bug
assignees: ""
---

<!--
提交前请注意（重要）：
- 不要粘贴任何密钥：agent-key.txt 内容、X-Key、绑定密钥、API Key 一律不要贴。
- 不要粘贴日志文件内容（agent-audit.jsonl、agent-actions.log、看门狗告警日志等）
  和配置文件全文（config.json 可能含你的目录路径与绑定地址）。
- 需要贴报错时，只贴脱敏后的关键行：去掉密钥、个人路径、IP/Tailscale 地址、
  文件名等个人信息。怀疑密钥已泄露，先在控制中心一键轮换，再来提 issue。
- 安全漏洞不要开公开 issue，请按 SECURITY.md 私下报告。
-->

## 问题描述

<!-- 一句话说清发生了什么、期望发生什么。 -->

## 复现步骤

1.
2.
3.

## 实际结果与报错

<!-- 脱敏后的关键报错行 / 错误码（如 403 permission_disabled:unsafe）。不要贴密钥和日志全文。 -->

## 环境

- Muse PC Suite 版本（控制中心总览或 `/health` 的 version，如 v0.9）：
- 部署方式：exe 便携包 / 源码 / Muse 按 SKILL.md 部署
- Windows 版本：
- Python 版本（源码部署时，如 3.12）：
- 连接方式：回环 / Tailscale / 局域网
- 出问题时开启的权限档：read / write / shell / gui / unsafe

## 其他

<!-- 截图请先遮住个人路径、项目名、密钥与通知内容再上传。 -->
