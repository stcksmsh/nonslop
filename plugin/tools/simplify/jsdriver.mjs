// Compares two versions of a JavaScript or TypeScript module: node jsdriver.mjs JOB.json RESULT.json
// Both run in worker threads, so that a call that never ends can be stopped. The result has the same keys as the one
// for Python (oldnew/compare.py).
import { createHash } from 'node:crypto'
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import inspector from 'node:inspector'
import { createRequire } from 'node:module'
import { basename, dirname, extname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { isMainThread, parentPort, Worker, workerData } from 'node:worker_threads'

const START = 1_600_000_000_000
const STILL_AFTER = 1000 // ms without finishing a call: it is taken to run forever
const ENOUGH = 6
const LEAST_PLANTED = 15
const LONG = 2000
const KINDS = ['or', 'only', 'array', 'fields', 'typed', 'record', 'map']

// ---- values: plain arrays that can be sent, changed and written down

class Random {
  constructor(seed) { this.state = seed >>> 0 || 1 }
  next() {
    this.state = (this.state + 0x6d2b79f5) >>> 0
    let t = this.state
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
  below(limit) { return Math.floor(this.next() * limit) }
  pick(items) { return items[this.below(items.length)] }
  chance(share) { return this.next() < share }
}

function build(recipe, made, log) {
  const [kind, value] = recipe
  switch (kind) {
    case 'v': return value
    case 'array': return value.map((item) => build(item, made, log))
    case 'typed':
    case 'object': return Object.fromEntries(value.map(([key, item]) => [key, build(item, made, log)]))
    case 'map': return new Map(value.map(([key, item]) => [build(key, made, log), build(item, made, log)]))
    case 'set': return new Set(value.map((item) => build(item, made, log)))
    case 'date': return new Date(value)
    case 'regexp': return new RegExp(value, 'g')
    case 'result': return made[value]
    case 'nested': { let inner = []; for (let i = 0; i < value; i++) inner = [inner]; return inner }
    case 'fn': return function callback(...args) {
      log.push(['callback', value, args.map((arg) => encode(arg)).join(',')])
      if (value === 'throws') throw new Error('callback')
      if (value === 'first') return args[0]
      if (value === 'compare') return args[0] < args[1] ? -1 : args[0] > args[1] ? 1 : 0
      if (value === 'odd') return log.length % 2 === 1
      return { yes: true, no: false, text: 'text', number: 7 }[value]
    }
  }
  throw new Error(`unknown recipe ${kind}`)
}

function show(recipe) {
  const [kind, value] = recipe
  const list = (items) => items.map(show).join(', ')
  switch (kind) {
    case 'v': return Object.is(value, -0) ? '-0' : typeof value === 'string' ? JSON.stringify(value)
      : typeof value === 'bigint' ? `${value}n` : String(value)
    case 'array': return `[${list(value)}]`
    case 'typed':
    case 'object': return `{${value.map(([key, item]) => `${JSON.stringify(key)}: ${show(item)}`).join(', ')}}`
    case 'map': return `new Map([${value.map((pair) => `[${list(pair)}]`).join(', ')}])`
    case 'set': return `new Set([${list(value)}])`
    case 'date': return `new Date(${value})`
    case 'regexp': return `new RegExp(${JSON.stringify(value)}, "g")`
    case 'result': return `r${value + 1}`
    case 'nested': return `nested(${value})`
    case 'fn': return { throws: '() => { throw new Error("callback") }', first: '(a) => a', yes: '() => true',
      no: '() => false', text: '() => "text"', number: '() => 7', odd: 'alternately()',
      compare: '(a, b) => (a < b ? -1 : a > b ? 1 : 0)' }[value]
  }
}

function showStep(step) {
  const args = step.args.map(show).join(', ')
  return step.on === undefined ? `${step.create ? 'new ' : ''}m.${step.name}(${args})` : `r${step.on + 1}.${step.name}(${args})`
}

const showCase = (steps) => steps.map((step, index) =>
  steps.length === 1 ? showStep(step) : `${index < steps.length - 1 ? `r${index + 1} = ` : ''}${showStep(step)}`).join('\n')

function reproducer(steps, path) {
  const text = steps.map(showStep).join(' ')
  const helpers = [
    text.includes('nested(') && 'const nested = (n) => { let a = []; for (let i = 0; i < n; i++) a = [a]; return a }',
    text.includes('alternately(') && 'const alternately = () => { let n = 0; return () => ++n % 2 === 1 }'].filter(Boolean)
  const lines = steps.map((step, index) =>
    `let r${index + 1}\ntry {\n  r${index + 1} = await ${showStep(step)}\n  console.info(r${index + 1})\n} catch (error) {\n` +
    '  console.info(\'throws\', error?.name, error?.message)\n}')
  return ["import * as loaded from './" + path + "'", 'const m = { ...loaded.default, ...loaded }', ...helpers, ...lines, ''].join('\n')
}

// ---- what can be seen of a value

function encode(value, seen = new Map(), depth = 0) {
  if (typeof value === 'number') return Object.is(value, -0) ? '-0' : String(value)
  if (typeof value === 'string') return JSON.stringify(value)
  if (typeof value === 'bigint') return `${value}n`
  if (typeof value === 'function') return `[function ${value.name === 'callback' ? '' : value.length}]`
  if (value === null || typeof value !== 'object') return String(value)
  if (seen.has(value)) return `<again ${seen.get(value)}>`
  if (depth > 60) return '<deeper>'
  seen.set(value, seen.size)
  const inner = (item) => encode(item, seen, depth + 1)
  if (Array.isArray(value)) {
    const items = []
    for (let i = 0; i < value.length; i++) items.push(i in value ? inner(value[i]) : 'hole')
    return `[${items.join(', ')}]`
  }
  if (value instanceof Date) return `Date(${value.getTime()})`
  if (value instanceof RegExp) return `${value}@${value.lastIndex}`
  if (value instanceof Map) return `Map{${[...value].map(([key, item]) => `${inner(key)} => ${inner(item)}`).join(', ')}}`
  if (value instanceof Set) return `Set{${[...value].map(inner).join(', ')}}`
  if (value instanceof Error) return `${value.name}(${JSON.stringify(value.message)})`
  if (ArrayBuffer.isView(value) && !(value instanceof DataView)) return `${value.constructor.name}[${value.join(', ')}]`
  const name = Object.getPrototypeOf(value)?.constructor?.name ?? 'no prototype'
  const fields = Object.keys(value).map((key) => `${key}: ${inner(value[key])}`)
  return `${name === 'Object' ? '' : name}{${fields.join(', ')}}`
}

// ---- the side that runs the code

let clock = START
const printed = []

function controlWorld() {
  const RealDate = Date
  globalThis.Date = class Date extends RealDate {
    constructor(...args) { args.length ? super(...args) : super(clock++) }
    static now() { return clock++ }
  }
  let noise = new Random(1)
  Math.random = () => noise.next()
  performance.now = () => clock++ - START
  const later = (work, wait = 0, ...args) => {
    const handle = setImmediate(() => { clock += Number(wait) || 0; work(...args) })
    return handle
  }
  globalThis.setTimeout = later
  globalThis.clearTimeout = clearImmediate
  for (const name of ['log', 'info', 'warn', 'error', 'debug'])
    console[name] = (...args) => { printed.push(['console', name, args.map((arg) => encode(arg)).join(' ')]) }
  process.stdout.write = (text) => { printed.push(['stdout', String(text)]); return true }
  process.stderr.write = (text) => { printed.push(['stderr', String(text)]); return true }
  return () => { clock = START; noise = new Random(1); printed.length = 0 }
}

class Side {
  constructor(data) {
    this.data = data
    this.progress = new Int32Array(data.progress)
    this.loads = 0
    this.lines = {}
    this.reset = controlWorld()
    this.require = createRequire(data.file)
  }
  async load() {
    if (this.module && !this.data.state) return this.module
    if (this.data.common) {
      delete this.require.cache[this.data.file]
      this.module = this.require(this.data.file)
    } else {
      const loaded = await import(`${pathToFileURL(this.data.file)}?load=${this.loads++}`)
      this.module = { ...(typeof loaded.default === 'object' ? loaded.default : {}), ...loaded }
    }
    return this.module
  }
  failure(error) {
    const native = [TypeError, RangeError, ReferenceError].includes(error?.constructor)
    if (native && /call stack/.test(error.message)) return 'throws: call stack is full'
    if (native && !this.thrownByCode(error)) return 'throws: crash'
    return `throws ${encode(error)}`
  }
  /** Whether the code asked for this error itself: then its stack starts where the code makes it. */
  thrownByCode(error) {
    const place = String(error.stack).match(/\n\s+at (?:.*\()?(file:\/\/[^?]*|\/[^?]*?)(?:\?load=\d+)?:(\d+):(\d+)\)?(?:\n|$)/)
    if (!place || String(error.stack).slice(0, place.index).includes('\n    at ')) return false
    const file = place[1].startsWith('file:') ? fileURLToPath(place[1]) : place[1]
    this.lines[file] ??= readFileSync(file, 'utf8').split('\n')
    return /^(new\s+)?(Type|Range|Reference)Error\b/.test(this.lines[file][place[2] - 1]?.slice(place[3] - 1) ?? '')
  }
  async see(steps) {
    this.reset()
    const module = await this.load()
    const made = [], seen = []
    for (const step of steps) {
      const log = []
      printed.length = 0
      const args = step.args.map((arg) => build(arg, made, log))
      const before = args.map((arg) => encode(arg))
      let what, value
      try {
        const owner = step.on === undefined ? module : made[step.on]
        if (owner === undefined || owner === null || typeof owner[step.name] !== 'function') what = 'no such call'
        else {
          value = step.create ? new owner[step.name](...args) : owner[step.name](...args)
          const waited = value instanceof Promise
          if (waited) value = await value
          if (value && typeof value === 'object' && typeof value.next === 'function' && !Array.isArray(value)) {
            const items = []
            for (let next = value.next(); !next.done && items.length < 50; next = value.next()) items.push(encode(next.value))
            what = `iterator ${items.join(', ')}`
          } else what = `${waited ? 'promise ' : ''}${encode(value)}`
        }
      } catch (error) {
        what = this.failure(error)
      }
      made.push(value)
      const after = args.map((arg) => encode(arg))
      seen.push({ result: what, 'arguments afterwards': after.join() === before.join() ? '' : after.join(', '),
        output: printed.map((line) => line.join(' ')).join('\n'), callbacks: log.map((line) => line.join(' ')).join('\n') })
    }
    const objects = made.filter((item, index) => steps[index].create)
    if (objects.length) seen.at(-1)['objects in the end'] = objects.map((item) => encode(item)).join(', ')
    return seen
  }
  async run(cases) {
    const found = []
    for (const steps of cases) {
      const seen = await this.see(steps)
      const digest = createHash('md5').update(JSON.stringify(seen)).digest('base64').slice(0, 12)
      const last = seen.at(-1).result
      found.push([digest, last.startsWith('throws: ') ? 'c' : last.startsWith('throws') ? 'r' : last === 'no such call' ? 'n' : 'o'])
      Atomics.add(this.progress, 0, 1)
    }
    return found
  }
  async covered(cases) {
    if (!this.session) {
      this.session = new inspector.Session()
      this.session.connect()
      this.post('Profiler.enable')
      this.post('Profiler.startPreciseCoverage', { callCount: false, detailed: true })
      this.module = undefined
    }
    const found = []
    for (const steps of cases) {
      await this.see(steps)
      const places = []
      for (const script of this.post('Profiler.takePreciseCoverage').result)
        if (script.url.includes(basename(this.data.file)))
          for (const each of script.functions)
            for (const range of each.ranges) if (range.count) places.push(`${range.startOffset}-${range.endOffset}`)
            else places.push(`!${range.startOffset}-${range.endOffset}`)
      found.push(places)
      Atomics.add(this.progress, 0, 1)
    }
    return found
  }
  post(method, params) {
    let answer
    this.session.post(method, params, (error, result) => { if (error) throw error; answer = result })
    return answer
  }
  async time(cases) {
    const { hrtime } = process
    const found = []
    for (const steps of cases) {
      let best = Infinity
      for (let round = 0; round < 3; round++) {
        const module = await this.load()
        const made = [], built = steps.map((step) => step.args.map((arg) => build(arg, made, [])))
        const start = hrtime.bigint()
        try {
          for (const [index, step] of steps.entries()) {
            const owner = step.on === undefined ? module : made[step.on]
            made.push(step.create ? new owner[step.name](...built[index]) : await owner[step.name](...built[index]))
          }
        } catch { best = Math.min(best, Number(hrtime.bigint() - start)); continue }
        best = Math.min(best, Number(hrtime.bigint() - start))
      }
      found.push(best / 1e9)
      Atomics.add(this.progress, 0, 1)
    }
    return found
  }
  async describe() {
    const module = await this.load()
    const found = {}
    for (const [name, value] of Object.entries(module)) {
      if (typeof value !== 'function') { found[name] = { kind: 'value', text: encode(value) }; continue }
      const source = Function.prototype.toString.call(value)
      const isClass = /^class\b/.test(source)
      const methods = isClass ? Object.getOwnPropertyNames(value.prototype).filter((method) => method !== 'constructor'
        && typeof Object.getOwnPropertyDescriptor(value.prototype, method).value === 'function') : []
      found[name] = { kind: isClass ? 'class' : 'function', length: value.length, source, methods,
        text: isClass ? `class with ${methods.join(', ')}` : `function of ${value.length}`,
        sources: Object.fromEntries(methods.map((method) => [method, value.prototype[method].toString()])) }
    }
    return found
  }
}

async function serve() {
  const side = new Side(workerData)
  try {
    await side.load()
    parentPort.postMessage(['ready'])
  } catch (error) {
    parentPort.postMessage(['cannot load', String(error?.stack ?? error).split('\n').slice(0, 3).join(' ')])
    return
  }
  parentPort.on('message', async ([name, ...args]) => {
    try {
      parentPort.postMessage(['done', await side[name](...args)])
    } catch (error) {
      parentPort.postMessage(['failed', String(error?.stack ?? error)])
    }
  })
}

// ---- the side that asks

class CannotLoad extends Error {}

class Runner {
  constructor(file, job) { this.file = file; this.job = job }
  async start() {
    const progress = new SharedArrayBuffer(4)
    this.progress = new Int32Array(progress)
    this.worker = new Worker(fileURLToPath(import.meta.url), {
      workerData: { file: this.file, progress, state: this.job.state, common: isCommon(this.file) },
      resourceLimits: { maxOldGenerationSizeMb: 512 }, stdout: true, stderr: true })
    this.worker.on('error', (error) => this.arrive?.(['died', String(error)]))
    this.worker.on('exit', () => this.arrive?.(['died', 'the code ended the process']))
    this.worker.on('message', (message) => this.arrive?.(message))
    const [state, why] = await this.answer(20 * STILL_AFTER)
    if (state !== 'ready') { await this.stop(); throw new CannotLoad(why) }
  }
  async stop() { this.arrive = undefined; await this.worker?.terminate(); this.worker = undefined }
  answer(patience = STILL_AFTER) {
    return new Promise((resolve) => {
      let last = -1
      const timer = setInterval(() => {
        const now = Atomics.load(this.progress, 0)
        if (now === last) this.arrive(['died', 'does not end'])
        last = now
      }, patience)
      this.arrive = (message) => { clearInterval(timer); this.arrive = undefined; resolve(message) }
    })
  }
  async ask(name, ...args) {
    if (!this.worker) await this.start()
    Atomics.store(this.progress, 0, 0)
    const answered = this.answer()
    this.worker.postMessage([name, ...args])
    const [state, value] = await answered
    if (state === 'failed') throw new Error(value)
    if (state === 'died') { const done = Atomics.load(this.progress, 0); await this.stop(); return { died: value, done } }
    return value
  }
  // One answer per case; `otherwise` for a case that never ends or ends the process.
  async each(name, cases, otherwise) {
    const found = []
    let rest = cases
    while (rest.length) {
      const answer = await this.ask(name, rest)
      if (!answer.died) return [...found, ...answer]
      if (answer.done) found.push(...await this.each(name, rest.slice(0, answer.done), otherwise))
      found.push(otherwise)
      rest = rest.slice(answer.done + 1)
    }
    return found
  }
  async see(steps) {
    const seen = await this.ask('see', steps)
    return seen.died ? [{ result: seen.died }] : seen
  }
  async describe() {
    const about = await this.ask('describe')
    if (typeof about.died === 'string') throw new CannotLoad(about.died)
    return about
  }
}

function isCommon(file) {
  if (extname(file) !== '.js') return extname(file) === '.cjs'
  for (let folder = dirname(file); ; folder = dirname(folder)) {
    const about = join(folder, 'package.json')
    if (existsSync(about)) return JSON.parse(readFileSync(about, 'utf8')).type !== 'module'
    if (folder === dirname(folder)) return !/^\s*(import|export)\b/m.test(readFileSync(file, 'utf8'))
  }
}

// ---- which values to try

function typeShape(text) {
  const type = text.trim()
  if (type.startsWith('(') || type.includes('=>')) return 'fn'
  const parts = type.split('|').map((part) => part.trim()).filter(Boolean)
  if (parts.length > 1) return ['or', parts.map(typeShape)]
  if (/^["']/.test(type)) return ['only', type.slice(1, -1)]
  const list = type.match(/^(.*)\[\s*\]$/) ?? type.match(/^(?:readonly\s+)?(?:Array|ReadonlyArray|Iterable)\s*<(.*)>$/)
  if (list) return ['array', typeShape(list[1])]
  const record = type.match(/^(?:Record|Map)\s*<[^,]*,(.*)>$/)
  if (record) return [type.startsWith('Map') ? 'map' : 'record', typeShape(record[1])]
  const fields = type.match(/^\{(.*)\}$/)
  if (fields) return ['typed', fields[1].split(/[;,](?![^{<(]*[}>)])/).filter((part) => part.includes(':')).map((part) => {
    const [name, ...rest] = part.split(':')
    return [name.replace('?', '').replace('readonly ', '').trim(), typeShape(rest.join(':')), name.includes('?')]
  })]
  return { string: 'string', number: 'number', boolean: 'boolean', null: 'null', undefined: 'undefined', Date: 'date',
    bigint: 'bigint' }[type] ?? 'any'
}

function usedAs(name, source) {
  const word = name.replace(/\$/g, '\\$')
  const has = (pattern) => new RegExp(pattern.replaceAll('NAME', `(?<![\\w$.])${word}`)).test(source)
  const found = []
  if (has('NAME\\??\\.(split|trim|toLowerCase|toUpperCase|charAt|charCodeAt|replace|replaceAll|match|substring|padStart|startsWith|endsWith)\\b')) found.push('string')
  const loop = source.match(new RegExp(`for\\s*\\((?:const|let|var)\\s+([\\w$]+|[\\[{][^)]*?[\\]}])\\s+of\\s+${word}\\b`))
  const each = source.match(new RegExp(`(?<![\\w$.])${word}\\??\\.(?:map|forEach|filter|some|every|find|flatMap|findIndex)\\(\\s*(?:function\\s*)?\\(?\\s*([\\w$]+)`))
  const at = source.match(new RegExp(`(?:const|let|var)\\s+([\\w$]+)\\s*=\\s*${word}\\[`))
  const item = loop?.[1] ?? each?.[1] ?? at?.[1]
  if (item || has('NAME\\??\\.(push|pop|shift|unshift|splice|sort|reverse|join|reduce|concat|map|filter|length)\\b')) {
    const inner = item && /^[\w$]+$/.test(item) ? usedAs(item, source.replace(new RegExp(`\\b${word}\\b`, 'g'), '__list')) : []
    if (!found.includes('string') || item) found.push(['array', inner.length ? inner : ['any']])
  }
  const own = new Set([...source.matchAll(new RegExp(`(?<![\\w$.])${word}\\??\\.([\\w$]+)(?!\\s*\\()`, 'g'))].map((match) => match[1]))
  own.delete('length')
  if (own.size && !found.length) found.push(['fields', Object.fromEntries([...own].map((key) => {
    const inside = usedAs(`__${key}`, source.replaceAll(new RegExp(`(?<![\\w$.])${word}\\??\\.${key}\\b`, 'g'), `__${key}`))
    return [key, inside.length ? ['or', inside] : 'any']
  }))])
  if (has('Object\\.(keys|values|entries)\\(\\s*NAME\\b') || has('\\bin\\s+NAME\\b')) found.push(['record', 'any'])
  if (has('NAME\\(')) found.push('fn')
  if (has('NAME\\s*(?:[-*/%<>]|\\+\\+|--)') || has('[-*/%<>]=?\\s*NAME\\b(?!\\s*[.(\\[])') || has('Math\\.\\w+\\(\\s*NAME\\b')) found.push('number')
  const texts = [...source.matchAll(new RegExp(`(?<![\\w$.])${word}\\s*[!=]==?\\s*(["'])(.*?)\\1`, 'g'))].map((match) => match[2])
  for (const text of new Set(texts)) found.push(['only', text])
  return found
}

function parameterShapes(source, count, types = []) {
  const inside = source.match(/^[^(]*?\(([^]*?)\)\s*(?:=>|\{)/)?.[1] ?? source.match(/^(?:async\s+)?([\w$]+)\s*=>/)?.[1] ?? ''
  const names = inside.split(/,(?![^{[(]*[}\])])/).map((part) => part.trim()).filter(Boolean)
  const shapes = names.map((part, index) => {
    const typed = types[index]?.match(/^\s*(?:\.\.\.\s*)?[\w$]+\s*\??\s*:\s*([^=]+)/)
    if (typed && typeShape(typed[1]) !== 'any') return typeShape(typed[1])
    const fields = part.match(/^\{([^]*?)\}/)
    if (fields) return ['fields', Object.fromEntries(fields[1].split(',').filter((item) => item.trim()).map((item) => {
      const name = item.split(/[:=]/)[0].trim()
      const found = usedAs(name, source)
      return [name, found.length ? ['or', found] : 'any']
    }))]
    const name = part.replace(/^\.\.\./, '').split('=')[0].trim()
    const found = usedAs(name, source)
    return found.length ? ['or', found] : 'any'
  })
  while (shapes.length < count) shapes.push('any')
  const optional = shapes.map((_, index) => /=|\?\s*:|\?$/.test(types[index] ?? names[index] ?? ''))
  // Leaving out an argument that a type asks for is a mistake of the caller, not an input to judge a rewrite by.
  const needs = types.some((type) => type.includes(':')) ? optional.lastIndexOf(false) + 1 : 0
  return { shapes, optional, needs, rest: /^\.\.\./.test(names.at(-1) ?? '') }
}

class Generator {
  constructor(job, about) {
    this.random = new Random(job.seed)
    this.texts = job.literals.filter((item) => typeof item === 'string')
    this.numbers = job.literals.filter((item) => typeof item === 'number').flatMap((n) => [n, n + 1, n - 1])
    this.corpus = []
    this.targets = []
    for (const name of job.called) {
      const known = about[name]
      if (!known || known.kind === 'value') continue
      if (known.kind === 'function') this.targets.push({ name, ...parameterShapes(known.source, known.length, job.types[name]) })
      else {
        const start = known.source.match(/constructor\s*\([^]*?\)\s*\{/) ? known.source.slice(known.source.indexOf('constructor')) : 'constructor() {'
        this.targets.push({ name, create: true, ...parameterShapes(start, known.length, job.types[name]),
          methods: known.methods.map((method) => ({ name: method,
            ...parameterShapes(known.sources[method], 0, job.types[`${name}.${method}`]) })) })
      }
    }
  }
  number() {
    const { random } = this
    if (this.numbers.length && random.chance(0.35)) return random.pick(this.numbers)
    if (random.chance(0.6)) return random.below(12) - 2
    return random.pick([0, 1, -1, 0.5, 1.5, 0.1, 2.675, -0, 10, 100, 1000, 1e21, 2 ** 31, 2 ** 53, NaN, Infinity])
  }
  text() {
    const { random } = this
    if (random.chance(0.15)) return ''
    const pieces = []
    for (let n = 1 + random.below(4); n > 0; n--) {
      const way = random.below(6)
      if (way < 2 && this.texts.length) pieces.push(random.pick(this.texts))
      else if (way === 2) pieces.push(String(this.number()))
      else if (way === 3) pieces.push(random.pick([' ', '-', '_', ',', '.', ':', '/', '=', '\n', '\t', '"', "'", '%', '&', '<', '\\']))
      else pieces.push(random.pick(['a', 'b', 'ab', 'A', 'foo', 'Bar', 'x', 'é', 'ß', 'İ', '😀', 'z9', '0', '__proto__']))
    }
    return pieces.join('')
  }
  key() { return this.random.chance(0.5) && this.texts.length ? this.random.pick(this.texts) : this.random.pick(['a', 'b', 'id', 'name', 'x', '1', '0']) }
  many(make) { return Array.from({ length: this.random.pick([0, 1, 1, 2, 2, 3, 4, 7]) }, make) }
  value(shape, depth = 0) {
    const { random } = this
    if (Array.isArray(shape)) {
      const [kind, inner] = shape
      if (kind === 'or') return this.value(random.pick(inner), depth)
      if (kind === 'only') return ['v', random.chance(0.8) ? inner : this.text()]
      if (kind === 'array') {
        const made = this.many(() => this.value(Array.isArray(inner) && !KINDS.includes(inner[0]) ? random.pick(inner) : inner, depth + 1))
        if (made.length > 1 && random.chance(0.3)) made[random.below(made.length)] = made[random.below(made.length)]
        return ['array', made]
      }
      if (kind === 'record') return ['object', this.many(() => [this.key(), this.value(inner, depth + 1)])]
      if (kind === 'map') return ['map', this.many(() => [['v', this.key()], this.value(inner, depth + 1)])]
      if (kind === 'typed') return ['typed', inner.filter(([,, optional]) => !optional || random.chance(0.5))
        .map(([key, item]) => [key, this.value(item, depth + 1)])]
      if (kind === 'fields') return ['object', Object.entries(inner).filter(() => random.chance(0.88)).map(([key, item]) => [key, this.value(item, depth + 1)])]
    }
    switch (shape) {
      case 'string': return ['v', this.text()]
      case 'number': return ['v', this.number()]
      case 'boolean': return ['v', random.chance(0.5)]
      case 'null': return ['v', null]
      case 'undefined': return ['v', undefined]
      case 'date': return ['date', random.pick([0, START, 951782400000, -1, NaN])]
      case 'bigint': return ['v', BigInt(random.below(100))]
      case 'fn': return ['fn', random.pick(['first', 'first', 'yes', 'no', 'odd', 'text', 'number', 'compare', 'throws'])]
    }
    const way = random.below(depth > 2 ? 7 : 11)
    if (way < 3) return ['v', this.number()]
    if (way < 5) return ['v', this.text()]
    if (way === 5) return ['v', random.pick([null, undefined, true, false])]
    if (way === 6) return random.chance(0.8) ? ['v', random.pick([1, 2, 'a', 'b'])] : ['regexp', 'a']
    if (way < 9) return ['array', this.many(() => this.value('any', depth + 1))]
    if (way === 9) return ['object', this.many(() => [this.key(), this.value('any', depth + 1)])]
    return random.pick([['set', [['v', 1], ['v', 'a']]], ['date', START], ['fn', 'first'], ['map', [[['v', 'a'], ['v', 1]]]]])
  }
  args(target) {
    const { random } = this
    let count = target.shapes.length
    while (count && (target.optional[count - 1] ? random.chance(0.4) : !target.needs && random.chance(0.03))) count--
    const found = target.shapes.slice(0, count).map((shape) => {
      if (random.chance(0.04)) { this.wild = true; return this.value('any') }
      return this.value(shape)
    })
    if (target.rest && count === target.shapes.length) found.push(...this.many(() => this.value(target.shapes.at(-1))))
    return found
  }
  fresh() {
    const { random } = this
    const target = random.pick(this.targets)
    if (!target.create) {
      const step = () => ({ name: target.name, needs: target.needs, args: this.args(target) })
      return random.chance(0.1) ? [step(), step()] : [step()]
    }
    const steps = [{ name: target.name, create: true, needs: target.needs, args: this.args(target) }]
    for (let n = random.pick([1, 2, 3, 5, 8, 12]); n > 0 && target.methods.length; n--) {
      const method = random.pick(target.methods)
      const args = this.args(method)
      const before = steps.at(-1).args
      if (before.length && args.length && random.chance(0.4)) args[0] = before[0] // the same key again shows state
      steps.push({ on: 0, name: method.name, needs: method.needs, args })
    }
    return steps
  }
  changed(recipe) {
    const { random } = this
    const [kind, value] = recipe
    if (kind === 'v' && typeof value === 'number') return ['v', random.pick([value + 1, value - 1, -value, value * 2, value / 2, this.number()])]
    if (kind === 'v' && typeof value === 'string') {
      const at = random.below(value.length + 1)
      return ['v', random.pick([value.slice(0, at) + value.slice(at + 1), value.slice(0, at) + this.text() + value.slice(at), value + value, value.slice(at)])]
    }
    if (['array', 'object', 'typed', 'set', 'map'].includes(kind) && value.length) {
      const at = random.below(value.length), copy = [...value]
      const way = kind === 'typed' ? 4 : random.below(5)
      if (way === 0) copy.splice(at, 1)
      else if (way === 1) copy.splice(at, 0, copy[random.below(copy.length)])
      else if (way === 2) copy.reverse()
      else copy[at] = kind === 'array' || kind === 'set' ? this.changed(copy[at]) : [copy[at][0], this.changed(copy[at][1])]
      return [kind, copy]
    }
    this.wild ||= kind !== 'v'
    return kind === 'v' && typeof value === 'boolean' ? ['v', !value] : this.value('any', 2)
  }
  case() {
    this.wild = false
    if (!this.corpus.length || this.random.chance(0.45)) return { steps: this.fresh(), wild: this.wild }
    const base = this.random.pick(this.corpus)
    const steps = base.steps.map((step) => ({ ...step, args: [...step.args] }))
    for (let n = 1 + this.random.below(2); n > 0; n--) {
      const step = this.random.pick(steps)
      if (step.args.length) { const at = this.random.below(step.args.length); step.args[at] = this.changed(step.args[at]) }
      else if (steps.length > 2) steps.splice(1 + this.random.below(steps.length - 1), 1)
    }
    return { steps, wild: base.wild || this.wild }
  }
}

function* smaller(steps) {
  for (let at = steps.length - 1; at >= 0; at--)
    if (steps.length > 1 && !steps.some((step) => step.on === at)) {
      yield steps.filter((_, index) => index !== at).map((step) => (step.on > at ? { ...step, on: step.on - 1 } : step))
    }
  for (const [index, step] of steps.entries()) {
    for (let at = 0; at < step.args.length; at++)
      for (const other of simpler(step.args[at]))
        yield steps.map((each, n) => (n === index ? { ...each, args: each.args.map((arg, m) => (m === at ? other : arg)) } : each))
    if (step.args.length > step.needs) yield steps.map((each, n) => (n === index ? { ...each, args: each.args.slice(0, -1) } : each))
  }
}

function* simpler([kind, value]) {
  if (kind === 'v' && typeof value === 'string') {
    if (value) yield ['v', '']
    for (let size = value.length >> 1; size > 0; size >>= 1)
      for (let at = 0; at + size <= value.length; at += size) yield ['v', value.slice(0, at) + value.slice(at + size)]
    for (let at = 0; at < value.length; at++) if (value[at] !== 'a') yield ['v', `${value.slice(0, at)}a${value.slice(at + 1)}`]
  } else if (kind === 'v' && typeof value === 'number') {
    for (const other of [0, 1, Math.trunc(value), Math.trunc(value / 2)]) if (Math.abs(other) < Math.abs(value)) yield ['v', other]
  } else if (['array', 'set'].includes(kind)) {
    for (let size = Math.ceil(value.length / 2); size > 0; size = size === 1 ? 0 : Math.ceil(size / 2))
      for (let at = 0; at < value.length; at += size) yield [kind, value.filter((_, index) => index < at || index >= at + size)]
    for (const [at, item] of value.entries()) for (const other of simpler(item)) yield [kind, value.map((each, n) => (n === at ? other : each))]
  } else if (['object', 'typed', 'map'].includes(kind)) {
    for (let at = 0; at < value.length && kind !== 'typed'; at++) yield [kind, value.filter((_, index) => index !== at)]
    for (const [at, [key, item]] of value.entries())
      for (const other of simpler(item)) yield [kind, value.map((each, n) => (n === at ? [key, other] : each))]
  }
}

// ---- the comparison

class Comparison {
  constructor(job) {
    this.job = job
    this.started = performance.now()
    this.result = { module: job.path, path: job.path, changed: job.changed, called: job.called }
    this.outcomes = { returned: 0, raised: 0, wrong_type: 0 }
    this.found = new Map(); this.unusual = new Map()
    this.ran = this.calls = this.limited = this.unstable = 0
    this.byName = {}
  }
  left(share) { return this.started + this.job.seconds * 1000 * share - performance.now() }
  async compare(cases) {
    const lists = cases.map((each) => each.steps)
    const [olds, news] = await Promise.all([this.old.each('run', lists, ['', 'l']), this.new.each('run', lists, ['', 'l'])])
    const kept = []
    for (const [index, each] of cases.entries()) {
      const [digest, letter] = olds[index]
      this.ran++
      this.calls += each.steps.length
      if (letter === 'l') { this.limited++; continue }
      const name = each.steps.at(-1).on === undefined ? each.steps.at(-1).name : `${each.steps[0].name}.${each.steps.at(-1).name}`
      this.byName[name] = (this.byName[name] ?? 0) + 1
      this.outcomes[{ o: 'returned', r: 'raised', c: 'wrong_type', n: 'wrong_type' }[letter]]++
      kept.push(each)
      if (digest !== news[index][0]) await this.note(each)
    }
    return kept
  }
  async difference(steps) {
    const old = await this.old.see(steps)
    if (['does not end'].includes(old[0].result)) return undefined
    const other = await this.new.see(steps)
    for (const [index, seen] of old.entries())
      for (const what of Object.keys(seen)) {
        const text = other[index]?.[what] ?? other[0].result
        if (text !== seen[what]) return { step: index, what, old: seen[what], new: text, crashed: String(seen.result).startsWith('throws: ') }
      }
    return undefined
  }
  async note({ steps, wild }) {
    const first = await this.difference(steps)
    const again = first && await this.difference(steps)
    if (!first || JSON.stringify(first) !== JSON.stringify(again)) { this.unstable++; return }
    const odd = !this.job.strict && (wild || first.crashed)
    const short = (text) => text.replace(/[\d"'].*/s, '').slice(0, 12)
    const key = `${steps[first.step].name} ${first.what} ${short(first.old)} ${short(first.new)}`
    const place = odd ? this.unusual : this.found
    const known = place.get(key)
    if (known) { known.count++; if (JSON.stringify(steps).length < JSON.stringify(known.steps).length) known.steps = steps }
    else if (place.size < 20) place.set(key, { steps, count: 1, what: first.what, crashed: first.crashed })
  }
  async explore(until, enough) {
    while (this.left(until) > 0 && this.found.size < enough) {
      const kept = await this.compare(Array.from({ length: 200 }, () => this.generator.case()))
      if (this.guided && this.left(until) > 0) {
        const sample = kept.slice(0, 60)
        const covered = await this.guide.each('covered', sample.map((each) => each.steps), [])
        for (const [index, places] of covered.entries()) {
          const fresh = places.filter((place) => !this.places.has(place))
          if (fresh.length) { fresh.forEach((place) => this.places.add(place)); this.generator.corpus.push(sample[index]) }
        }
      }
    }
  }
  async strength(share) {
    const { faults } = this.job
    const pool = [...this.generator.corpus, ...Array.from({ length: 2500 }, () => this.generator.case())].filter((each) => !each.wild)
    const lists = pool.map((each) => each.steps)
    const [first, second] = [await this.old.each('run', lists, ['', 'l']), await this.guide.each('run', lists, ['', 'l'])]
    const steady = lists.map((_, index) => index).filter((index) => first[index][1] !== 'l' && first[index][0] === second[index][0])
    if (steady.length < lists.length * 0.8)
      return `on ${lists.length - steady.length} of ${lists.length} inputs the old version does not end or answers differently from one run to the next`
    const cases = steady.map((index) => lists[index]), wanted = steady.map((index) => first[index][0])
    const found = { planted: 0, untried: 0, caught: 0, by_kind: {}, by_definition: {}, not_caught: [] }
    const queue = faults.entries(), folder = dirname(this.old.file), end = extname(this.old.file)
    const work = async (number) => {
      for (const [index, fault] of queue) {
        if (this.left(share) < 0) {
          found.untried++
          continue
        }
        const file = join(folder, `oldnew-fault-${index}${end}`)
        writeFileSync(file, fault.text)
        const runner = new Runner(file, this.job)
        let caught = false
        try {
          for (let at = 0; at < cases.length && !caught; at += 250) {
            const answers = await runner.ask('run', cases.slice(at, at + 250))
            caught = Boolean(answers.died) || answers.some((answer, n) => answer[0] !== wanted[at + n])
          }
        } catch (error) {
          if (!(error instanceof CannotLoad)) throw error
          continue // a fault that does not compile is no fault
        } finally { await runner.stop() }
        found.planted++
        for (const [group, name] of [[found.by_kind, fault.kind], [found.by_definition, fault.in]]) {
          group[name] ??= [0, 0]
          group[name][0] += caught
          group[name][1]++
        }
        if (caught) found.caught++
        else found.not_caught.push({ line: fault.line, in: fault.in, kind: fault.kind, before: fault.before, after: fault.after })
      }
    }
    await Promise.all(Array.from({ length: this.job.processes }, (_, number) => work(number)))
    found.share = found.planted ? Math.round(1e4 * found.caught / found.planted) / 1e4 : 0
    this.result.strength = found
    return ''
  }
  async speed() {
    const grown = []
    for (const target of this.generator.targets) {
      if (target.create) continue
      for (const [at, shape] of target.shapes.entries()) {
        const { steps: [step] } = { steps: [{ name: target.name, args: target.shapes.map((each) => this.generator.value(each)) }] }
        const list = Array.isArray(shape) && (shape[0] === 'array' ? shape[1] : shape[1]?.find?.((one) => one[0] === 'array')?.[1])
        const make = () => this.generator.value(Array.isArray(list) && !KINDS.includes(list[0]) ? this.generator.random.pick(list) : list || 'any', 2)
        if (list) step.args[at] = ['array', Array.from({ length: LONG }, make)]
        else if (JSON.stringify(shape).includes('string')) step.args[at] = ['v', Array.from({ length: LONG }, () => this.generator.text()).join('')]
        else continue
        grown.push({ steps: [step], wild: false })
        if (list) grown.push({ steps: [{ ...step, args: step.args.map((arg, n) => (n === at ? ['nested', 5000] : arg)) }], wild: false })
      }
    }
    if (!grown.length) return { cases: 0, large_inputs: 0, old_seconds: 0, new_seconds: 0, worst_ratio: 1, worst_times: [0, 0], worst_input: '', worst_size: 0 }
    const usable = await this.compare(grown)
    const lists = usable.map((each) => each.steps)
    const olds = await this.old.each('time', lists, Infinity), news = await this.new.each('time', lists, Infinity)
    const total = (times) => times.reduce((sum, time) => sum + (Number.isFinite(time) ? time : 1), 0)
    let worst = { ratio: 1, times: [0, 0], index: 0 }
    for (const [index, old] of olds.entries()) {
      const slow = Number.isFinite(news[index]) ? news[index] : 1
      if (slow > 0.002 && slow / Math.max(old, 1e-6) > worst.ratio) worst = { ratio: slow / Math.max(old, 1e-6), times: [old, slow], index }
    }
    const input = worst.ratio > 1 ? showCase(lists[worst.index]) : ''
    return { cases: lists.length, large_inputs: grown.length, old_seconds: total(olds), new_seconds: total(news),
      worst_ratio: Math.round(worst.ratio * 100) / 100, worst_times: worst.times, worst_size: input ? LONG : 0,
      worst_input: input.length > 300 ? `${input.slice(0, 240)} ... ${input.slice(-40)}` : input }
  }
  async described(place, most, share) {
    const found = []
    for (const known of [...place.values()].sort((a, b) => a.steps.length - b.steps.length || b.count - a.count).slice(0, most)) {
      const until = performance.now() + Math.max(1000, this.job.seconds * 1000 * share / most)
      let { steps } = known
      for (let moved = true; moved && performance.now() < until;) {
        moved = false
        for (const other of smaller(steps)) {
          if (performance.now() > until) break
          const now = await this.difference(other)
          if (now?.what === known.what && now.crashed === known.crashed) { steps = other; moved = true; break }
        }
      }
      const last = await this.difference(steps)
      if (!last) continue
      const crash = last.new.startsWith('throws: ') || last.new === 'does not end'
      found.push({ input: showCase(steps), step: last.step + 1, steps: steps.length, what: last.what, old: last.old, new: last.new,
        side: crash ? 'new' : last.old.startsWith('throws: ') ? 'old' : 'unclear',
        why: crash ? 'the new version fails where the old one answers' : last.old.startsWith('throws: ')
          ? 'the old version fails with an error it does not raise itself' : 'nothing says which result is right',
        times_seen: known.count, target: steps[last.step].name, script: reproducer(steps, this.job.path) })
    }
    return [...new Map(found.map((each) => [each.input + each.what, each])).values()]
  }
  async run() {
    const { job, result } = this
    this.old = new Runner(resolve(job.old_root, job.path), job)
    this.guide = new Runner(resolve(job.old_root, job.path), job)
    this.new = new Runner(resolve(job.new_root ?? job.old_root, job.path), job)
    const runners = [this.old, this.guide, this.new]
    let about
    try {
      about = await this.old.describe()
    } catch (error) {
      if (!(error instanceof CannotLoad)) throw error
      return { ...result, verdict: 'refused', reason: `the old version cannot be imported: ${error.message}` }
    }
    try {
      const promised = []
      try {
        const other = await this.new.describe()
        for (const [name, was] of Object.entries(about)) if (was.text !== (other[name]?.text ?? 'not there'))
          promised.push({ input: `m.${name}`, what: 'name, signature or value', old: was.text, new: other[name]?.text ?? 'not there',
            side: 'unclear', times_seen: 1, target: name, why: 'other code may rely on this name as it was' })
        result.new_public_names = Object.keys(other).filter((name) => !(name in about)).sort()
      } catch (error) {
        if (!(error instanceof CannotLoad)) throw error
        return { ...result, verdict: 'different', differences: [{ input: `import ${job.path}`, what: 'import', old: 'works', new: error.message,
          side: 'new', why: 'the new version cannot be imported', times_seen: 1, target: '' }] }
      }
      this.generator = new Generator(job, about)
      if (!this.generator.targets.length) return { ...result, verdict: 'refused', reason: 'nothing that can be called leads to the changed code' }
      this.places = new Set()
      this.guided = !job.state // loading the module again for every call makes coverage too slow to follow
      await this.explore(0.35, ENOUGH)
      let weak = []
      if (!this.found.size && !promised.length) {
        const noise = await this.strength(0.8)
        if (noise) return { ...result, verdict: 'refused', reason: noise }
        const { planted, untried, caught, share } = result.strength
        if (untried && planted < LEAST_PLANTED) weak.push(`the time was too short: only ${planted} of ${planted + untried} faults could be planted; give more seconds`)
        else if (!planted) weak.push('no fault could be planted in the changed code, so nothing shows how strong the inputs are')
        else if (share < job.min_caught) weak.push(`the inputs notice only ${caught} of ${planted} faults planted in the old code ` +
          `(${Math.round(share * 100)}%, and ${Math.round(job.min_caught * 100)}% is needed)`)
        if (job.new_root) await this.explore(0.9, 1)
        if (job.new_root && !this.found.size) result.speed = await this.speed()
      }
      if (!this.outcomes.returned) weak.push('no generated call returned normally')
      Object.assign(result, { inputs: this.ran, calls: this.calls, inputs_from_tests: 0, outcomes: this.outcomes, calls_by_name: this.byName,
        skipped_too_slow_in_old: this.limited, skipped_changing_answers: this.unstable })
      result.differences = [...promised, ...await this.described(this.found, ENOUGH, 0.4)]
      const counted = new Set(result.differences.map((each) => each.input))
      result.on_unusual_inputs = (await this.described(this.unusual, 3, 0.1)).filter((each) => !counted.has(each.input))
      if (result.differences.length || this.found.size) return { ...result, verdict: 'different' }
      if (result.speed && result.speed.worst_ratio > job.max_slowdown) return { ...result, verdict: 'slower',
        reason: `the new version takes ${result.speed.worst_ratio} times as long on some input (${job.max_slowdown} is allowed)` }
      if (!job.new_root) return { ...result, verdict: weak.length ? 'refused' : 'strong enough', reason: weak.join('; ') }
      return weak.length ? { ...result, verdict: 'refused', reason: `no difference found, but that says too little: ${weak.join('; ')}` }
        : { ...result, verdict: 'no difference found' }
    } finally {
      await Promise.all(runners.map((runner) => runner.stop()))
    }
  }
}

if (isMainThread) {
  const [jobFile, resultFile] = process.argv.slice(2)
  const comparison = new Comparison(JSON.parse(readFileSync(jobFile, 'utf8')))
  const result = await comparison.run()
  result.seconds = Math.round((performance.now() - comparison.started) / 100) / 10
  writeFileSync(resultFile, JSON.stringify(result, null, 1))
  process.exit(0)
} else await serve()
