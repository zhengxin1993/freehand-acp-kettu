# Freehand ACP

把 Freehand CLI（`freehand acp`，ACP v1 stdio）接入 Kettu 作为一个智能体，并通过一个小型 Python ACP 桥（`sh.kettu/acp-bridge.py`）补齐模型选择与会话管理，无需修改 Freehand 或 Kettu 本体。

## 前置条件

- 安装 Freehand：`uv tool install freehand-ai`（或 `pipx install freehand-ai`），并用 `freehand login` 登录。
- 运行桥接器需要 Python 3。若 `python3` 不在 PATH 中，请设置 **Python executable**。
- 若 `freehand` 不在 PATH 中，请在 **Freehand executable** 里填写其路径（默认值就是 `freehand`）。
- 如果你的网关需要 API Key，请填写 **Gateway API key** 密钥；Kettu 会从插件注册的智能体环境中剥离凭据。

## 用法

在 Kettu 新建会话的智能体菜单里选择 **Freehand**，再在会话的模型选择器里挑选模型。桥接器从 Freehand 当前网关（`/v1/models`）读取模型列表，并把切换写入 Freehand 会话的 `config.json`。由于 Freehand 的 ACP 进程只在打开会话时读取该文件，桥接器会在下一次发消息前重启 `freehand acp` 子进程并重载已打开的会话，从而让所选模型真正生效。

桥接器还会把 token 用量和所选模型的上下文窗口上报给 Kettu，让会话面板显示已用/上限比例与成本。

## 会话管理

桥接器基于 Freehand 的会话目录（`~/.freehand/sessions/`）实现并声明 `session/list`、`session/resume`、`session/close`、`session/delete`、`session/fork` 与 `session/set_title`：Kettu 可以列出、恢复、重命名、关闭、删除和分叉 Freehand 会话。删除会移除对应的 Freehand 会话目录；关闭只释放当前 ACP 会话，不删除历史。

## 限制

Freehand 没有权限/模式选择器，因此模式切换不可用。ACP 不会增加审批层，命令会以你当前的权限运行。分叉复制源会话的完整历史，不支持从中间某条消息处分叉。

一个面向 [Kettu](https://www.kettu.sh) 的插件。已发布到 Kettu 市场；在 **Marketplace** 中安装，修改后在插件页面按 **Reload**。插件指南见 <https://www.kettu.sh/docs/plugins/>。
