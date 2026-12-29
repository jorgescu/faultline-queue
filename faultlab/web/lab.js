'use strict';
const LAB = window.__FAULTLAB_LAB__;
const by = id => document.getElementById(id);
const PHASES = new Set(['QUEUED','LEASED','RUNNING','RETRY_WAIT','DEAD_LETTER','SUCCEEDED','CANCELLED','REQUEUED']);
const TX_COMMIT = new Set(['OUTBOX_COMMITTED','OUTBOX_REUSED']);
const RECOVERY_KINDS = new Set(['OUTBOX_REUSED','EFFECT_RECORDED','SUCCEEDED']);
const VIOLATION_KINDS = new Set(['CRASH_WINDOW','LEASE_EXPIRED','DB_DISCONNECT']);
let current = LAB.scenario_order[0];
let compare = LAB.scenario_order.length > 1 ? LAB.scenario_order[1] : current;
let cursor = 0; // exclusive prefix length of the flattened journal shown
let playing = false, playTimer = null;

function el(tag, text, cls){ const n=document.createElement(tag); if(text!==undefined)n.textContent=text; if(cls)n.className=cls; return n; }
function fmt(name){ return name.replace(/_/g,' '); }

// Flatten a scenario's journals into one ordered event list (single-job
// scenarios are the common case; multi-job sorts by seq within each job, jobs
// in id order — deterministic and stable).
function flatten(name){
  const sc = LAB.scenarios[name];
  const rows = [];
  for (const jid of Object.keys(sc.journals).sort()){
    for (const r of sc.journals[jid]) rows.push({...r, job: jid});
  }
  rows.sort((a,b)=>a.seq-b.seq);
  return rows;
}
// Derive the state after consuming prefix[0:cursor].
function derive(prefix){
  const st = {token:0, attempt:0, outbox:0, effects:0, phase:null, lease:'none'};
  for (const e of prefix){
    if (PHASES.has(e.kind)){
      st.phase = e.kind === 'REQUEUED' ? 'QUEUED' : e.kind;
      st.lease = ['LEASED','RUNNING'].includes(st.phase) ? 'held' : 'none';
    }
    if (e.kind === 'LEASE_EXPIRED') st.lease = 'expired';
    // Operator repair starts a fresh retry budget but preserves the fence.
    if (e.kind === 'REQUEUED') st.attempt = 0;
    if (e.token > st.token) st.token = e.token;
    if (e.kind === 'LEASED') st.attempt += 1;
    if (e.kind === 'OUTBOX_COMMITTED' || e.kind === 'OUTBOX_REUSED') st.outbox = 1;
    if (e.kind === 'EFFECT_RECORDED') st.effects = 1;
  }
  return st;
}
function boundary(e){
  if (e.kind === 'RUNNING') return 'open';
  if (TX_COMMIT.has(e.kind)) return 'commit';
  return '';
}
function renderScenarioList(){
  const list = by('scenarioList');
  list.replaceChildren();
  for (const name of LAB.scenario_order){
    const sc = LAB.scenarios[name];
    const b = el('button', fmt(name), 'scenario-btn');
    b.type = 'button';
    b.setAttribute('aria-pressed', String(name === current));
    const badge = el('span', sc.violations.length ? '✗' : '✓');
    badge.className = 'badge' + (sc.violations.length ? ' bad' : '');
    b.append(badge);
    b.onclick = () => {
      stopPlay();
      current = name;
      renderAll();
      list.querySelector('[aria-pressed="true"]')?.focus({preventScroll:true});
    };
    list.append(b);
  }
  const sel = by('compareSel');
  sel.replaceChildren();
  for (const name of LAB.scenario_order){
    const o = el('option', fmt(name)); o.value = name; sel.append(o);
  }
  sel.value = compare;
  sel.onchange = () => { compare = sel.value; renderComparison(); };
}

