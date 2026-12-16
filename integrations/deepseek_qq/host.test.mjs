import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import test from 'node:test';
import { createTableHost } from './host.mjs';

const KEY = 'a'.repeat(64);
const OTHER_KEY = 'b'.repeat(64);
const LINK = '1'.repeat(32);
const SESSION = 'qq-session-real';

// Run the real native child transport against an inert stdin/stdout fixture.
const HELPER = `
import { existsSync, readFileSync, appendFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { createInterface } from 'node:readline';
const [command, flag, link] = process.argv.slice(2);
if (command !== 'qq-session' || flag !== '--link') throw new Error('invalid child arguments');
const directory = dirname(link);
const route = join(directory, 'fixture-route.json');
const replies = join(directory, 'fixture-replies.jsonl');
const retry = join(directory, 'fixture-retry');
for await (const line of createInterface({ input: process.stdin })) {
  const request = JSON.parse(line);
  const current = JSON.parse(readFileSync(route, 'utf8'));
  if (current.hang && !existsSync(join(directory, 'fixture-hung'))) {
    writeFileSync(join(directory, 'fixture-hung'), '1');
    continue;
  }
  let result = { ok: false, error: 'stale' };
  if (request.op === 'next') {
    appendFileSync(join(directory, 'fixture-polls'), '1');
    result = {
      ok: true,
      turn: current.turn,
      ...(current.mediaUnsupported ? { mediaUnsupported: current.mediaUnsupported } : {}),
    };
  }
  if (request.op === 'reply' && request.key === current.turn?.key) {
    if (current.retry && !existsSync(retry)) {
      writeFileSync(retry, '1');
      result = { ok: false, retryable: true, error: 'temporary' };
    } else {
      appendFileSync(replies, JSON.stringify(request) + '\\n');
      result = { ok: true, queued: true };
    }
  }
  process.stdout.write(JSON.stringify(result) + '\\n');
}
`;

function fixture(t, options = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'loreport-qq-host-'));
  const packagePath = join(dir, 'helper.mjs');
  const route = join(dir, 'fixture-route.json');
  const replies = join(dir, 'fixture-replies.jsonl');
  const polls = join(dir, 'fixture-polls');
  const journal = join(dir, 'byoh-host.json');
  const linkFile = join(dir, 'byoh-link.json');
  writeFileSync(packagePath, HELPER);
  const link = {
    version: 1, linkId: LINK, conversation: 'group:123', room: 'room', seat: 'seat',
    python: process.execPath, package: packagePath, exchange: dir,
  };
  const binding = { sessionId: SESSION, role: 'selected role', memory: 'formatted QQ memory' };
  const calls = [];
  const errors = [];
  const hosts = [];
  const setOffer = (turn = { key: KEY, material: { facts: 'seat-only material' } }, flags = {}) => {
    writeFileSync(route, JSON.stringify({ turn, ...flags }));
  };
  const setLink = (config = link) => writeFileSync(linkFile, JSON.stringify(config));
  const getReplies = () => !existsSync(replies) ? [] : readFileSync(replies, 'utf8').trim().split('\n').map(JSON.parse);
  const getPolls = () => !existsSync(polls) ? 0 : readFileSync(polls).length;
  const make = () => {
    const host = createTableHost({
      stateDir: dir, pollMs: 20, commandTimeoutMs: 1000,
      resolveBinding: (key) => key === link.conversation ? binding : null,
      onError: (error) => errors.push(error), allowReply: () => true,
      ...options,
      prompt: (...args) => {
        calls.push(args);
        return options.prompt?.(...args);
      },
    });
    hosts.push(host);
    return host;
  };
  const next = () => calls.at(-1)?.[1];
  setOffer();
  t.after(() => {
    for (const host of hosts) host.stop();
    rmSync(dir, { recursive: true, force: true });
  });
  return { dir, link, binding, calls, errors, journal, make, next, setOffer, setLink, getReplies, getPolls };
}

