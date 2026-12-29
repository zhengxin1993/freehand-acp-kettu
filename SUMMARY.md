# 修改总结：Kettu 通过 ACP 接入 Freehand（含模型选择、会话管理、Windows 兼容）

## 1. 现状与问题

Freehand 0.1.6 的 `freehand/acp.py` 中 `Server.dispatch` 仅处理：

```
initialize, session/new, session/load, session/prompt, session/cancel
```

`session/new` 只返回 `{"sessionId": ...}`，没有 `configOptions`；`session/set_model` 与 `session/set_config_option` 均返回 `-32601 Method not found`。

Kettu 的 ACP 客户端支持 `configOptions` 模型下拉：
- `session/new` / `session/load` 响应里的 `configOptions` 中，`category: "model"`、`type: "select"` 会变成 Model 选择器；
- 用户切换时先调用 `session/set_config_option`（`{sessionId, configId: "model", value}`），若返回 `-32601` 则回退 `session/set_model`（`{sessionId, modelId}`），并用响应里的 `configOptions` 更新当前值。

Windows 上的额外问题：
1. Freehand 0.1.6 的 `cli.windows_problem("acp")` 明确提示 `freehand acp` 在原生 Windows 不可用（需要 Unix sockets / AF_UNIX），需在 WSL2 中运行 Freehand。
2. Freehand 的 `acp.py` 与 `acp_mcp.py` 使用 `select.select` 与 `socket.AF_UNIX`；桥接器不能再依赖 Windows 上不支持管道的 `select.select`。
3. Kettu 插件沙盒（QuickJS）没有 `__dirname`，相对路径 `./sh.kettu/acp-bridge.py` 会随工作目录变化而失败；此前 macOS 通过 `process.run` 查找安装目录下脚本，但命令写死了 macOS 路径。

## 2. 方案

新增跨平台 `sh.kettu/acp-bridge.py`，由插件注册为 ACP agent 入口进程，再拉起真正的 `freehand acp` 子进程：

- 对 `initialize`、`session/prompt`、`session/cancel`、`session/update` 以及其它所有消息：**原样双向转发**（保持 JSON-RPC id 与流式通知顺序）。
- 对 `session/new`、`session/load`：先转发给 `freehand acp`，拿到 `sessionId` 后读取 `$FREEHAND_HOME/sessions/<sid>/config.json` 中的当前 `model`，在响应里补上 `configOptions`：
  ```json
  {
    "type": "select",
    "configId": "model",
    "name": "Model",
    "category": "model",
    "currentValue": "<当前模型>",
    "options": [{"value": "<model id>", "name": "<显示名>"}, ...]
  }
  ```
- 模型列表来源：读 `~/.freehand/config.json` 的活动网关 `gateway.api_base` 与 `gateway.api_key_env`，请求 `<api_base>/models`，取 `data[].id` / `display_name`；失败时回退到当前模型 + 内置默认模型列表。
- 对 `session/set_config_option`（`configId == "model"`）与 `session/set_model`：校验 `sessionId` 和 `modelId`，更新 `$FREEHAND_HOME/sessions/<sid>/config.json` 的 `model` 字段（并按 `session.gateway_route` 同步 `provider` / `api_base` / `auth`，按 `/v1/models` 元数据更新 `context_window`），返回新的 `configOptions`。这与 Freehand 自身 `/model` 命令写入同一份配置。
- Freehand 0.1.6 的 `Agent` 只在 `session/new` / `session/load` 时从 `config.json` 读取一次模型（`acp.py` 的 `Conversation` 持有 `Controller`/`Agent`，`session/prompt` 不会重载配置），所以只改文件无法让已运行的 ACP 进程换模型。v0.3.2 在 `set_model` 时把会话标记为 dirty，在下一次 `session/prompt` 前由桥接器重启 `freehand acp` 子进程、重发 `initialize` 并对所有已打开会话执行内部 `session/load`（期间屏蔽 `session/update` 重放通知），再转发原 prompt。
- 跨平台 stdio：macOS/Linux 与 Windows 均使用两个守护线程逐字节读 stdin/stdout 并按 `\n` 切分 JSON-RPC 消息，完全避开 Windows 管道不支持 `select.select` 的问题；stdout 优先写 `sys.stdout.buffer`，没有 buffer 时回退为文本写入。

