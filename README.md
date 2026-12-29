# Freehand ACP（Kettu 插件）

把 `freehand acp`（ACP v1 stdio）接入 Kettu 作为一个智能体，支持模型选择与切换、完整 ACP 会话管理（列表/恢复/关闭/删除/分叉/重命名/状态/归档）、token 用量与上下文窗口上报，并补齐 auth、quota、providers 等 ACP 方法。插件脚本与内嵌的 Python 桥接器跨平台，同时支持 macOS 与 Windows。

插件发布在 Kettu 市场：在 **Marketplace** 中搜索 **Freehand ACP** 安装即可。

## 背景与结论

- Freehand 自带 `freehand acp`，但只实现了 `initialize`、`session/new`、`session/load`、`session/prompt`、`session/cancel`，没有 `configOptions` 模型下拉、会话管理或用量上报。
- Kettu 内置 ACP 客户端支持标准 `configOptions` 模型选择，切换时调用 `session/set_config_option`（失败回退 `session/set_model`）。
- 因此不改 Kettu 本体、不改 Freehand 安装包，在插件里加一层 ACP stdio 桥接器即可补齐这些能力。

## 目录内容

| 文件 | 说明 |
|---|---|
| `plugin/plugin.json` | 插件清单：名称、版本、许可、权限与设置 |
| `plugin/sh.kettu/main.js` | 插件脚本：把 Freehand 注册为 Kettu 智能体 |
| `plugin/sh.kettu/acp-bridge.py` | ACP 桥接器：模型选择、用量与上下文窗口、会话列表/恢复/关闭/删除/分叉/标题 |
| `plugin/sh.kettu/freehand-logo.svg` | 图标源文件 |
| `plugin/assets/icon.png` | 市场图标（512×512） |
| `plugin/README.md` / `plugin/README.zh-CN.md` | 插件页面正文（英文 / 中文） |
| `plugin/.kettu/listing.json` | 市场条目的名称、描述、标签与示例 |
| `plugin/test/plugin.test.mjs` | 针对内嵌桥接器的单元测试 |
| `SUMMARY.md` | 技术细节、跨平台改动、协议流程与验证结果 |

## 前置条件

- 已安装 Freehand 并登录：`uv tool install freehand-ai` + `freehand login`。
- 本机有 Python 3（macOS 默认 `python3`；Windows 设置 `python` 或 `python.exe` 完整路径）。
- 若网关需要 API Key，在插件的 **Gateway API key** 密钥设置里填写（Kettu 启动 agent 时会剥离凭据类环境变量）。

## 使用方式

在 Kettu 新建会话时选择 **Freehand**，即可在会话的模型选择器里看到 Freehand 网关 `/v1/models` 的模型列表；切换后会写入 Freehand 会话的 `config.json`，并在下一轮 prompt 前重启 `freehand acp` 子进程、重新加载已打开会话（屏蔽重放通知），确保新模型真正生效。桥接器还会把 token 用量与所选模型的上下文窗口上报给 Kettu，并支持从 Kettu 的会话列表中恢复、重命名、关闭、删除、分叉、查询状态、归档/取消归档 Freehand 会话，同时补齐 `auth/status`、`logout`、`quota/status`、`providers/*` 等 ACP 方法，面向未来客户端兼容。

## Windows 说明

- 桥接器自身（Python 3）在 Windows 原生运行：`main.js` 通过 `process.run` 将内嵌的 `acp-bridge.py` 以 Base64 写到 `~/.freehand/acp-bridge.py`（Windows 上即 `%USERPROFILE%\.freehand\acp-bridge.py`），再以 `python` 或插件设置里指定的解释器启动，传入桥接脚本绝对路径；避开 Kettu 插件沙盒没有 `__dirname`、相对路径随工作目录变化的问题。
- 桥接器不依赖 `select.select`：改用线程逐字节读取 stdio 管道（在 Windows 上 `select` 不支持管道），并使用 `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` 启动子进程，退出时按平台结束子进程。
- 注意：`freehand acp` 本身在原生 Windows 上不可用（需要 Unix sockets）。插件设置里的 **Freehand executable** 应指向 WSL2 里的 `freehand`（例如 WSL 路径或可由 Windows 启动的 wrapper）；桥接器与模型列表/切换逻辑仍按 Windows 侧配置运行。若 `freehand` 命令实际在 WSL2 中，请把 `~/.freehand` 与 WSL2 的 `~/.freehand` 指向同一位置，或在插件设置里为桥接器指定共享的 `FREEHAND_HOME`（见 `SUMMARY.md`）。

## 已知限制

- Freehand 没有权限模式选择器，因此 Kettu 的模式切换不可用；分叉仅支持复制源会话的完整历史，不支持指定消息位置。
- ACP 不是权限层：Freehand 仍以当前用户权限执行命令，不接 Kettu 的审批弹窗。

## 开发

改动插件源码后，在 Kettu **Marketplace > Installed > Freehand ACP** 页面按 **Reload** 加载。运行测试：

```bash
cd plugin
npm install --no-save @kettuai/plugin-api
node --test
```

插件指南见 <https://www.kettu.sh/docs/plugins/>。