async function until(predicate) {
  const deadline = Date.now() + 3500;
  while (!predicate()) {
    assert.ok(Date.now() < deadline, 'expected fixture activity before timeout');
    await delay(15);
  }
}

function events(sessionId = SESSION, from = 0) {
  let seq = from;
  const event = (type, data, properties = {}) => ({ type, seq: ++seq, time: Date.now(), data, ...properties });
  return {
    sessionId,
    start: (turn) => event('turn/start', { turn }),
    user: (rpcId, kind = 'user') => event('user/message', { source: { kind, rpcId }, content: [] }, { surfaceOp: 'append' }),
    assistant: (turn, text) => event('assistant/message', { turn, message: { content: [{ type: 'text', text }] } }),
    chunk: (turn) => event('assistant/chunk', { turn, text: 'ignore this streaming chunk' }),
    end: (turn, kind = 'completed') => event('turn/end', { turn, reason: { kind } }),
  };
}

function send(host, stream, event) {
  return host.observe(stream.sessionId, event);
}

function play(host, stream, turn, id, text) {
  return [stream.start(turn), stream.user(id), stream.assistant(turn, text), stream.end(turn)]
    .map((event) => send(host, stream, event));
}

test('inactive by default and after invalid opt-in', async (t) => {
  const f = fixture(t);
  const host = f.make();
  host.start();
  await delay(45);
  assert.deepEqual(f.calls, []);
  assert.equal(existsSync(f.journal), false);
  assert.equal(host.tracksSession(SESSION), false);
  f.setLink({ ...f.link, conversation: 'unconfigured' });
  await until(() => f.errors.length);
  assert.deepEqual(f.calls, []);
});

test('passes shared personality material with explicit QQ and tabletop precedence', async (t) => {
  const f = fixture(t);
  const material = {
    job: { channel: 'ic', text: '开门吗？' },
    context: {
      master_card: { text: '温和谨慎', documents: true },
      shared_persona: { notes: '熟悉的说话方式', public_memories: [{ text: '公开回忆' }] },
      persona: { notes: '角色笔记', growth: [{ text: '成长' }] },
      campaign: { notes: '战役笔记', facts: [{ text: '已验证事实' }] },
    },
    cards: { persona: '旧人格卡', memory: ['旧记忆卡'] },
  };
  f.setLink();
  f.setOffer({ key: KEY, material });
  const host = f.make();
  host.start();
  await until(() => f.calls.length);
  const prompt = f.calls[0][2];
  const [instructions, input] = prompt.split('\n\n');
  assert.match(instructions, /original QQ system and safety rules/);
  assert.match(instructions, /table character and room rules take precedence/);
  assert.match(instructions, /OOC and lobby.*master card.*primary personality/);
  assert.match(instructions, /selected QQ persona is a fallback/);
  assert.match(instructions, /--persona-card.*fallback.*supplement/);
  assert.match(instructions, /--memory-card.*cannot override the verified audience/);
  assert.match(instructions, /does not authorize reading documents, accessing paths, or using tools/);
  const submitted = JSON.parse(input);
  assert.equal(submitted.role, 'selected role');
  assert.equal(submitted.memory, 'formatted QQ memory');
  assert.deepEqual(submitted.material, material);
});

