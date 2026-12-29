# Freehand ACP

Registers the Freehand CLI (`freehand acp`, ACP v1 over stdio) as an agent in Kettu. A small Python ACP bridge (`sh.kettu/acp-bridge.py`) adds model selection and session management without modifying Freehand or Kettu.

## Prerequisites

- Install Freehand: `uv tool install freehand-ai` (or `pipx install freehand-ai`), and sign in with `freehand login`.
- Python 3 is required to run the bridge. Set **Python executable** if `python3` is not on PATH.
- Set **Freehand executable** to the path of `freehand` if it is not already on PATH (the default is just `freehand`).
- If your gateway requires an API key, set the **Gateway API key** secret; Kettu strips credentials from the environment of plugin-registered agents.

## Use

Pick **Freehand** in Kettu's new-session agent menu and choose a model from the session's Model selector. The bridge reads the model list from Freehand's active gateway (`/v1/models`) and writes switches into Freehand's session `config.json`. Because Freehand's ACP process loads that file only when opening a session, the bridge also restarts the `freehand acp` child and reloads open sessions before the next prompt, so the selected model actually takes effect.

The bridge also reports token usage and the selected model's context window to Kettu, so the session panel shows the used/size ratio and cost.

## Session management

The bridge advertises and implements the full ACP session surface on top of Freehand's session directories (`~/.freehand/sessions/`): `session/list`, `session/resume`, `session/close`, `session/delete`, `session/fork`, `session/set_title`, `session/options`, `session/status`, and `session/archive` / `session/unarchive`. Kettu can list and reopen Freehand conversations, rename them, close and delete them, fork a conversation into a new branch, query session state, and archive or unarchive conversations (archived sessions are hidden from the default list and surfaced via `session/list` with `archived: "only"`). Deleting a session removes its Freehand session folder; `session/close` releases the active ACP session without deleting its history.

The bridge also completes the wider ACP surface with `auth/status`, `auth/logout`, `quota/status`, and `providers/list`, `providers/set`, and `providers/disable`, so clients that probe these methods get well-formed responses.

## Limitations

Freehand has no permission/mode selectors, so mode switching is unavailable. ACP does not add an approval layer, so commands run with your own access. Forks copy the source session at the end of its history (mid-conversation fork points are not supported).

A plugin for [Kettu](https://www.kettu.sh). Published to the Kettu Marketplace; install it from **Marketplace** and press **Reload** on its page after a change. The plugin guide is at <https://www.kettu.sh/docs/plugins/>.
