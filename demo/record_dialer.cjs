// Records one full local run of the outbound dialer on screen, with a list of marks (when, what is on screen, one sentence) and the call audio.
//
//   node demo/record_dialer.cjs
//
// It starts n8n and the dialer itself and stops both at the end. Environment: PYTHON (a Python with requirements-voice.txt installed),
// PLAYWRIGHT_PATH (when playwright is not resolvable from here), N8N_BIN (an installed n8n, otherwise npx), GROQ_API_KEY (optional),
// OUT (default scratch/recording). ffmpeg must be on the PATH. Nothing leaves this machine.
const { spawn, execFileSync } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

const ROOT = path.resolve(__dirname, '..');
const OUT = path.resolve(ROOT, process.env.OUT || 'scratch/recording');
const PYTHON = process.env.PYTHON || 'python';
const DASH = 'http://127.0.0.1:8800';
const N8N = 'http://127.0.0.1:5678';
const WORKFLOW = `${N8N}/workflow/sipclerkOutcomes`;
const SIZE = { width: 1600, height: 900 };
const RUN_LIMIT_MS = 15 * 60 * 1000;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const dwell = (seconds) => sleep(seconds * 1000); // fixed-wait-ok: time for a viewer to read the screen

async function waitFor(what, probe, seconds) {
  const end = Date.now() + seconds * 1000;
  while (Date.now() < end) {
    try { if (await probe()) return; } catch (e) { /* not up yet */ }
    await sleep(300);
  }
  throw new Error(`${what} did not happen within ${seconds} s`);
}

const state = async () => (await fetch(`${DASH}/api/state`)).json();

// wait in short polls for a text to be on screen, and say what is there instead when it does not come
async function onScreen(page, text) {
  try {
    await waitFor(`"${text}" on screen`, () => page.getByText(text).first().isVisible(), 10);
  } catch (e) {
    await page.screenshot({ path: path.join(OUT, 'shots', 'missing.png') });
    throw new Error(`${e.message}; the page is ${page.url()} and shows: ${(await page.innerText('body')).slice(0, 300)}`);
  }
}

// a dot where the pointer is, and on n8n's own pages a label saying what in this run is simulated
function overlay() {
  addEventListener('DOMContentLoaded', () => {
    const dot = document.createElement('div');
    dot.style.cssText = 'position:fixed;z-index:2147483647;width:18px;height:18px;margin:-9px 0 0 -9px;border-radius:50%;background:rgba(255,200,40,.75);border:2px solid #222;pointer-events:none;left:-50px;top:-50px';
    document.body.appendChild(dot);
    addEventListener('mousemove', (e) => { dot.style.left = `${e.clientX}px`; dot.style.top = `${e.clientY}px`; }, true);
    if (location.port === '5678') {
      const tag = document.createElement('div');
      tag.textContent = 'Local n8n. SIMULATED in this run: the phone carrier and the people called.';
      tag.style.cssText = 'position:fixed;z-index:2147483646;right:16px;bottom:48px;background:#2b2410;color:#f2dc9b;border:1px solid #5c4a14;border-radius:6px;padding:6px 12px;font:13px "Segoe UI",sans-serif;pointer-events:none';
      document.body.appendChild(tag);
    }
  });
}

