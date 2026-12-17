'use strict';

(() => {
  const LABELS = ['Play', 'Rest'];
  const MODEL = 'all-MiniLM-L6-v2';
  const DEFAULT_EXAMPLES = Object.freeze({
    Play: ['Catch the ball', "Let's run outside", 'Fetch the stick'],
    Rest: ['Take a nap', 'Go to sleep', 'Curl up in bed'],
  });
  const DEFAULT_ACTIONS = Object.freeze({ Play: 'chase', Rest: 'sleep' });
  const ACTIONS = Object.freeze({
    chase: { text: 'chase the ball', pack: 'chase ball', caption: 'chasing the ball!', aria: 'The dog is chasing a bouncing ball across the meadow' },
    sleep: { text: 'go to sleep', pack: 'sleep', caption: 'fast asleep… zzz', aria: 'The dog is curled up asleep under the night sky' },
    wag: { text: 'wag its tail', pack: 'wag tail', caption: 'wagging its tail!', aria: 'The dog is hopping and wagging its tail' },
  });
  const SCENE_STATES = ['is-idle', 'is-thinking', 'is-chase', 'is-sleep', 'is-wag'];
  const HEALTH_RETRY_MS = 4000;
  const MAX_PER_CLASS = 16;

  const $ = (id) => {
    const el = document.getElementById(id);
    if (!el) throw new Error(`Missing element #${id}`);
    return el;
  };

  const el = {
    health: $('health'),
    healthRetry: $('health-retry'),
    pack: $('pack'),
    reset: $('reset'),
    scene: $('scene'),
    caption: $('scene-caption'),
    askForm: $('ask-form'),
    phrase: $('phrase'),
    run: $('run'),
    runHint: $('run-hint'),
    result: $('result'),
    resEmpty: $('result-empty'),
    resLoading: $('result-loading'),
    resError: $('result-error'),
    resBody: $('result-body'),
    resLabel: $('res-label'),
    resAction: $('res-action'),
    resNearest: $('res-nearest'),
    resScore: $('res-score'),
    meter: { Play: $('meter-play'), Rest: $('meter-rest') },
    score: { Play: $('score-play'), Rest: $('score-rest') },
    teachText: $('teach-text'),
    teach: { Play: $('teach-play'), Rest: $('teach-rest') },
    list: { Play: $('list-play'), Rest: $('list-rest') },
    count: { Play: $('count-play'), Rest: $('count-rest') },
    addForm: { Play: $('add-play'), Rest: $('add-rest') },
    addInput: { Play: $('new-play'), Rest: $('new-rest') },
    action: { Play: $('action-play'), Rest: $('action-rest') },
    deckMsg: $('deck-msg'),
    dialog: $('pack-dialog'),
    packJson: $('pack-json'),
    packStatus: $('pack-status'),
    packCount: $('pack-count'),
    packConsent: $('pack-consent'),
    packDownload: $('pack-download'),
    packClose: $('pack-close'),
    packCancel: $('pack-cancel'),
  };

  const state = {
    examples: cloneExamples(DEFAULT_EXAMPLES),
    actions: { ...DEFAULT_ACTIONS },
    healthy: false,
    model: MODEL,
    inFlight: false,
    requestId: 0,
    lastTested: null,
    pendingPhrase: null,
    healthTimer: null,
    packText: '',
    justAdded: null,
  };

  /* ---------- helpers ---------- */

  function cloneExamples(src) {
    return { Play: [...src.Play], Rest: [...src.Rest] };
  }

  function clean(text) {
    return String(text).replace(/\s+/g, ' ').trim();
  }

  function keyOf(text) {
    return clean(text).toLocaleLowerCase();
  }

  function findLabel(text) {
    const key = keyOf(text);
    return LABELS.find((label) => state.examples[label].some((ex) => keyOf(ex) === key)) || null;
  }

  function plural(n, word) {
    return `${n} ${word}${n === 1 ? '' : 's'}`;
  }

  function quote(text) {
    return `“${text}”`;
  }

  function fmt(n) {
    return (Math.round(n * 100) / 100).toFixed(2).replace('-', '−');
  }

  function clamp01(n) {
    return Math.min(1, Math.max(0, n));
  }

  async function fetchJson(url, options, timeoutMs) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const res = await fetch(url, { ...options, signal: ctrl.signal, cache: 'no-store', credentials: 'same-origin' });
      let data = null;
      try {
        data = await res.json();
      } catch (_) {
        data = null;
      }
      if (!res.ok) {
        const detail = data && typeof data.error === 'string' ? data.error : (data && typeof data.detail === 'string' ? data.detail : '');
        throw new Error(detail ? `The model server said ${quote(detail)}` : `The model server answered with an error (${res.status}).`);
      }
      if (data === null) throw new Error('The model server sent an answer that is not JSON.');
      return data;
    } catch (err) {
      if (err && err.name === 'AbortError') throw new Error('The model took too long to answer.');
      if (err instanceof TypeError) {
        const unreachable = new Error('Cannot reach the local model server. Is it running?');
        unreachable.unreachable = true;
        throw unreachable;
      }
      throw err;
    } finally {
      clearTimeout(timer);
    }
  }

  /* ---------- scene ---------- */

  function setScene(mode, label) {
    el.scene.classList.remove(...SCENE_STATES);
    el.scene.classList.add(`is-${mode}`);
    if (mode === 'idle') {
      el.caption.textContent = 'Waiting for a phrase';
      el.scene.setAttribute('aria-label', 'A dog sitting in a sunny meadow, waiting for a phrase');
    } else if (mode === 'thinking') {
      el.caption.textContent = 'Thinking…';
      el.scene.setAttribute('aria-label', 'The dog tilts its head, thinking');
    } else {
      const action = ACTIONS[mode];
      el.caption.textContent = `${label} → ${action.caption}`;
      el.scene.setAttribute('aria-label', action.aria);
    }
    el.caption.dataset.label = label || '';
  }

  /* ---------- training deck ---------- */

  function renderGroups() {
    for (const label of LABELS) {
      const list = el.list[label];
      const items = state.examples[label].map((text) => {
        const li = document.createElement('li');
        li.className = 'chip';
        if (state.justAdded && state.justAdded.label === label && keyOf(state.justAdded.text) === keyOf(text)) {
          li.classList.add('is-new');
        }
        const span = document.createElement('span');
        span.className = 'chip-text';
        span.textContent = text;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'chip-x';
        btn.textContent = '×';
        btn.setAttribute('aria-label', `Remove ${label} example ${quote(text)}`);
        btn.addEventListener('click', () => removeExample(label, text));
        li.append(span, btn);
        return li;
      });
      if (items.length === 0) {
        const li = document.createElement('li');
        li.className = 'chip-empty';
        li.textContent = `No ${label} examples yet. Add one so the dog can learn.`;
        items.push(li);
      }
      list.replaceChildren(...items);
      el.count[label].textContent = plural(state.examples[label].length, 'example');
    }
    state.justAdded = null;
    updateRunState();
  }

  function deckMessage(text, tone) {
    el.deckMsg.textContent = text;
    el.deckMsg.dataset.tone = tone || 'info';
  }

  function addExample(label) {
    const input = el.addInput[label];
    const text = clean(input.value);
    if (!text) {
      deckMessage(`Type a ${label} example first.`, 'warn');
      input.focus();
      return;
    }
    const existing = findLabel(text);
    if (existing === label) {
      deckMessage(`${quote(text)} is already a ${label} example.`, 'warn');
      input.select();
      return;
    }
    if (existing) {
      deckMessage(`${quote(text)} is already in ${existing}. Each example can only live in one group. Remove it from ${existing} first.`, 'warn');
      input.select();
      return;
    }
    if (state.examples[label].length >= MAX_PER_CLASS) {
      deckMessage(`${label} already has ${MAX_PER_CLASS} examples, the most allowed. Remove one first.`, 'warn');
      input.select();
      return;
    }
    state.examples[label].push(text);
    state.justAdded = { label, text };
    input.value = '';
    invalidateResult();
    renderGroups();
    deckMessage(`Added ${quote(text)} to ${label}. Press Run to ask the dog again.`, 'ok');
    input.focus();
  }

  function removeExample(label, text) {
    const key = keyOf(text);
    state.examples[label] = state.examples[label].filter((ex) => keyOf(ex) !== key);
    invalidateResult();
    renderGroups();
    deckMessage(`Removed ${quote(text)} from ${label}. Press Run to ask the dog again.`, 'info');
    el.addInput[label].focus();
  }

  function teach(label) {
    const phrase = state.lastTested;
    if (!phrase) return;
    const existing = findLabel(phrase);
    if (existing === label) {
      deckMessage(`${quote(phrase)} is already a ${label} example.`, 'warn');
      return;
    }
    if (state.examples[label].length >= MAX_PER_CLASS) {
      deckMessage(`${label} already has ${MAX_PER_CLASS} examples, the most allowed. Remove one first.`, 'warn');
      return;
    }
    let verb = 'Taught';
    if (existing) {
      const key = keyOf(phrase);
      state.examples[existing] = state.examples[existing].filter((ex) => keyOf(ex) !== key);
      verb = `Moved from ${existing} and taught`;
    }
    state.examples[label].push(phrase);
    state.justAdded = { label, text: phrase };
    invalidateResult();
    renderGroups();
    el.phrase.value = phrase;
    deckMessage(`${verb} ${quote(phrase)} as ${label}. Press Run to check what the dog learned.`, 'ok');
    el.phrase.focus();
  }

  function changeAction(label) {
    const value = el.action[label].value;
    if (!Object.prototype.hasOwnProperty.call(ACTIONS, value)) return;
    state.actions[label] = value;
    invalidateResult();
    deckMessage(`When ${label} wins, the dog will now ${ACTIONS[value].text}. Press Run to see it.`, 'ok');
  }

  /* ---------- result ---------- */

  function showResultPart(part) {
    el.resEmpty.hidden = part !== 'empty';
    el.resLoading.hidden = part !== 'loading';
    el.resError.hidden = part !== 'error';
    el.resBody.hidden = part !== 'body';
    el.result.classList.remove('is-empty', 'is-loading', 'is-error', 'is-done', 'label-play', 'label-rest');
    el.result.classList.add(`is-${part === 'body' ? 'done' : part}`);
  }

  function setTeachEnabled(enabled) {
    el.teach.Play.disabled = !enabled;
    el.teach.Rest.disabled = !enabled;
  }

  function invalidateResult(message) {
    state.requestId += 1;
    state.inFlight = false;
    state.lastTested = null;
    state.pendingPhrase = null;
    showResultPart('empty');
    el.resEmpty.textContent = message || 'The deck changed, so any old answer was cleared. Press Run to ask the dog again.';
    el.teachText.textContent = 'Run a phrase first. If the dog gets it wrong, teach it here.';
    setTeachEnabled(false);
    setScene('idle');
    updateRunState();
  }

  function validatePrediction(data) {
    const bad = () => new Error('The model server sent an answer in an unexpected shape.');
    if (!data || typeof data !== 'object') throw bad();
    if (!LABELS.includes(data.label)) throw bad();
    if (typeof data.nearest !== 'string') throw bad();
    if (typeof data.score !== 'number' || !Number.isFinite(data.score)) throw bad();
    if (!data.scores || typeof data.scores !== 'object') throw bad();
    for (const label of LABELS) {
      const s = data.scores[label];
      if (typeof s !== 'number' || !Number.isFinite(s)) throw bad();
    }
    return { label: data.label, nearest: data.nearest, score: data.score, scores: { Play: data.scores.Play, Rest: data.scores.Rest } };
  }

  function showPrediction(phrase, result) {
    const action = ACTIONS[state.actions[result.label]];
    showResultPart('body');
    el.result.classList.add(`label-${result.label.toLowerCase()}`);
    el.resLabel.textContent = result.label;
    el.resAction.textContent = `→ ${action.text}`;
    el.resNearest.textContent = quote(result.nearest);
    el.resScore.textContent = fmt(result.score);
    for (const label of LABELS) {
      el.meter[label].value = clamp01(result.scores[label]);
      el.score[label].textContent = fmt(result.scores[label]);
    }
    state.lastTested = phrase;
    el.teachText.textContent = `Wrong guess? Teach ${quote(phrase)} to the right group.`;
    setTeachEnabled(true);
    setScene(state.actions[result.label], result.label);
  }

  function showError(message) {
    showResultPart('error');
    el.resError.textContent = message;
    setScene('idle');
    el.caption.textContent = 'The dog could not hear you';
  }

  /* ---------- run ---------- */

  function blockingReason() {
    if (!state.healthy) return 'Waiting for the model on this computer.';
    for (const label of LABELS) {
      if (state.examples[label].length === 0) return `Add at least one ${label} example to run.`;
    }
    return '';
  }

  function updateRunState() {
    const reason = blockingReason();
    el.run.disabled = Boolean(reason) || state.inFlight;
    el.run.textContent = state.inFlight ? 'Thinking…' : 'Run';
    el.run.setAttribute('aria-busy', state.inFlight ? 'true' : 'false');
    el.runHint.textContent = reason || 'Press Enter or Run';
    el.runHint.dataset.tone = reason ? 'warn' : 'info';
  }

  async function run() {
    if (state.inFlight) return;
    const reason = blockingReason();
    if (reason) {
      updateRunState();
      return;
    }
    const phrase = clean(el.phrase.value);
    if (!phrase) {
      el.runHint.textContent = 'Type a phrase for the dog first.';
      el.runHint.dataset.tone = 'warn';
      el.phrase.focus();
      return;
    }

    const id = ++state.requestId;
    const payload = { examples: cloneExamples(state.examples), phrase };
    state.inFlight = true;
    state.pendingPhrase = phrase;
    state.lastTested = null;
    setTeachEnabled(false);
    updateRunState();
    showResultPart('loading');
    const total = payload.examples.Play.length + payload.examples.Rest.length;
    el.resLoading.textContent = `Comparing ${quote(phrase)} with ${plural(total, 'example')}…`;
    setScene('thinking');

    try {
      const data = await fetchJson('/api/predict', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify(payload),
      }, 30000);
      if (id !== state.requestId) return;
      showPrediction(phrase, validatePrediction(data));
    } catch (err) {
      if (id !== state.requestId) return;
      if (err && err.unreachable) {
        clearTimeout(state.healthTimer);
        state.healthy = false;
        setHealth('error', `Model unavailable. ${err.message}`);
        el.healthRetry.hidden = false;
      }
      showError(err && err.message ? err.message : 'Something went wrong while asking the dog.');
    } finally {
      if (id === state.requestId) {
        state.inFlight = false;
        state.pendingPhrase = null;
        updateRunState();
      }
    }
  }

  /* ---------- health ---------- */

  function setHealth(tone, text) {
    el.health.className = `health is-${tone}`;
    el.health.textContent = text;
  }

  async function checkHealth() {
    clearTimeout(state.healthTimer);
    el.healthRetry.hidden = true;
    setHealth('checking', 'Starting MiniLM on this computer…');
    try {
      const data = await fetchJson('/api/health', { method: 'GET', headers: { Accept: 'application/json' } }, 8000);
      if (!data || data.ready !== true) {
        state.healthy = false;
        setHealth('checking', 'MiniLM is still loading on this computer…');
        state.healthTimer = setTimeout(checkHealth, HEALTH_RETRY_MS);
      } else {
        state.healthy = true;
        state.model = typeof data.model === 'string' && data.model ? data.model : MODEL;
        setHealth('ready', `${state.model} running on this computer · no account`);
      }
    } catch (err) {
      state.healthy = false;
      setHealth('error', `Model unavailable. ${err && err.message ? err.message : ''}`.trim());
      el.healthRetry.hidden = false;
    }
    updateRunState();
  }

  /* ---------- community pack ---------- */

  function packAction(label) {
    const key = state.actions[label];
    const safe = Object.prototype.hasOwnProperty.call(ACTIONS, key) ? key : DEFAULT_ACTIONS[label];
    return ACTIONS[safe].pack;
  }

  function buildPack(approved) {
    const pack = {
      format: 'cognimates-offline-community-pack',
      version: 1,
      activity: 'Good Boy text classification',
      model: state.model,
      classifier: 'nearest example by cosine similarity over normalized MiniLM sentence embeddings',
      labels: [...LABELS],
      examples: cloneExamples(DEFAULT_EXAMPLES),
      actions: { Play: packAction('Play'), Rest: packAction('Rest') },
      consent: {
        sharing: approved ? 'approved' : 'private',
        reviewed_exact_preview: approved,
        terms: [
          'Share the activity, keep your words here.',
          'Only starter examples and actions. Your own examples stay here.',
          'This pack holds only the fixed starter examples, the chosen actions, the labels and the model name.',
          'It never holds examples you added or taught, edits, how many you added, phrases asked to the dog, history or embeddings.',
          approved
            ? 'The maker reviewed this exact file and approves sharing it with others for learning and play.'
            : 'Private. The maker has not approved sharing. Keep this pack for personal use.',
          'A downloaded copy cannot be recalled. Deleting it here will not remove other copies.',
          'These are plain-language terms. This file and this app do not enforce them.',
        ],
      },
      prototype: {
        signed: false,
        note: 'Unsigned prototype. Cognimates Offline has no online sharing and nothing was uploaded.',
      },
    };
    return `${JSON.stringify(pack, null, 2)}\n`;
  }

  function updatePack() {
    const approved = el.packConsent.checked;
    state.packText = buildPack(approved);
    el.packJson.textContent = state.packText;
    el.packStatus.textContent = approved ? 'Approved for sharing' : 'Private';
    el.packStatus.className = `pill ${approved ? 'pill-shared' : 'pill-private'}`;
    el.packDownload.textContent = approved ? 'Download shareable pack' : 'Download private pack';
    const p = DEFAULT_EXAMPLES.Play.length;
    const r = DEFAULT_EXAMPLES.Rest.length;
    el.packCount.textContent = `${plural(p + r, 'starter example')} (${p} Play, ${r} Rest)`;
  }

  function openPack() {
    el.packConsent.checked = false;
    updatePack();
    if (typeof el.dialog.showModal !== 'function') {
      deckMessage('This browser cannot open the Community Pack card.', 'warn');
      return;
    }
    el.dialog.showModal();
    el.packJson.scrollTop = 0;
    el.packClose.focus();
  }

  function closePack() {
    if (el.dialog.open) el.dialog.close();
  }

  function downloadPack() {
    const approved = el.packConsent.checked;
    const text = state.packText;
    const blob = new Blob([text], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = approved ? 'good-boy-pack-shareable.json' : 'good-boy-pack-private.json';
    a.rel = 'noopener';
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    deckMessage(approved
      ? 'Saved a shareable pack with only starter examples and actions. Your own examples stay here. Nothing was uploaded.'
      : 'Saved a private pack with only starter examples and actions. Your own examples stay here. Nothing was uploaded.', 'ok');
  }

  /* ---------- reset ---------- */

  function resetAll() {
    state.examples = cloneExamples(DEFAULT_EXAMPLES);
    state.actions = { ...DEFAULT_ACTIONS };
    for (const label of LABELS) {
      el.action[label].value = state.actions[label];
      el.addInput[label].value = '';
    }
    el.phrase.value = '';
    invalidateResult();
    el.resEmpty.textContent = 'Type a phrase and press Run. The dog compares it with every example and follows the closest one.';
    renderGroups();
    deckMessage('Starter examples and actions restored. Your local changes were cleared.', 'info');
  }

  /* ---------- wiring ---------- */

  el.askForm.addEventListener('submit', (e) => {
    e.preventDefault();
    run();
  });

  for (const label of LABELS) {
    el.addForm[label].addEventListener('submit', (e) => {
      e.preventDefault();
      addExample(label);
    });
    el.action[label].addEventListener('change', () => changeAction(label));
    el.teach[label].addEventListener('click', () => teach(label));
    el.action[label].value = state.actions[label];
  }

  el.phrase.addEventListener('input', () => {
    const now = clean(el.phrase.value);
    const stale = (state.inFlight && state.pendingPhrase !== null && now !== state.pendingPhrase)
      || (state.lastTested !== null && now !== state.lastTested);
    if (stale) {
      invalidateResult('The phrase changed, so the old answer was cleared. Press Run to ask the dog.');
    } else if (!state.inFlight) {
      updateRunState();
    }
  });

  el.reset.addEventListener('click', resetAll);
  el.healthRetry.addEventListener('click', checkHealth);
  el.pack.addEventListener('click', openPack);
  el.packClose.addEventListener('click', closePack);
  el.packCancel.addEventListener('click', closePack);
  el.packConsent.addEventListener('change', updatePack);
  el.packDownload.addEventListener('click', downloadPack);
  el.dialog.addEventListener('click', (e) => {
    if (e.target === el.dialog) closePack();
  });
  el.dialog.addEventListener('close', () => {
    el.packConsent.checked = false;
    el.pack.focus();
  });

  renderGroups();
  showResultPart('empty');
  setScene('idle');
  checkHealth();
})();
