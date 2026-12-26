// Pure helpers for the remote's tap-to-cycle duet singer color editor.
export const VOICE_CYCLE = [null, 'v1', 'v2', 'both'];

export function cycleVoice(voice) {
  const idx = VOICE_CYCLE.indexOf(voice ?? null);
  return VOICE_CYCLE[(idx + 1) % VOICE_CYCLE.length];
}

export function swapVoices(voices) {
  const norm = voices.map(v => v ?? null);
  const hasV1 = norm.includes('v1');
  const hasV2 = norm.includes('v2');
  const hasBoth = norm.includes('both');
  if (!hasV2 && hasV1 && hasBoth) {
    return norm.map(v => (v === 'v1' ? 'both' : v === 'both' ? 'v1' : v));
  }
  if (!hasV1 && hasV2 && hasBoth) {
    return norm.map(v => (v === 'v2' ? 'both' : v === 'both' ? 'v2' : v));
  }
  return norm.map(v => (v === 'v1' ? 'v2' : v === 'v2' ? 'v1' : v));
}

export function togglePinkGreen(voices) {
  const norm = voices.map(v => v ?? null);
  if (norm.includes('v2')) {
    return norm.map(v => (v === 'v2' ? 'both' : v));
  }
  if (norm.includes('both')) {
    return norm.map(v => (v === 'both' ? 'v2' : v));
  }
  return norm;
}