test('uses the paired session, preserves native queue events, and delivers the matching completion once', async (t) => {
  const checked = [];
  const f = fixture(t, { allowReply: (text) => { checked.push(JSON.parse(text)); return true; } });
  f.setLink();
  f.setOffer({ key: KEY, material: { facts: '可见'.repeat(20000) } }, { retry: true });
  const host = f.make();
  const stream = events();
  send(host, stream, stream.start(3));
  send(host, stream, stream.user('regular-qq-request'));
  host.start();
  await until(() => f.calls.length);
  const id = `loreport-byoh:${LINK}:${KEY}`;
  assert.deepEqual(f.calls[0].slice(0, 2), [SESSION, id]);
  assert.match(f.calls[0][2], /selected role.*formatted QQ memory.*可见/);
  assert.equal(host.tracksSession(SESSION), true);
  assert.equal(host.blocksQQTools(SESSION), false);
  host.disconnected();
  assert.equal(host.blocksQQTools(SESSION), true);
  assert.equal(send(host, stream, stream.assistant(3, 'normal QQ answer')), false);
  assert.equal(send(host, stream, stream.end(3)), false);
  assert.equal(host.blocksQQTools(SESSION), true);
  const wrong = events('unrelated-session');
  assert.deepEqual(play(host, wrong, 4, id, 'wrong session'), [false, true, true, true]);
  assert.equal(send(host, stream, stream.start(4)), false);
  assert.equal(send(host, stream, stream.user('', 'runtime-context')), false);
  assert.equal(send(host, stream, stream.user(id)), true);
  assert.equal(host.isGameTurn(SESSION), true);
  assert.equal(send(host, stream, stream.chunk(4)), true);
  const response = {
    text: '谨慎开门。', aside: '先判定', intents: [{ op: 'game.roll', data: { expression: '1d100' } }], continue: true,
  };
  assert.equal(send(host, stream, stream.assistant(4, `\`\`\`json\n${JSON.stringify(response)}\n\`\`\``)), true);
  const end = stream.end(4);
  assert.equal(send(host, stream, end), true);
  assert.equal(send(host, stream, end), true);
  await until(() => f.getReplies().length);
  await delay(75);
  assert.deepEqual(f.getReplies(), [{ op: 'reply', key: KEY, response }]);
  assert.deepEqual(checked, [response, response]);
  assert.equal(f.calls.length, 1);
  assert.equal(host.blocksQQTools(SESSION), false);
  assert.match(readFileSync(f.journal, 'utf8'), /"closed":true/);
  assert.doesNotMatch(readFileSync(f.journal, 'utf8'), /selected role|formatted QQ memory|谨慎开门/);
  assert.deepEqual(play(host, stream, 5, 'later-qq-request', 'native reply'), [false, false, false, false]);
});

test('drops mixed game turns and keeps their frames away from QQ routing', async (t) => {
  const f = fixture(t);
  f.setLink();
  const host = f.make();
  host.start();
  await until(() => f.calls.length);
  const stream = events();
  send(host, stream, stream.start(1));
  assert.equal(send(host, stream, stream.user(f.next())), true);
  assert.equal(send(host, stream, stream.user('native-steer')), true);
  assert.equal(send(host, stream, stream.assistant(1, 'mixed reply')), true);
  assert.equal(send(host, stream, stream.end(1)), true);
  await delay(80);
  assert.deepEqual(f.getReplies(), []);
  assert.equal(f.calls.length, 1);
  f.setOffer({ key: OTHER_KEY, material: {} });
  await until(() => f.calls.length === 2);
  send(host, stream, stream.start(2));
  assert.equal(send(host, stream, stream.user('native-first')), false);
  assert.equal(send(host, stream, stream.user(f.next())), true);
  assert.equal(send(host, stream, stream.assistant(2, 'second mixed reply')), true);
  assert.equal(send(host, stream, stream.end(2)), true);
  await delay(80);
  assert.deepEqual(f.getReplies(), []);
});

test('recovers the current durable turn after restart without publishing old history', async (t) => {
  const f = fixture(t);
  f.setLink();
  const first = f.make();
  first.start();
  await until(() => f.calls.length);
  const id = f.next();
  first.stop();
  const stream = events();
  const old = `loreport-byoh:${LINK}:${OTHER_KEY}`;
  const history = [stream.start(1), stream.user(old), stream.assistant(1, 'historical'), stream.end(1),
    stream.start(2), stream.user(id), stream.assistant(2, 'current plain text')];
  const second = f.make();
  second.restore(SESSION, history.map((event) => ({ type: 'event', event })));
  assert.equal(second.isGameTurn(SESSION), true);
  assert.equal(second.blocksQQTools(SESSION), true);
  second.start();
  assert.equal(send(second, stream, stream.end(2)), true);
  await until(() => f.getReplies().length);
  await delay(50);
  assert.deepEqual(f.getReplies(), [{ op: 'reply', key: KEY, response: { text: 'current plain text' } }]);
  assert.equal(f.calls.length, 1);
});

