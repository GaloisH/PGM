// Local tool calls, following DSH 5cbf6b8d packages/fs/tool-fs/tests/read-image.spec.ts.
// Only the model catalog and caller are fixtures. There is no model inference.
import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { Context } from '@deepseek-ai/cordis'
import { LlmAdapter, LlmRuntime } from '@deepseek-ai/dsh-llm'
import { executeToolFixture } from '@deepseek-ai/dsh-tool-testkit'
import { provideWorkingDirectoryFixture } from '@deepseek-ai/dsh-agent-loop-testkit'
import SessionData from '@deepseek-ai/dsh-session-data-persisted'
import Projections from '@deepseek-ai/dsh-session-projection'
import SystemPrompt from '@deepseek-ai/dsh-system-prompt'
import ToolRuntime from '@deepseek-ai/dsh-tools'
import * as Registry from '@deepseek-ai/dsh-tool-registry-native'
import LocalFS from '@deepseek-ai/dsh-fs-local'
import * as Policy from '@deepseek-ai/dsh-fs-observation-policy'
import Attachments from '@deepseek-ai/dsh-attachment-local'
import * as ToolFs from '@deepseek-ai/dsh-tool-fs'

const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC', 'base64')
const text = 'The field sample is basalt.'

class Catalog extends LlmAdapter {
  resolved?: string
  async resolveModel(provider: string, id: string) {
    this.resolved = id
    const inputModalities = id === 'text-model' ? ['text'] as const : ['text', 'image'] as const
    return { provider, id, name: id, inputModalities }
  }
  stream(): never { throw new Error('Inference is disabled') }
}

type Request = {
  tool: 'read' | 'read_image', budget: 'low' | 'normal', attachments: boolean,
  inputText?: string
  plugins: { 'tool-fs': { read: boolean, readImage: boolean, readLimit?: number }, 'route-policy': Record<string, string> }
}

async function observe(request: Request, dir: string) {
  const {tool, budget, attachments, plugins} = request
  const model = plugins['route-policy'][budget]
  await mkdir(dir)
  const source = request.inputText ?? text
  await writeFile(join(dir, 'sample.txt'), source)
  await writeFile(join(dir, 'sample.png'), png)
  const ctx = new Context()
  try {
    provideWorkingDirectoryFixture(ctx, dir)
    await ctx.plugin(SessionData)
    await ctx.plugin(Projections)
    await ctx.plugin(SystemPrompt)
    await ctx.plugin(ToolRuntime)
    await ctx.plugin(Registry)
    await ctx.plugin(LocalFS, {cwd: dir})
    await ctx.plugin(Policy)
    if (attachments) await ctx.plugin(Attachments, {dshHome: join(dir, 'home')})
    await ctx.plugin(LlmRuntime)
    const catalog = new Catalog()
    ctx.llm.registerAdapter(['local'], catalog)
    await ctx.plugin(ToolFs, {...plugins['tool-fs'], write: false, edit: false, applyPatch: false})
    const registered = ctx.tools.getAll().map(t => t.name).sort()
    const facts = {tool, budget, attachments, model, registered}
    if (!ctx.tools.get(tool)) return {...facts, outcome: 'missing'}
    const agent = {
      options: {},
      session: {
        header: {cwd: dir}, requestHeader: () => ({config: {provider: 'local', model}}),
        deriveMessages: () => [], append: () => undefined,
      },
    }
    const result = await executeToolFixture(ctx, {
      signal: new AbortController().signal, callId: 'fixture' as never, name: tool,
      arguments: {file_path: tool === 'read' ? 'sample.txt' : 'sample.png'}, agent: agent as never,
    })
    const evidence = {...facts, resolved: catalog.resolved}
    if (result.isError) {
      return {...evidence, outcome: 'error', code: result.error?.info?.code, error: result.content}
    }
    if (tool === 'read') {
      const value = result.value as {lines: {text: string}[]}
      const lines = value.lines.map(line => line.text)
      return {...evidence, outcome: 'returned', lines, correct: lines.join('\n') === source.replace(/\n$/, '')}
    }
    const image = result.content.find(block => block.type === 'image')
    if (!image?.attachment) throw new Error('no image block')
    const stored = await ctx.attachments.readImage(image.attachment)
    const bytes = Buffer.from(stored.data)
    return {...evidence, outcome: 'returned', mediaType: image.attachment.mediaType,
            bytes: bytes.length, correct: bytes.equals(png) && image.attachment.mediaType === 'image/png'}
  } finally {
    await ctx.fiber.dispose()
  }
}

let input = ''
for await (const chunk of process.stdin) input += chunk
const requests: Request[] = JSON.parse(input)
const results = []
for (const req of requests) {
  results.push(await observe(req, join(process.cwd(), String(results.length))))
}
process.stdout.write(JSON.stringify(results))