## 3. 插件改动清单（v0.3.1）

### v0.3.2（修复模型切换不生效）

| 文件 | 改动 |
|---|---|
| `sh.kettu/acp-bridge.py` | 记录 `initialize` 参数与所有已打开会话参数；模型切换后标记 dirty，`session/prompt` 前重启 `freehand acp` 子进程并内部 `session/load` 重载会话；用 generation 区分旧子进程读取线程，内部重放通知不转发给 Kettu；切换时按 `/v1/models` 同步 `context_window` |
| `sh.kettu/main.js` | 同步内嵌 Base64 桥接器与 `plugin.json` 版本号 `0.3.2` |

| 文件 | 改动 |
|---|---|
| `sh.kettu/acp-bridge.py` | 跨平台桥接器：补齐模型列表与切换；移除 `select.select`；POSIX 用 `start_new_session` + `killpg`，Windows 用 `CREATE_NEW_PROCESS_GROUP \| CREATE_NO_WINDOW` + `terminate/kill` |
| `sh.kettu/main.js` | 内嵌 Base64 编码的桥接器源码；注册时通过 `process.run` 以选定 Python 解释器把桥接器写到 `~/.freehand/acp-bridge.py`（Windows 即 `%USERPROFILE%\.freehand\acp-bridge.py`），返回绝对路径传给 `agents.register`；传入 `FREEHAND_ACP_COMMAND`、可选 `MAGPIE_GATEWAY_KEY`；设置变化自动重新注册 |
| `plugin.json` | 版本 `0.3.0`；`agents.register`、`background`、`process.run` 权限；`command`、`gatewayKey`、`python` 设置（Windows 可填 `python` 或 `python.exe` 完整路径） |
| `test/plugin.test.mjs` | 断言内嵌桥接器已通过 `process.run` 写入、环境变量与自定义命令/解释器生效 |
| `README.md` | 说明 Windows 用法与 WSL2 前置条件 |
| 其他会话修复合并 | 桥接器返回 `id` 与完整 JSON-RPC 响应；`model_option` 同时带 `id` 和 `configId`；合法 provider 映射（`openai-responses` / `openai-chat` / `anthropic` / `copilot`）与旧非法 provider 规范化；`session/load` 对 `Invalid session or MCP configuration.` 自动重试一次 |

### v0.4.0（补齐其它 ACP 接入能力）

在 `initialize` 响应里补充 `agentCapabilities.sessionCapabilities`：`list`、`delete`、`close`、`fork`、`resume`、`title`，以及 `agentCapabilities.auth.status`，让 Kettu 启用对应 UI 与方法调用。新增实现：

- `session/list`：扫描 `$FREEHAND_HOME/sessions`，从 `config.json`、`session.json`、`.state/meta.json` / `messages.json` 生成 `sessionId`、`cwd`、`title`、`updatedAt`，支持 `cwd` 过滤、`cursor` 数字分页与 `archived` 过滤，跳过 `.trashed-at` 及非法/符号链接目录。
- `session/close`：向子进程发送 `session/cancel` 取消进行中的 prompt，清理桥接器中的会话、模型、prompt 用量与 dirty 状态，不删除磁盘历史；未知会话返回 `-32002`。
- `session/delete`：先 close，再严格校验 `sessionId` 并 `shutil.rmtree` 对应会话目录（防路径逃逸与符号链接）。
- `session/fork`：复制源会话目录到新 ID（Freehand 命名格式），更新 `session.json` 的 `id` 与标题（`… (branch)`），再让子进程 `session/load` 新会话并返回 `{sessionId, configOptions}`；Kettu 随后可按 ACP 流程加载分支历史。
- `session/resume`：映射到子进程 `session/load` 并补齐 `mcpServers`/`additionalDirectories` 默认值，复用 provider 规范化与 `configOptions` 注入。
- `session/set_title`：写入 Freehand 会话的 `session.json`（`title` 字段），返回 `{title}`；`auth/status` 返回 `{}` 表示网关认证无需额外交互。
- `session/new` / `session/load` 默认补齐 `mcpServers: []`、`additionalDirectories: []`，兼容严格校验参数的 Freehand ACP 子进程；`initialize` 改为 `call_child` 后回包，遵守「仅转发无 waiter 的消息」规则，避免双响应。