(async () => {
  fs.rmSync(OUT, { recursive: true, force: true });
  fs.rmSync(path.join(ROOT, 'scratch', 'n8n'), { recursive: true, force: true }); // a fresh n8n, so no old executions show
  fs.mkdirSync(path.join(OUT, 'shots'), { recursive: true });
  const env = { ...process.env, PYTHONUTF8: '1', CUDA_VISIBLE_DEVICES: '-1' };
  const logFile = (name) => fs.openSync(path.join(OUT, name), 'w');
  const n8nLog = logFile('n8n.log');
  const dialerLog = logFile('dialer.log');
  const n8n = spawn(PYTHON, ['scripts/n8n_local.py'], { cwd: ROOT, env, stdio: ['ignore', n8nLog, n8nLog] });
  let dialer = null;
  let browser = null;
  const stopFile = path.join(OUT, 'stop');
  const raw = path.join(OUT, 'raw.webm');
  const marks = [];
  let flashWall = 0;

  try {
    await waitFor('n8n', async () => (await fetch(`${N8N}/healthz`)).ok, 600);
    dialer = spawn(PYTHON, ['-m', 'sipclerk', 'dialer', '--demo', '--clock', '2026-12-29T10:00', '--data-dir', path.join(OUT, 'data'),
      '--audio-out', path.join(OUT, 'calls.wav'), '--stop-file', stopFile], { cwd: ROOT, env, stdio: ['ignore', dialerLog, dialerLog] });
    await waitFor('the dashboard', async () => (await fetch(`${DASH}/api/state`)).ok, 300);
    browser = await chromium.launch({ headless: true, args: ['--mute-audio'] });

    // the local n8n's first owner account and its first-visit panel, outside the recording. The password lives only in this process.
    const setup = await browser.newContext({ viewport: SIZE });
    const owner = { email: 'owner@example.com', firstName: 'Local', lastName: 'Owner', password: `Aa1${crypto.randomBytes(12).toString('hex')}` };
    await waitFor('the n8n owner account', async () => (await setup.request.post(`${N8N}/rest/owner/setup`, { data: owner })).ok(), 120);
    const first = await setup.newPage();
    await first.goto(WORKFLOW);
    await onScreen(first, 'By outcome');
    const ignore = first.getByText('Ignore for all workflows');
    if (await ignore.waitFor({ timeout: 4000 }).then(() => true, () => false)) {
      await ignore.click();
      // it asks once more in a dialog with a button of the same words
      await onScreen(first, 'Ignore suggested actions globally');
      await first.getByRole('button', { name: 'Ignore for all workflows' }).last().click();
    }
    await dwell(2);
    await first.reload();
    await onScreen(first, 'By outcome');
    await dwell(2);
    await first.screenshot({ path: path.join(OUT, 'shots', 'setup_editor.png') });
    if (await first.getByText('Production Checklist').isVisible()) throw new Error('the first-visit checklist is still over the editor');
    // n8n keeps the dismissal in IndexedDB, which the saved state leaves out unless it is asked for
    const storage = await setup.storageState({ indexedDB: true });
    await setup.close();

    const ctx = await browser.newContext({ viewport: SIZE, storageState: storage, recordVideo: { dir: OUT, size: SIZE } });
    await ctx.addInitScript(overlay);
    const page = await ctx.newPage();

    // a mark is timed by its screenshot: the moment the described screen was on show
    const mark = async (screen, sentence) => {
      const n = String(marks.length + 1).padStart(2, '0');
      marks.push({ wall: Date.now(), screen, sentence });
      await page.screenshot({ path: path.join(OUT, 'shots', `${n}.png`) });
      console.log(`mark ${n}: ${sentence}`);
    };
    const click = async (locator) => {
      const box = await locator.boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 12 });
      await sleep(350);
      await locator.click();
    };
    const tab = async (name) => click(page.locator('nav button', { hasText: name }));
    const openDashboard = async () => {
      await page.goto(DASH);
      await onScreen(page, 'SIMULATED');
    };
    const dashboard = async (name = 'Live calls') => {
      if (!page.url().startsWith(DASH)) await openDashboard();
      await tab(name);
    };
    const toN8n = async (url, ready) => {
      await page.goto(url);
      await onScreen(page, ready);
      await dwell(2);
      if (await page.getByText('Ignore for all workflows').first().isVisible()) throw new Error('the first-visit checklist is over the editor');
    };

    await openDashboard();
    await dwell(2);
    await mark('Dashboard before any upload, with the banner naming the simulated parts', 'The dashboard opens empty, and the banner says that the phone carrier and the people called are simulated.');
    await dwell(5);

    await toN8n(WORKFLOW, 'By outcome');
    await mark('n8n editor: the workflow that receives call outcomes', 'The n8n workflow receives each call outcome on a webhook, sorts it by result and creates the follow-up task and the sheet row.');
    await dwell(8);

    await openDashboard();
    await dwell(1.5);
    const chooser = page.waitForEvent('filechooser');
    await click(page.locator('label[for=file]'));
    await (await chooser).setFiles(path.join(ROOT, 'campaigns', 'sample_leads.csv'));
    await waitFor('the upload', async () => (await state()).upload, 10);
    await dwell(1.5);
    const up = (await state()).upload;
    await mark('Dashboard after the upload: the lead list and the refused rows', `The sample list is uploaded: ${up.added} leads are taken in, ${up.suppressed} of them is already on the do-not-call list, and ${up.rejected.length} rows are refused with a reason.`);
    await dwell(6);
    await tab('Leads and follow-ups');
    await dwell(1);
    await mark('CRM table and do-not-call list before the first call', 'The CRM table shows every lead as new, apart from the one number that was already suppressed.');
    await dwell(5);
    await tab('Live calls');
    await dwell(1);
    await click(page.locator('#start'));
    await dwell(0.5);
    await mark('Start campaign has been pressed', 'The campaign is started and the dialer places the calls one after another without further input.');

    let seen = 0;
    let currentKey = '';
    let lines = 0;
    const tried = new Map(); // how many times each call line has been seen for a name
    const shown = new Set();
    const once = (key) => (shown.has(key) ? false : shown.add(key));
    const pending = []; // screens to visit once the current moment has been shown
    const end = Date.now() + RUN_LIMIT_MS;
    let s = await state();
    while (Date.now() < end && s.status.state !== 'finished') {
      await sleep(400);
      s = await state();
      const cur = s.current;
      if (cur && cur.call_id !== currentKey) { currentKey = cur.call_id; lines = 0; }
      if (cur) {
        for (const line of cur.transcript.slice(lines)) {
          const who = cur.name;
          const t = line.text.toLowerCase();
          if (line.speaker === 'AGENT' && t.includes('automated assistant calling') && once('intro')) await mark('Live call: the voice agent introduces the business', `The voice agent tells ${who} that it is an automated assistant, names the business and asks for a minute.`);
          else if (line.speaker === 'PROSPECT' && t.includes('call me back') && once('callback')) await mark('Live call: a callback is requested', `${who} asks to be called back in a few minutes.`);
          else if (line.speaker === 'PROSPECT' && t.includes('do not call') && once('dnc')) await mark('Live call: a request not to be called again', `${who} asks to be taken off the list.`);
          else if (line.speaker === 'PROSPECT' && t.includes('how much') && once('price')) await mark('Live call: a question about price', `${who} asks about the price, and the voice agent answers and returns to its question.`);
          else if (line.speaker === 'PROSPECT' && t.includes('leave a message') && once('vm')) await mark('Live call: voicemail answers', `Voicemail answers for ${who}, and the voice agent waits for the greeting to end before leaving one message.`);
          else if (line.speaker === 'PROSPECT' && /people|of us/.test(t) && once('size')) await mark('Live call: qualifying questions', `The voice agent has asked who decides, whether there is a cleaner today and how many people work there, and ${who} answers.`);
        }
        lines = cur.transcript.length;
      }
      for (const e of s.events.filter((x) => x.at > seen)) {
        seen = e.at;
        if (e.kind === 'call') {
          const [, who, attempt] = e.text.match(/^calling (.+?) at .+, attempt (\d+)$/) || [null, e.text, '1'];
          tried.set(who, (tried.get(who) || 0) + 1);
          // a callback resets the attempts, so the second call to a name can read "attempt 1" again
          if (attempt === '1' && tried.get(who) > 1) await mark('Live call: the dialer calls back at the asked time', `At the time ${who} asked for, the dialer places the call again, ahead of the rest of the list.`);
          else if (attempt !== '1') await mark('Live call: a retry', `The retry delay has passed and the dialer calls ${who} again.`);
          else await mark('Live call: the next number is dialled', `The dialer starts a call to ${who}.`);
        } else if (e.kind === 'outcome') {
          const [who, rest] = e.text.split(': ');
          const result = rest.split(' (')[0];
          await mark('Live call ended: the outcome is written to the history and the lead list', `The call with ${who} is recorded as ${result}.`);
          if (result === 'interested' && once('n8n-run')) pending.push('execution');
          else if (result === 'interested') pending.push('sheet');
          if (result === 'do not call') pending.push('dnc');
          if (result === 'busy' || result === 'voicemail' || result === 'no answer') pending.push('integrations');
        } else if (e.kind === 'followup' && once('followup')) {
          await mark('Totals and history, after n8n has filed the first task', 'n8n answers the webhook and files a follow-up task for the interested lead.');
        }
      }
      // visit another screen only between calls or while the next one is still ringing, so no conversation happens off screen
      const quiet = !s.current || s.current.transcript.length === 0;
      if (pending.length && quiet) {
        const what = pending.shift();
        if (what === 'execution') {
          await toN8n(`${WORKFLOW}/executions`, 'Succeeded in');
          await mark('n8n executions: the run for the interested lead', 'The execution in n8n shows the outcome passing through the interested branch to the task and the sheet.');
          await dwell(3);
        } else if (what === 'dnc' && once('dnc-screen')) {
          await dashboard('Leads and follow-ups');
          await mark('CRM table, follow-ups and do-not-call list', 'The number is now on the do-not-call list, the CRM row reads do not call, and the follow-ups from earlier calls are listed.');
          await dwell(4);
        } else if (what === 'sheet' && once('sheet-shown')) {
          await dashboard('Google Sheet');
          await mark('Sheet tabs: leads, follow-ups and do-not-call', 'The sheet view shows lead statuses, follow-up rows and the do-not-call tab as they are written.');
          await dwell(4);
        } else if (what === 'integrations' && once('integrations-mid')) {
          await dashboard('Integrations');
          await mark('Integrations: carrier requests, SIP messages, webhook deliveries, sheet and model requests', 'The integrations view lists the carrier requests, the SIP messages, each outcome sent to n8n, the sheet writes and the language model requests.');
          await dwell(6);
        }
        await dashboard();
      }
    }
    if (s.status.state !== 'finished') throw new Error(`the campaign did not finish: ${s.status.state} ${s.status.wake}`);

    await dashboard();
    await dwell(1.5);
    const t = (await state()).totals;
    await mark('Live tab with the final totals', `The campaign is finished: ${t.calls} calls to ${t.leads} leads, ${t.interested || 0} interested, ${t.not_interested || 0} not interested, ${t.do_not_call || 0} do not call, ${t.exhausted || 0} closed after the last attempt.`);
    await dwell(8);
    await tab('Leads and follow-ups');
    await dwell(1);
    const done = await state();
    await mark('Final CRM statuses and the follow-ups n8n filed', `Every lead has a final status, ${done.followups.length} follow-up tasks are listed, and the ones for interested leads carry a drafted message that has not been sent.`);
    await dwell(10);
    await tab('Google Sheet');
    await dwell(1);
    await mark('Final sheet tabs', 'The sheet holds one row per lead with its latest status, plus the follow-up and do-not-call rows.');
    await dwell(8);
    await tab('Integrations');
    await dwell(1);
    await mark('Integrations view at the end of the run', 'Each outcome shows as delivered to n8n on the integrations view.');
    await dwell(7);
    await toN8n(`${WORKFLOW}/executions`, 'Succeeded in');
    await mark('n8n executions list at the end of the run', 'n8n lists a successful execution for each call outcome it received.');
    await dwell(7);
    await openDashboard();
    await dwell(3);
    await mark('Dashboard at the end', 'The run ends on the dashboard with its totals and call history.');
    await dwell(3);
    fs.writeFileSync(path.join(OUT, 'final_state.json'), JSON.stringify(await state(), null, 1));

    // a magenta cover at a known time ties the video's clock to this machine's clock; the finished file is cut before it.
    // It goes at the end: a flash before the first real page does not always reach the recording.
    flashWall = await page.evaluate(() => new Promise((done) => {
      const cover = document.createElement('div');
      cover.style.cssText = 'position:fixed;inset:0;z-index:2147483647;background:#ff00ff';
      document.body.appendChild(cover);
      requestAnimationFrame(() => requestAnimationFrame(() => done(Date.now())));
    }));
    await dwell(1.5);

    const video = page.video();
    await ctx.close();
    fs.renameSync(await video.path(), raw);
    fs.writeFileSync(path.join(OUT, 'marks_wall.json'), JSON.stringify({ flashWall, marks }, null, 1)); // kept in case the cut below fails
  } finally {
    if (browser) await browser.close().catch(() => {});
    if (dialer && dialer.exitCode === null) {
      fs.writeFileSync(stopFile, 'stop');
      await waitFor('the dialer to stop', async () => dialer.exitCode !== null, 40).catch(() => dialer.kill());
    }
    try {
      if (process.platform === 'win32') execFileSync('taskkill', ['/PID', String(n8n.pid), '/T', '/F'], { stdio: 'ignore', timeout: 30000 });
      else n8n.kill('SIGINT');
    } catch (e) { /* already gone */ }
  }
  finish(raw, flashWall, marks);
})().catch((e) => { console.error(e); process.exit(1); });