test('does not submit a second prompt while DSH hands off a claimed input to its durable log', async (t) => {
  for (const outcome of ['accepted', 'ambiguous', 'unresolved']) {
    await t.test(outcome, async (sub) => {
      const f = fixture(sub, {
        async prompt() {
          const [receipt] = JSON.parse(readFileSync(f.journal, 'utf8')).entries;
          assert.equal(receipt.admission, 'attempted');
          if (outcome === 'ambiguous') throw new Error('connection lost after submission');
          if (outcome === 'unresolved') return new Promise(() => {});
        },
      });
      f.setLink();
      const first = f.make();
      first.start();
      await until(() => f.calls.length === 1);
      if (outcome === 'ambiguous') await until(() => f.errors.length === 1);
      const disposition = outcome === 'accepted' ? 'accepted' : 'attempted';
      await until(() => readFileSync(f.journal, 'utf8').includes(`"admission":"${disposition}"`));
      const id = f.next();
      first.stop();
      const before = f.getPolls();
      const second = f.make();
      const stream = events();
      // The native queue already claimed this input, but its user/message does not exist yet.
      second.restore(SESSION, [{ type: 'event', event: stream.start(1) }]);
      second.start();
      await until(() => f.getPolls() >= before + 3);
      assert.equal(f.calls.length, 1);
      assert.equal(second.blocksQQTools(SESSION), true);
      assert.equal(send(second, stream, stream.user(id)), true);
      assert.equal(send(second, stream, stream.assistant(1, 'recovered')), true);
      assert.equal(send(second, stream, stream.end(1)), true);
      await until(() => f.getReplies().length === 1);
      assert.equal(f.getReplies()[0].response.text, 'recovered');
    });
  }
});

test('can retry a local preflight proved to have sent no DSH RPC', async (t) => {
  const f = fixture(t, {
    prompt() {
      if (f.calls.length === 1) {
        throw Object.assign(new Error('missing local DSH connection'), { code: 'BYOH_NOT_ADMITTED' });
      }
    },
  });
  f.setLink();
  const first = f.make();
  first.start();
  await until(() => f.calls.length === 1 && readFileSync(f.journal, 'utf8').includes('"admission":"pending"'));
  first.stop();
  const second = f.make();
  second.start();
  await until(() => f.calls.length === 2);
  assert.equal(f.calls[0][1], f.calls[1][1]);
  assert.deepEqual(play(second, events(), 1, f.next(), 'retried'), [false, true, true, true]);
  await until(() => f.getReplies().length === 1);
});

test('keeps authoritative native-tool guards for a detached session across restart and receipt pruning', async (t) => {
  const f = fixture(t);
  f.setLink();
  const first = f.make();
  first.start();
  await until(() => f.calls.length === 1);
  const oldRequest = f.next();
  first.stop();

  rmSync(join(f.dir, 'byoh-link.json'));
  const detached = f.make();
  assert.equal(detached.tracksSession(SESSION), true);
  assert.equal(detached.tracksSession('untouched-session'), false);
  detached.start();
  await until(() => readFileSync(f.journal, 'utf8').includes('"closed":true'));
  assert.equal(detached.tracksSession(SESSION), true);
  detached.stop();

  // Preserve the recorded session provenance while exercising normal expiry of the old turn receipt.
  const previous = JSON.parse(readFileSync(f.journal, 'utf8'));
  const age = 8 * 24 * 60 * 60 * 1000;
  previous.entries[0].created -= age;
  previous.entries[0].deadline -= age;
  writeFileSync(f.journal, JSON.stringify(previous));
  f.binding.sessionId = 'another-paired-session';
  f.setLink({ ...f.link, linkId: '2'.repeat(32) });
  f.setOffer({ key: OTHER_KEY, material: {} });
  const replacement = f.make();
  replacement.start();
  await until(() => f.calls.length === 2);
  assert.equal(JSON.parse(readFileSync(f.journal, 'utf8')).entries.length, 1);
  replacement.stop();

  const restarted = f.make();
  assert.equal(restarted.tracksSession(SESSION), true);
  assert.equal(restarted.tracksSession(f.binding.sessionId), true);
  assert.equal(restarted.tracksSession('untouched-session'), false);
  assert.deepEqual(play(restarted, events(), 1, oldRequest, 'late game reply'), [false, true, true, true]);
  assert.deepEqual(f.getReplies(), []);
});

