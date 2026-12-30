# MCP 接口

本项目主要给 Muse 用：Muse 经内网 HTTP 直接调用 agent，不需要 MCP。
`mcp_server.py` 是附带的 MCP 兼容入口（stdio 传输），让其他 MCP 客户端
（Claude Code、Cursor、DeepSeek Harness 等）也能接同一套安全治理。
mcp_server.py 本身零第三方依赖：只需 Python 3，不用 pip 装任何包
（代理的截图/OCR/UI 控件点击为可选档，依赖见 README「GUI 能力分档」）。

安全模型不变：MCP 只是新入口。每次工具调用都转发给 `agent.py`，目录白名单、
权限分档、逐次确认、审计日志、演练模式、撤销全部原样生效。需要确认的动作
返回 `status: pending_confirmation` 且**不会执行**，必须由人在控制中心批准——
批准动作故意不暴露为 MCP 工具，防止客户端自己批自己。密钥轮换、权限修改、
关机等管理端点同样不暴露。

## 环境变量

| 变量 | 说明 | 默认 |
|---|---|---|
| `MUSE_AGENT_URL` | agent 地址 | `http://127.0.0.1:8101` |
| `MUSE_AGENT_KEY` | agent 密钥（推荐在客户端配置的 env 里填） | — |
| `MUSE_AGENT_KEY_FILE` | 密钥文件路径 | 与 `mcp_server.py` 同目录的 `agent-key.txt` |

密钥只走 `X-Key` 请求头，不进 URL、不进日志。

## 暴露的工具

`pc_health`、`pc_selfcheck`、`pc_metrics`、`pc_list_files`、`pc_read_file`、
`pc_write_file`、`pc_exec`、`pc_screenshot`（返回图片内容）、`pc_ui_windows`、
`pc_ui_tree`、`pc_ui_click`、`pc_ui_wait`、`pc_launch`、`pc_clipboard_get`、
`pc_clipboard_set`、`pc_ocr`、`pc_confirmations`、`pc_undo`。

## 使用场景

主场景：Muse 用户装好 agent + 控制中心，Muse 直接经内网调用，
无需任何 MCP 配置。下面的片段只在你想让其他 MCP 客户端也接入时才需要。

## 其他 MCP 客户端配置示例（次要）

把 `<AGENT_DIR>` 换成 agent 所在目录，`<YOUR_AGENT_KEY>` 换成 `agent-key.txt`
里的密钥（或删掉 `MUSE_AGENT_KEY` 一行，让它读同目录密钥文件）。

### Claude Code（`.mcp.json` 或 `claude mcp add`）

```json
{
  "mcpServers": {
    "muse-pc": {
      "command": "python",
      "args": ["<AGENT_DIR>/mcp_server.py"],
      "env": {
        "MUSE_AGENT_URL": "http://127.0.0.1:8101",
        "MUSE_AGENT_KEY": "<YOUR_AGENT_KEY>"
      }
    }
  }
}
```

### Cursor（`.cursor/mcp.json`）

```json
{
  "mcpServers": {
    "muse-pc": {
      "command": "python",
      "args": ["<AGENT_DIR>/mcp_server.py"],
      "env": {
        "MUSE_AGENT_URL": "http://127.0.0.1:8101",
        "MUSE_AGENT_KEY": "<YOUR_AGENT_KEY>"
      }
    }
  }
}
```

### DeepSeek Harness（DSH，MCP 客户端配置）

```json
{
  "mcpServers": {
    "muse-pc": {
      "command": "python",
      "args": ["<AGENT_DIR>/mcp_server.py"],
      "env": {
        "MUSE_AGENT_URL": "http://127.0.0.1:8101",
        "MUSE_AGENT_KEY": "<YOUR_AGENT_KEY>"
      }
    }
  }
}
```

> 三种客户端的配置结构一致（`command` + `args` + `env`），只是配置文件位置不同；
> DSH 的确切配置位置以其当前版本文档为准，接入时在实机上核对。

## 测试

```bash
python3 test_mcp.py   # 端到端：起 agent + MCP server，验证确认拦截与鉴权
```