// Cuts the clock cover off, turns the marks into seconds of the finished video and places the call audio on the same clock.
function finish(raw, flashWall, marks) {
  const fps = 25;
  const pixels = execFileSync('ffmpeg', ['-v', 'error', '-i', raw, '-vf', `fps=${fps},scale=1:1`, '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
    { maxBuffer: 1 << 26, timeout: 600000 });
  let first = -1;
  for (let i = 0; i * 3 + 2 < pixels.length && first < 0; i++) {
    if (pixels[i * 3] > 200 && pixels[i * 3 + 1] < 70 && pixels[i * 3 + 2] > 200) first = i;
  }
  if (first < 0) throw new Error('the clock frame is not in the video');
  const videoZero = flashWall - (first / fps) * 1000; // wall time of the video's first frame
  const video = path.join(OUT, 'dialer_run.mp4');
  execFileSync('ffmpeg', ['-v', 'error', '-y', '-i', raw, '-t', (first / fps - 0.2).toFixed(2), '-c:v', 'libx264', '-preset', 'medium', '-crf', '20', '-pix_fmt', 'yuv420p', '-r', String(fps), video],
    { timeout: 900000 });
  const at = (wall) => Math.round(((wall - videoZero) / 1000) * 10) / 10;
  const audioStart = Number(fs.readFileSync(path.join(OUT, 'calls.start'), 'utf8')) * 1000;
  const length = Number(execFileSync('ffprobe', ['-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', video], { timeout: 60000 }).toString());
  const report = {
    video: 'dialer_run.mp4',
    video_seconds: Math.round(length * 10) / 10,
    audio: { file: 'calls.wav', starts_at_video_second: at(audioStart), what: 'both sides of every call as heard on the voice agent\'s line; the video has no sound' },
    simulated: ['the phone carrier (a local stand-in for RingCentral RingOut)', 'the people called (scripted replies, synthetic voices, invented names and 555-01xx numbers)', 'the Google Sheet (a local stand-in)'],
    marks: marks.map((m) => ({ t: Math.max(0, at(m.wall)), screen: m.screen, sentence: m.sentence })).sort((a, b) => a.t - b.t),
  };
  fs.writeFileSync(path.join(OUT, 'marks.json'), JSON.stringify(report, null, 2));
  console.log(`video ${video} (${report.video_seconds} s), audio starts at ${report.audio.starts_at_video_second} s, ${report.marks.length} marks`);
}