function renderHeader(){
  const sc = LAB.scenarios[current];
  const jobs = Object.values(sc.jobs);
  const final = jobs.length ? jobs[0].final : null;
  by('jobTitle').textContent = fmt(current);
  by('scenarioMeta').textContent = current === 'clean_control'
    ? 'Baseline control · no injected fault · ' + jobs.length + ' job(s)'
    : 'Injected fault · ' + jobs.length + ' job(s) · seed ' + LAB.seed;
  const state = final ? final.state : '—';
  const badge = by('stateBadge');
  badge.textContent = 'Final · ' + state;
  badge.className = 'badge' + (state === 'DEAD_LETTER' || sc.violations.length ? ' bad' : '');
  const meters = by('meters');
  meters.replaceChildren();
  const agg = jobs.reduce((a, j) => ({
    attempt: a.attempt + j.final.attempt, effects: a.effects + j.final.effects,
    outbox: a.outbox + j.final.outbox, jobs: a.jobs + 1,
    dead: a.dead + (j.final.state === 'DEAD_LETTER' ? 1 : 0),
    max: Math.max(a.max, j.final.max_attempts || 0),
  }), {attempt:0, effects:0, outbox:0, jobs:0, dead:0, max:0});
  for (const [label, value] of [['Jobs', agg.jobs], ['Final cycle attempts', agg.attempt],
      ['Outbox intents', agg.outbox], ['Effects', agg.effects],
      ['Dead-lettered', agg.dead]]){
    const d = el('div'); d.append(el('span', label), el('b', String(value))); meters.append(d);
  }
  by('scenarioHint').textContent = sc.notes.join(' ');
}

function renderTimelines(prefix){
  const sc = LAB.scenarios[current];
  const maxT = Math.max(1, ...Object.values(sc.timelines).flat().map(a => a.t + (a.until ? 0 : 0)));
  const endT = Math.max(1, ...Object.values(sc.timelines).flat().map(a => a.until || a.t));
  const cursorT = prefix.length ? prefix[prefix.length-1].at : 0;
  const wrap = by('timelines');
  wrap.replaceChildren();
  for (const worker of sc.workers){
    const row = el('div', undefined, 'tl-row');
    row.append(el('span', worker, 'tl-label'));
    const track = el('div', undefined, 'tl-track');
    for (const a of sc.timelines[worker]){
      const seg = el('div', undefined, 'tl-seg');
      const start = a.t, dur = Math.max(4, (a.until ? a.until - a.t : 30));
      seg.style.left = (start / endT * 100) + '%';
      seg.style.width = Math.max(0.6, dur / endT * 100) + '%';
      if (['crash-before-commit','crash-after-commit','stale-ack','stale-publish','inject-disconnect'].includes(a.op)) seg.className += ' crash';
      else if (a.op === 'wait-backoff' || a.op === 'reap' || a.op === 'retry') seg.className += ' wait';
      else seg.className += ' work';
      seg.title = a.op + ' @t=' + a.t + (a.token !== undefined ? ' token=' + a.token : '');
      track.append(seg);
    }
    const cur = el('div', undefined, 'tl-cursor');
    cur.style.left = Math.min(100, cursorT / endT * 100) + '%';
    track.append(cur);
    row.append(track);
    wrap.append(row);
  }
}
function chip(label, on, bad){
  const c = el('span', label, 'chip ' + (on ? (bad ? 'on bad' : 'on') : 'off'));
  if (on) c.setAttribute('aria-current', 'true');
  return c;
}
function renderState(prefix){
  const st = derive(prefix);
  const sc = LAB.scenarios[current];
  const wrap = by('statePanels');
  wrap.replaceChildren();
  const row = el('div', undefined, 'state-row');
  row.append(el('strong', 'Job state: '));
  if (!st.phase) row.append(el('span', 'Before first event'));
  for (const p of ['QUEUED','LEASED','RUNNING','RETRY_WAIT','DEAD_LETTER','SUCCEEDED','CANCELLED'])
    row.append(chip(p, st.phase === p, p === 'DEAD_LETTER' || p === 'CANCELLED'));
  wrap.append(row);
  const row2 = el('div', undefined, 'state-row');
  row2.append(el('strong', 'Fencing token: '), el('b', String(st.token), 'mono'));
  row2.append(el('strong', '  Attempt: '), el('b', String(st.attempt), 'mono'));
  wrap.append(row2);
  const row3 = el('div', undefined, 'state-row');
  row3.append(el('strong', 'Lease: '), chip(st.lease, st.lease !== 'none', st.lease === 'expired'));
  row3.append(el('strong', '  Outbox: '), chip(st.outbox ? 'intent committed' : 'none', !!st.outbox));
  row3.append(el('strong', '  Effect: '), chip(st.effects ? 'recorded' : 'pending', !!st.effects));
  wrap.append(row3);
  // Violation chips for injection kinds seen so far.
  const seen = prefix.filter(e => VIOLATION_KINDS.has(e.kind));
  if (seen.length){
    const row4 = el('div', undefined, 'state-row');
    row4.append(el('strong', 'Injected failures: '));
    for (const e of seen) row4.append(chip(e.kind, true, true));
    wrap.append(row4);
  }
}

