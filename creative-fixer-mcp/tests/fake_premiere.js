// A small fake of Premiere's scripting APIs, for tests (run by tests/test_effects.py with Node).
// It models what our scripts rely on:
//   * the official DOM  (app.project.activeSequence ... clips, components, properties)
//   * the QE DOM        (app.enableQE(); qe.project ...), whose track items INCLUDE gaps
// Both views share the same clip objects, so an effect added through QE is visible in the DOM.
//
// Input (stdin, JSON): {"code": "<wrapped script>", "state": {...}}
// Output (stdout, JSON): {"result": <what the script returned>, "state": <state after it ran>,
//                         "pwned": <true if injected code ran>}
const vm = require('vm');

const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const state = input.state;  // {sequence, effects:{video:[], audio:[]}, params:{}, tracks:{video:[[]], audio:[[]]}}

function coll(items, countName) {  // Premiere collections: obj[i] plus a count property
  const c = {}; items.forEach((x, i) => { c[i] = x; }); c[countName] = items.length; return c;
}
function prop(p) {
  return { displayName: p.displayName, getValue: () => p.value, isTimeVarying: () => !!p.keyframed,
           setValue: (v) => { p.value = v; } };
}
function domClip(clip) {
  return {
    name: clip.name, start: { seconds: clip.start }, end: { seconds: clip.end },
    components: coll(clip.components.map(c => ({
      displayName: c.displayName, properties: coll(c.properties.map(prop), 'numItems') })), 'numItems'),
  };
}
function domTracks(tracks) {
  return coll(tracks.map(items => ({ clips: coll(items.filter(x => !x.gap).map(domClip), 'numItems') })),
              'numTracks');
}
function addEffect(clip, fx) {
  const params = (state.params[fx.name] || []).map(p => ({ ...p }));
  clip.components.push({ displayName: fx.name, properties: params });
}
function qeTrack(items, kind) {
  return {
    numItems: items.length,
    getItemAt: (i) => {
      const x = items[i];
      if (x.gap) return { type: 'Empty' };
      const item = { type: 'Clip', name: x.name };
      if (kind === 'video') item.addVideoEffect = (fx) => addEffect(x, fx);
      else item.addAudioEffect = (fx) => addEffect(x, fx);
      return item;
    },
  };
}
const byName = (kind) => (n) => (state.effects[kind].includes(n) ? { name: n } : null);

const sandbox = { pwned: false };
sandbox.app = {
  project: {
    activeSequence: state.sequence === null ? null : {
      name: state.sequence, videoTracks: domTracks(state.tracks.video),
      audioTracks: domTracks(state.tracks.audio) },
  },
  enableQE: () => {
    sandbox.qe = { project: {
      getVideoEffectList: () => state.effects.video.slice(),
      getAudioEffectList: () => state.effects.audio.slice(),
      getVideoEffectByName: byName('video'),
      getAudioEffectByName: byName('audio'),
      getActiveSequence: () => ({
        numVideoTracks: state.tracks.video.length, numAudioTracks: state.tracks.audio.length,
        getVideoTrackAt: (i) => qeTrack(state.tracks.video[i], 'video'),
        getAudioTrackAt: (i) => qeTrack(state.tracks.audio[i], 'audio'),
      }),
    } };
  },
};

const result = vm.runInNewContext(input.code, sandbox, { timeout: 5000 });
process.stdout.write(JSON.stringify({ result: String(result), state, pwned: sandbox.pwned }));
