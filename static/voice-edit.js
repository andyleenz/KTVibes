// Pure helpers for the remote's tap-to-cycle duet singer color editor.
export const VOICE_CYCLE = [null, 'v1', 'v2', 'v3', 'both'];

export function cycleVoice(voice) {
  const idx = VOICE_CYCLE.indexOf(voice ?? null);
  return VOICE_CYCLE[(idx + 1) % VOICE_CYCLE.length];
}

export function swapVoices(voices) {
  const norm = voices.map(v => v ?? null);
  const hasV1 = norm.includes('v1');
  const hasV2 = norm.includes('v2');
  const hasV3 = norm.includes('v3');
  const hasBoth = norm.includes('both');
  if (hasV1 && hasV2 && !hasV3) {
    return norm.map(v => (v === 'v1' ? 'v2' : v === 'v2' ? 'v1' : v));
  }
  if (hasV1 && hasV3 && !hasV2) {
    return norm.map(v => (v === 'v1' ? 'v3' : v === 'v3' ? 'v1' : v));
  }
  if (hasV2 && hasV3 && !hasV1) {
    return norm.map(v => (v === 'v2' ? 'v3' : v === 'v3' ? 'v2' : v));
  }
  const solos = ['v1', 'v2', 'v3'].filter(t => norm.includes(t));
  if (solos.length === 1 && hasBoth) {
    const s = solos[0];
    return norm.map(v => (v === s ? 'both' : v === 'both' ? s : v));
  }
  return norm.map(v => (v === 'v1' ? 'v2' : v === 'v2' ? 'v1' : v));
}

export function togglePinkAmber(voices) {
  const norm = voices.map(v => v ?? null);
  if (norm.includes('v2')) {
    return norm.map(v => (v === 'v2' ? 'v3' : v));
  }
  if (norm.includes('v3')) {
    return norm.map(v => (v === 'v3' ? 'v2' : v));
  }
  return norm;
}