test('requires authoritative native-tool checks when the provenance journal is unreadable', (t) => {
  const f = fixture(t);
  writeFileSync(f.journal, '{malformed');
  const host = f.make();
  assert.equal(host.tracksSession(SESSION), true);
  assert.equal(host.blocksQQTools(SESSION), true);
  assert.equal(f.errors.length, 1);
});

test('rejects a matching historical RPC older than its current local receipt', async (t) => {
  const f = fixture(t);
  f.setLink();
  const host = f.make();
  host.start();
  await until(() => f.calls.length);
  const stream = events();
  const records = [stream.start(1), stream.user(f.next()), stream.assistant(1, 'older reply'), stream.end(1)]
    .map((event) => ({ type: 'event', event: { ...event, time: event.time - 60_000 } }));
  host.restore(SESSION, records);
  await delay(90);
  assert.deepEqual(f.getReplies(), []);
});

test('suppresses completions after binding reset, withdrawal, and turn deadline', async (t) => {
  await t.test('reset', async (sub) => {
    const f = fixture(sub);
    f.setLink();
    const host = f.make();
    host.start();
    await until(() => f.calls.length);
    f.binding.sessionId = 'reset-session';
    assert.deepEqual(play(host, events(), 1, f.next(), 'old seat'), [false, true, true, true]);
    await delay(90);
    assert.deepEqual(f.getReplies(), []);
    assert.equal(f.calls.length, 1);
  });

  await t.test('withdrawal', async (sub) => {
    const f = fixture(sub);
    f.setLink();
    const host = f.make();
    host.start();
    await until(() => f.calls.length);
    f.setOffer(null);
    await until(() => readFileSync(f.journal, 'utf8').includes('"closed":true'));
    assert.deepEqual(play(host, events(), 1, f.next(), 'withdrawn'), [false, true, true, true]);
    f.setOffer();
    await delay(90);
    assert.deepEqual(f.getReplies(), []);
    assert.equal(f.calls.length, 1);
  });

  await t.test('local link replacement', async (sub) => {
    const f = fixture(sub);
    f.setLink();
    const host = f.make();
    host.start();
    await until(() => f.calls.length);
    const initial = f.next();
    f.setLink({ ...f.link, linkId: '2'.repeat(32) });
    assert.deepEqual(play(host, events(), 1, initial, 'old link'), [false, true, true, true]);
    await until(() => f.calls.length === 2);
    assert.notEqual(f.next(), initial);
    assert.deepEqual(f.getReplies(), []);
  });

  await t.test('deadline', async (sub) => {
    const f = fixture(sub, { turnTimeoutMs: 80 });
    f.setLink();
    const host = f.make();
    host.start();
    await until(() => f.calls.length);
    const stream = events();
    send(host, stream, stream.start(1));
    send(host, stream, stream.user(f.next()));
    await until(() => readFileSync(f.journal, 'utf8').includes('"closed":true'));
    assert.equal(host.blocksQQTools(SESSION), true);
    assert.equal(send(host, stream, stream.assistant(1, 'late')), true);
    assert.equal(send(host, stream, stream.end(1)), true);
    assert.equal(host.blocksQQTools(SESSION), false);
    assert.deepEqual(f.getReplies(), []);
  });
});

test('restarts a timed-out helper and continues to poll', async (t) => {
  const f = fixture(t, { commandTimeoutMs: 600 });
  f.setLink();
  f.setOffer({ key: KEY, material: {} }, { hang: true });
  const host = f.make();
  host.start();
  await until(() => f.calls.length);
  assert.deepEqual(play(host, events(), 1, f.next(), 'working'), [false, true, true, true]);
  await until(() => f.getReplies().length);
  assert.equal(f.errors.length, 1);
});