function renderJournal(prefix){
  const body = by('journalBody');
  body.replaceChildren();
  const sc = LAB.scenarios[current];
  prefix.forEach((e, i) => {
    const tr = el('tr');
    if (i === prefix.length - 1) tr.className = 'current';
    else if (RECOVERY_KINDS.has(e.kind)) tr.className = 'recovery';
    for (const v of [e.seq, e.kind, e.token, boundary(e), e.detail]){
      tr.append(el('td', v === undefined ? '' : String(v)));
    }
    body.append(tr);
  });
  const total = flatten(current).length;
  by('eventCount').textContent = prefix.length + ' / ' + total + ' events';
}

function renderInjectionRecovery(){
  const sc = LAB.scenarios[current];
  const inj = by('injections'); inj.replaceChildren();
  if (!sc.injection_points.length) inj.append(el('p', 'No failure-injection actions in this schedule.', 'hint'));
  for (const p of sc.injection_points){
    const d = el('div', undefined, 'kv');
    d.append(el('span', p.op + ' · ' + p.actor), el('b', 't=' + p.t));
    inj.append(d);
  }
  const rec = by('recovery'); rec.replaceChildren();
  if (!sc.recovery_transitions.length) rec.append(el('p', 'No recovery actions in this schedule.', 'hint'));
  for (const p of sc.recovery_transitions){
    const d = el('div', undefined, 'kv');
    d.append(el('span', p.op + ' · ' + p.actor), el('b', 't=' + p.t));
    rec.append(d);
  }
}
function renderViolations(){
  const sc = LAB.scenarios[current];
  const badge = by('invariantBadge');
  const wrap = by('violations');
  wrap.replaceChildren();
  if (!sc.violations.length){
    badge.textContent = 'NO VIOLATIONS'; badge.className = 'badge';
    wrap.append(el('p', 'All invariants hold for this scenario: idempotency, ownership/fencing, terminal absorption and effect de-duplication are satisfied (see faultlab/invariants.py).', 'hint'));
  } else {
    badge.textContent = sc.violations.length + ' VIOLATION(S)'; badge.className = 'badge bad';
    for (const v of sc.violations){
      const d = el('div', undefined, 'kv');
      d.append(el('span', v.invariant + ' · ' + (v.job_id || '')), el('b', v.detail));
      wrap.append(d);
    }
  }
}

function scenarioAggregate(name){
  const sc = LAB.scenarios[name];
  const jobs = Object.values(sc.jobs);
  return jobs.reduce((a, j) => ({
    attempt: a.attempt + j.final.attempt, effects: a.effects + j.final.effects,
    outbox: a.outbox + j.final.outbox, jobs: a.jobs + 1,
    dead: a.dead + (j.final.state === 'DEAD_LETTER' ? 1 : 0),
    succ: a.succ + (j.final.state === 'SUCCEEDED' ? 1 : 0),
  }), {attempt:0, effects:0, outbox:0, jobs:0, dead:0, succ:0});
}

function renderComparison(){
  const a = current, b = compare;
  const A = scenarioAggregate(a), B = scenarioAggregate(b);
  by('compareTitle').textContent = fmt(a) + '  vs  ' + fmt(b);
  const grid = by('compareGrid');
  grid.replaceChildren();
  for (const [name, agg] of [[a, A], [b, B]]){
    const col = el('div', undefined, 'compare-col');
    col.append(el('h3', fmt(name)));
    for (const [label, va, vb] of [['Jobs', agg.jobs, null], ['Final cycle attempts', agg.attempt, null],
        ['Outbox intents', agg.outbox, null], ['Effects', agg.effects, null],
        ['Succeeded', agg.succ, null], ['Dead-lettered', agg.dead, null]]){
      const kv = el('div', undefined, 'kv');
      kv.append(el('span', label), el('b', String(va)));
      col.append(kv);
    }
    grid.append(col);
  }
  // Diff line: effects must equal outbox in both (one effect per intent).
  const okA = A.effects === A.outbox, okB = B.effects === B.outbox;
  by('compareNote').textContent = (okA && okB)
    ? 'Both counts match in each scenario. See per-job checks for at-least-once execution with effect de-duplication.'
    : 'A scenario shows an effects/outbox mismatch — inspect the invariant report.';
  by('compareNote').className = 'hint ' + ((okA && okB) ? 'diff-same' : 'diff-diff');
}

