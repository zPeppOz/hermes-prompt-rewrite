/**
 * prompt-rewrite — desktop half.
 *
 * The Python plugin ships `/rewrite` in the session (CLI, Desktop, gateway) and
 * its clarifying questions arrive in the app's own clarify panel. What the
 * Python half cannot do is put the result back into the composer: a plugin
 * command's output is rendered in the transcript. This file adds the one thing
 * the Desktop can do better — read the draft, run the command, write the rewrite
 * back into the prompt box, exactly like /rewrite does in omp.
 *
 * Command: ⌘K → "Riscrivi la bozza (/rewrite)"; keybind mod+alt+r.
 * The result of the command is distinguished from its messages by the
 * `/rewrite:` prefix every message uses (same convention as omp).
 */

import { host, KEYBINDS_AREA, PALETTE_AREA } from '@hermes/plugin-sdk'

const ID = 'prompt-rewrite'
const MESSAGE_PREFIX = '/rewrite:'

function sessionId() {
  try {
    return host.state.focusedSessionId?.get?.() ?? null
  } catch {
    return null
  }
}

async function rewriteDraft() {
  const draft = await host.composer.getDraft(null)

  if (!draft || !draft.trim()) {
    host.notify({ kind: 'info', message: 'Riscrivi: scrivi prima una bozza nel campo di input.' })

    return
  }

  host.notify({ kind: 'info', message: 'Riscrivi: leggo la bozza e preparo le domande…' })

  const params = { arg: draft, name: 'rewrite' }
  const sid = sessionId()

  if (sid) {
    params.session_id = sid
  }

  let reply

  try {
    reply = await host.request('command.dispatch', params)
  } catch (error) {
    host.notify({ kind: 'error', message: `Riscrivi: ${error instanceof Error ? error.message : String(error)}` })

    return
  }

  const output = typeof reply?.output === 'string' ? reply.output.trim() : ''

  if (!output) {
    host.notify({ kind: 'info', message: 'Riscrivi: nessun risultato (la bozza è rimasta invariata).' })

    return
  }

  // Every message from the plugin starts with the command name; anything else is
  // the rewritten prompt and belongs in the composer.
  if (output.startsWith(MESSAGE_PREFIX)) {
    host.notify({ kind: 'info', message: output })

    return
  }

  const written = await host.composer.setDraft(null, output)

  host.notify(
    written
      ? { kind: 'info', message: 'Riscrivi: bozza riscritta nel campo di input — rileggila e premi Invio.' }
      : { kind: 'error', message: 'Riscrivi: riscrittura pronta ma il campo di input non è disponibile.' }
  )
}

export default {
  id: ID,
  name: 'Prompt Rewrite',
  register(ctx) {
    ctx.register({
      area: PALETTE_AREA,
      data: {
        id: 'prompt-rewrite.rewrite',
        keywords: ['rewrite', 'riscrivi', 'bozza', 'prompt'],
        label: 'Riscrivi la bozza (/rewrite)',
        run: () => void rewriteDraft()
      },
      id: 'rewrite-command'
    })

    ctx.register({
      area: KEYBINDS_AREA,
      data: {
        category: 'chat',
        defaults: ['mod+alt+r'],
        id: 'prompt-rewrite.rewrite',
        label: 'Riscrivi la bozza (/rewrite)',
        run: () => void rewriteDraft()
      },
      id: 'rewrite-keybind'
    })
  }
}