test('filters the complete reply and settles prompts above the budget', async (t) => {
  const f = fixture(t, { allowReply: (text) => !text.includes('denied') });
  f.setLink();
  f.setOffer({ key: KEY, material: { facts: 'x'.repeat(270000) } });
  const host = f.make();
  host.start();
  await until(() => f.errors.length);
  assert.equal(f.calls.length, 0);
  assert.match(readFileSync(f.journal, 'utf8'), /"closed":true/);
  f.setOffer({ key: OTHER_KEY, material: {} });
  await until(() => f.calls.length);
  play(host, events(), 1, f.next(), '{"text":"fine","intents":[{"op":"game.roll","data":{"expression":"denied"}}]}');
  await until(() => f.errors.length === 2);
  assert.deepEqual(f.getReplies(), []);
});

test('strips think blocks and null optional fields and preserves CoC/DnD roll parameters', async (t) => {
  const f = fixture(t);
  f.setLink();
  const host = f.make();
  host.start();
  await until(() => f.calls.length);
  const raw = [
    '<think>reasoning about the roll</think>',
    '```json',
    JSON.stringify({
      text: '我仔细搜查书桌抽屉。',
      aside: null,
      intents: [{ op: 'game.roll', data: { system: 'coc', attribute: '侦查', target: 65, bonus: 1 } }],
      continue: null,
    }),
    '```',
  ].join('\n');
  play(host, events(), 1, f.next(), raw);
  await until(() => f.getReplies().length === 1);
  assert.deepEqual(f.getReplies()[0], {
    op: 'reply',
    key: KEY,
    response: {
      text: '我仔细搜查书桌抽屉。',
      intents: [{ op: 'game.roll', data: { system: 'coc', attribute: '侦查', target: 65, bonus: 1 } }],
    },
  });
});

test('rejects combined text and aside exceeding 16000 characters', async (t) => {
  const f = fixture(t);
  f.setLink();
  const host = f.make();
  host.start();
  await until(() => f.calls.length);
  const oversized = JSON.stringify({ text: 'a'.repeat(15800), aside: 'b'.repeat(300) });
  play(host, events(), 1, f.next(), oversized);
  await until(() => readFileSync(f.journal, 'utf8').includes('"closed":true'));
  assert.deepEqual(f.getReplies(), []);
});

test('reports mediaUnsupported from helper without submitting a prompt to QQ', async (t) => {
  const f = fixture(t);
  f.setLink();
  f.setOffer(null, {
    mediaUnsupported: {
      key: KEY,
      reason: 'DeepSeek QQ 共享会话不支持传图，未送达图片：event 42 第 1 张（clue.png）',
      images: [{ eventId: 42, id: 'a'.repeat(24), ord: 0, name: 'clue.png' }],
    },
  });
  const host = f.make();
  host.start();
  await until(() => f.errors.length);
  await delay(60);
  assert.equal(f.calls.length, 0);
  assert.match(f.errors[0], /不支持传图/);
  assert.match(f.errors[0], /clue\.png/);
});

test('refuses to submit a turn carrying chat attachments directly to QQ prompt', async (t) => {
  const f = fixture(t);
  f.setLink();
  f.setOffer({
    key: KEY,
    material: {
      job: {
        channel: 'ic',
        text: '图里是什么？',
        event: {
          id: 77,
          attachments: [{ id: 'b'.repeat(24), ord: 0, kind: 'image', name: 'mystery.png', mime: 'image/png' }],
        },
      },
      context: {},
    },
  });
  const host = f.make();
  host.start();
  await until(() => f.errors.length);
  await delay(60);
  assert.equal(f.calls.length, 0);
  assert.match(f.errors[0], /event 77/);
  assert.match(f.errors[0], /mystery\.png/);
  assert.match(readFileSync(f.journal, 'utf8'), /"closed":true/);
});