function renderCounterexamples(){
  const wrap = by('counterexamples');
  wrap.replaceChildren();
  const cx = LAB.counterexamples || {};
  for (const [name, rep] of Object.entries(cx)){
    const det = rep.detection || {};
    const d = el('div', undefined, 'kv');
    d.append(el('span', name + ' (' + (rep.broken_model || 'broken model') + ')'),
      el('b', det.broken_detected ? 'detected ✓' : 'NOT detected ✗'));
    wrap.append(d);
    if (det.broken_families) {
      wrap.append(el('p', 'Triggered invariant families: ' + det.broken_families.join(', ') +
        '. The correct model stays clean; the broken model is caught by the same checker.', 'hint'));
    }
  }
}
function stopPlay(){
  playing = false;
  if (playTimer){ clearInterval(playTimer); playTimer = null; }
  by('playBtn').textContent = 'Play';
  by('playBtn').setAttribute('aria-label', 'Play');
}
function startPlay(){
  const total = flatten(current).length;
  if (cursor >= total){ cursor = 0; renderStepped(); }
  playing = true;
  by('playBtn').textContent = 'Pause';
  by('playBtn').setAttribute('aria-label', 'Pause');
  playTimer = setInterval(() => {
    if (cursor >= flatten(current).length){ stopPlay(); return; }
    cursor += 1; renderStepped();
  }, 700);
}
function step(delta){
  stopPlay();
  const total = flatten(current).length;
  cursor = Math.max(0, Math.min(total, cursor + delta));
  renderStepped();
}
function renderStepped(){
  const prefix = flatten(current).slice(0, cursor);
  by('stepRange').max = String(flatten(current).length);
  by('stepRange').value = String(cursor);
  const last = prefix.length ? prefix[prefix.length-1] : null;
  by('stepOut').textContent = last ? ('seq ' + last.seq + ' · ' + last.kind) : 'before first event';
  by('prevBtn').disabled = cursor <= 0;
  by('nextBtn').disabled = cursor >= flatten(current).length;
  renderHeader(); renderTimelines(prefix); renderState(prefix); renderJournal(prefix);
}
function renderAll(){
  renderScenarioList(); renderInjectionRecovery(); renderViolations();
  renderComparison(); renderCounterexamples();
  cursor = flatten(current).length; // default: show the full journal
  renderStepped();
}

// Keyboard: ArrowLeft/Right step, Space toggles play, Home/End jump.
document.addEventListener('keydown', (e) => {
  if (e.defaultPrevented || e.ctrlKey || e.altKey || e.metaKey || e.target?.isContentEditable) return;
  const tag = (e.target && e.target.tagName) || '';
  if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') return;
  if (e.key === ' ' && ['BUTTON','A','SUMMARY'].includes(tag)) return;
  if (e.key === 'ArrowRight'){ e.preventDefault(); step(1); }
  else if (e.key === 'ArrowLeft'){ e.preventDefault(); step(-1); }
  else if (e.key === ' '){ e.preventDefault(); playing ? stopPlay() : startPlay(); }
  else if (e.key === 'Home'){ e.preventDefault(); stopPlay(); cursor = 0; renderStepped(); }
  else if (e.key === 'End'){ e.preventDefault(); stopPlay(); cursor = flatten(current).length; renderStepped(); }
});
by('prevBtn').onclick = () => step(-1);
by('nextBtn').onclick = () => step(1);
by('playBtn').onclick = () => playing ? stopPlay() : startPlay();
by('stepRange').oninput = (e) => { stopPlay(); cursor = Number(e.target.value); renderStepped(); };

// Init.
by('guaranteeNote').textContent = 'Guarantee under test: ' + LAB.guarantee +
  '. This deterministic SIMULATION replays queue logic from V001__queue.sql and Worker.java without a live database. The original experiment recorded its PostgreSQL step as BLOCKED.';
by('footSeed').textContent = 'seed ' + LAB.seed + ' · execution_mode=' + LAB.execution_mode;
by('mode').textContent = 'Offline · deterministic simulation · seed ' + LAB.seed;
renderAll();
