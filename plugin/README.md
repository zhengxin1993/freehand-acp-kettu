# Freehand ACP

Registers the Freehand CLI (`freehand acp`, ACP v1 over stdio) as an agent in Kettu, with model selection enabled through a small Python ACP bridge (`sh.kettu/acp-bridge.py`).

## Prerequisites

- Install Freehand: `uv tool install freehand-ai` (or `pipx install freehand-ai`), and sign in with `freehand login`.
- Python 3 is required to run the bridge. Set **Python executable** if `python3` is not on PATH.
- Set **Freehand executable** to the path of `freehand` if it is not already on PATH (the default is just `freehand`).
- If your gateway requires an API key, set the **Gateway API key** secret; Kettu strips credentials from the environment of plugin-registered agents.

## Use

Pick **Freehand** in Kettu's new-session agent menu and choose a model from the session's Model selector. The bridge reads the model list from Freehand's active gateway (`/v1/models`) and writes switches into Freehand's session `config.json`. Because Freehand's ACP process loads that file only when opening a session, the bridge also restarts the `freehand acp` child and reloads open sessions before the next prompt, so the selected model actually takes effect.

The bridge also reports token usage and the selected model's context window to Kettu, so the session panel shows the used/size ratio and cost.

## Limitations

Freehand exposes `initialize`, `session/new`, `session/prompt`, `session/cancel` and `session/load`, but no `session/list`, `session/fork`, `session/delete` or mode selectors. Session listing, forking and mode switching in Kettu are therefore unavailable. ACP does not add an approval layer, so commands run with your own access.

A plugin for [Kettu](https://www.kettu.sh). Published to the Kettu Marketplace; install it from **Marketplace** and press **Reload** on its page after a change. The plugin guide is at <https://www.kettu.sh/docs/plugins/>.
