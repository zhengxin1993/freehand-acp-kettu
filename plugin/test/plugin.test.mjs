import assert from 'node:assert/strict'
import path from 'node:path'
import test from 'node:test'
import { loadPlugin } from '@kettuai/plugin-api/testing'

const LOGO = (await import('node:fs')).readFileSync(new URL('../sh.kettu/freehand-logo.svg', import.meta.url), 'utf8').trim()

const settle = () => new Promise((resolve) => setImmediate(resolve))

const load = (options = {}) => {
  const commands = []
  const plugin = loadPlugin(path.resolve(import.meta.dirname, '..'), {
    ...options,
    processRun: async (args) => {
      commands.push(args)
      return { exitCode: 0, stdout: '/home/user/.freehand/acp-bridge.py\n', stderr: '' }
    },
  })
  return { plugin, commands }
}

test('registers the embedded ACP bridge with the default command', async () => {
  const { plugin, commands } = load()
  await settle()
  assert.equal(commands.length, 1)
  assert.ok(commands[0].input.length > 10000)
  assert.deepEqual(plugin.agents.get('freehand'), {
    id: 'freehand',
    name: 'Freehand',
    command: 'python3',
    args: ['/home/user/.freehand/acp-bridge.py'],
    env: { FREEHAND_ACP_COMMAND: 'freehand' },
    icon: LOGO,
  })
})

test('passes the gateway key and honors a custom command and python', async () => {
  const { plugin } = load()
  plugin.setSecret('gatewayKey', 'test-key')
  plugin.setSetting('command', 'freehand.exe')
  plugin.setSetting('python', 'python')
  await plugin.emit('settings.changed', { key: 'gatewayKey', secret: true, value: null })
  await settle()
  assert.deepEqual(plugin.agents.get('freehand'), {
    id: 'freehand',
    name: 'Freehand',
    command: 'python',
    args: ['/home/user/.freehand/acp-bridge.py'],
    env: { FREEHAND_ACP_COMMAND: 'freehand.exe', MAGPIE_GATEWAY_KEY: 'test-key' },
    icon: LOGO,
  })
})