### v0.4.1（补齐完整 ACP 能力面 + 修复错误响应缺 id）

在 v0.4.0 基础上，把 ACP 协议中已定义、当前 Kettu 版本尚未主动调用但面向未来兼容的方法全部实现并声明能力位，同时修复会话状态/归档错误响应漏带请求 `id` 导致的客户端挂起。

- `initialize` 的 `agentCapabilities.sessionCapabilities` 增加声明 `options`、`status`、`archive`；新增 `agentCapabilities.quota` 与 `agentCapabilities.providers`，使客户端能探测这些能力。
- `auth/status` 返回符合 schema 的 `{state: "not_required", accounts: []}`（原先返回 `{}`，客户端会忽略）。
- 新增 `logout`、`quota/status`（`{pools: []}`）、`providers/list`（返回网关 provider，含 `apiType`/`baseUrl`/`current`）、`providers/set`、`providers/disable`。
- 新增 `session/options`：返回模型 `configOptions`，支持按 `sessionId` 取当前会话模型。
- 新增 `session/status`：会话在桥接器中打开返回 `open`，磁盘存在返回 `saved`，否则返回 `-32002`。
- 新增 `session/archive` / `session/unarchive`：用会话目录下 `.archived` 标记文件实现；archive 前先取消进行中的 prompt；`session/list` 支持 `archived` 过滤（`exclude` 默认 / `include` / `only`），归档会话在结果中带 `archived: true`。
- **修复**：`session/status`、`session/archive`、`session/unarchive` 的错误分支原先发送裸 `rpc_error()`，未带请求 `id`，违反 JSON-RPC，客户端会一直等待匹配响应而挂起；现统一改为 `rpc_reply(rid, rpc_error(...))`。

## 4. 验证结果

| 检查 | 结果 |
|---|---|
| 跨平台桥接器 `py_compile` | 通过 |
| 桥接器本地端到端（无 `select` 版本） | `initialize` OK；`session/new` 返回模型列表；`session/set_config_option` 写回 `config.json`；`session/prompt` 返回 `end_turn` |
| 会话管理端到端（mock + 真实 `freehand acp`） | `session/list` 分页/过滤/排序、`session/load`、`session/resume`、`session/fork`、`session/set_title`、`session/close`、`session/delete`、非法 `sessionId` 与 `-32002` 均通过 |
| 模型切换端到端（mock `/v1/models` + `/v1/responses`） | 修复前 `/v1/responses` 仍收到旧模型 `model-a`；修复后收到 `model-b`；多会话并行、连续切换、`session/load` 后切换均通过，重放通知未泄漏 |
| `node --test`（内嵌桥接器版） | 2/2 通过 |
| `plugin/` 自洽性 | 仓库中的 `plugin/` 为可直接发布的完整插件 |

## 5. 仍不支持 / 注意事项

- 原生 Windows 上运行 `freehand acp` 本身需要 WSL2：Freehand 0.1.6 的 `windows_problem("acp")` 明确提示需要 Unix sockets；桥接器与模型选择逻辑跨平台，但真正的 `freehand acp` 子进程需由 WSL2 提供。若桥接器在 Windows 侧读写 `~/.freehand`，而 Freehand 在 WSL2 里读写自己的 `~/.freehand`，两者需共享同一目录（例如用同一个 `FREEHAND_HOME` 或将 Windows 的 `%USERPROFILE%\.freehand` 链接/挂载到 WSL2 的 `~/.freehand`），否则切换模型写入的配置不会被 WSL2 中的 Freehand 读到。
- Freehand 不提供权限模式切换；`session/fork` 复制完整历史，不支持指定消息位置分叉。
- Kettu 的审批弹窗不可用（ACP 不是权限层，Freehand 直接以当前用户权限执行）。


## 6. 卸载

卸载时先在 Kettu **Marketplace > Installed > Freehand ACP** 点 **Uninstall** 移除扩展条目，再删除本插件生成的 `~/.freehand/acp-bridge.py`（Windows 为 `%USERPROFILE%\.freehand\acp-bridge.py`）。Freehand 自身的数据（`config.json`、`sessions/`、`auth.json`）一律不动。
