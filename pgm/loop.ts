// Production DSH AgentLoop, with a line-delimited RPC boundary for billing and Docker.
import { createInterface } from 'node:readline'
import { Context } from '@deepseek-ai/cordis'
import { LlmAdapter, createUserMessage } from '@deepseek-ai/dsh-llm'
import { mountAgentLoopTestDependencies, mountAgentLoopTestHarness } from '@deepseek-ai/dsh-agent-loop-testkit'
import { defineContentToolFixture } from '@deepseek-ai/dsh-tool-testkit'

const lines = createInterface({input: process.stdin})
const input = lines[Symbol.asyncIterator]()
async function receive() {
  const next = await input.next()
  if (next.done) throw Error('controller disconnected')
  return JSON.parse(next.value)
}
function send(data: unknown) { process.stdout.write(JSON.stringify(data) + '\n') }
const {issue, tools} = await receive()
let finished = false
class Bridge extends LlmAdapter {
  async resolveModel(provider: string, id: string) { return {provider, id, name: id} }
  async *stream(options: any) {
    send({type: 'model', messages: options.messages})
    const {name, args, id, inputTokens, outputTokens} = await receive()
    if (name === 'finish') {
      finished = true
      const text = args.summary || 'Done'
      yield {type:'block-start', index:0, blockType:'text'}
      yield {type:'text-delta', index:0, text}
      yield {type:'block-end', index:0, block:{type:'text', text}}
    } else {
      const json = JSON.stringify({payload: JSON.stringify(args)})
      yield {type:'block-start', index:0, blockType:'tool-call'}
      yield {type:'tool-call-delta', index:0, id, name, argumentsDelta:json}
      yield {type:'block-end', index:0, block:{type:'tool-call', id, name, arguments:json}}
    }
    yield {type:'usage', usage:{inputTokens, outputTokens}}
    yield {type:'finish', reason:{kind:finished ? 'stop' : 'tool-calls'}}
  }
}
const ctx = new Context()
try {
  await mountAgentLoopTestDependencies(ctx)
  const loop = await mountAgentLoopTestHarness(ctx)
  ctx.llm.registerAdapter(['deepseek'], new Bridge())
  for (const [name, description] of Object.entries(tools)) {
    ctx.tools.register(defineContentToolFixture({
      name, description: String(description), parameters: {payload:{type:'string', required:true}},
      async execute({payload}) {
        send({type:'tool', name, args:JSON.parse(payload)})
        return [{type:'text', text:(await receive()).text}]
      }
    }))
  }
  const agent = await loop.create('coding', {provider:'deepseek', model:'deepseek-flash'})
  const idle = new Promise<void>(resolve => {
    ctx.on('agent/status', ({agent: current, status}) => {
      if (agent === current && status === 'idle') resolve()
    })
  })
  agent.followup(createUserMessage({content:[{type:'text', text:issue}], source:{kind:'user'}}))
  await idle
  send({type:'done', finished})
} finally {
  lines.close()
  await ctx.fiber.dispose()
}
