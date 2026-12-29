# Freehand ACP

把 Freehand CLI（`freehand acp`，ACP v1 stdio）接入 Kettu 作为一个智能体，并通过一个小型 Python ACP 桥（`sh.kettu/acp-bridge.py`）支持模型选择。

## 前置条件

- 安装 Freehand：`uv tool install freehand-ai`（或 `pipx install freehand-ai`），并用 `freehand login` 登录。
- 运行桥接器需要 Python 3。若 `python3` 不在 PATH 中，请设置 **Python executable**。
- 若 `freehand` 不在 PATH 中，请在 **Freehand executable** 里填写其路径（默认值就是 `freehand`）。
- 如果你的网关需要 API Key，请填写 **Gateway API key** 密钥；Kettu 会从插件注册的智能体环境中剥离凭据。

## 用法

在 Kettu 新建会话的智能体菜单里选择 **Freehand**，再在会话的模型选择器里挑选模型。桥接器从 Freehand 当前网关（`/v1/models`）读取模型列表，并把切换写入 Freehand 会话的 `config.json`。由于 Freehand 的 ACP 进程只在打开会话时读取该文件，桥接器会在下一次发消息前重启 `freehand acp` 子进程并重载已打开的会话，从而让所选模型真正生效。

桥接器还会把 token 用量和所选模型的上下文窗口上报给 Kettu，让会话面板显示已用/上限比例与成本。

## 限制

Freehand 只实现 `initialize`、`session/new`、`session/prompt`、`session/cancel` 和 `session/load`，没有 `session/list`、`session/fork`、`session/delete` 或模式选择器。因此在 Kettu 中无法使用会话列表、分叉和模式切换。ACP 不会增加审批层，命令会以你当前的权限运行。

一个面向 [Kettu](https://www.kettu.sh) 的插件。已发布到 Kettu 市场；在 **Marketplace** 中安装，修改后在插件页面按 **Reload**。插件指南见 <https://www.kettu.sh/docs/plugins/>。
