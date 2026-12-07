// Normalized cross-correlation, using one cached FFT per recorder file.
function fft(real, imag, inverse = false) {
  const n = real.length;
  for (let i = 1, j = 0; i < n; i++) {
    let bit = n >> 1;
    while (j & bit) { j ^= bit; bit >>= 1; }
    j ^= bit;
    if (i < j) {
      const r = real[i], q = imag[i];
      real[i] = real[j]; imag[i] = imag[j]; real[j] = r; imag[j] = q;
    }
  }
  for (let width = 2; width <= n; width *= 2) {
    const half = width / 2;
    const angle = (inverse ? 2 : -2) * Math.PI / width;
    const dr = Math.cos(angle), di = Math.sin(angle);
    for (let start = 0; start < n; start += width) {
      let wr = 1, wi = 0;
      for (let i = start; i < start + half; i++) {
        const j = i + half;
        const r = real[j] * wr - imag[j] * wi;
        const q = real[j] * wi + imag[j] * wr;
        real[j] = real[i] - r; imag[j] = imag[i] - q;
        real[i] += r; imag[i] += q;
        const next = wr * dr - wi * di;
        wi = wr * di + wi * dr;
        wr = next;
      }
    }
  }
}

function floats(input) {
  const data = input.toJs ? input.toJs() : input;
  return new Float32Array(data.slice().buffer);
}

export function prepareRecording(bytes, longest) {
  const samples = floats(bytes);
  let n = 2;
  while (n < samples.length + longest - 1) n *= 2;
  if (n > 2 ** 23) throw new Error("This recorder file is too long for browser waveform matching.");
  const real = new Float64Array(n), imag = new Float64Array(n);
  real.set(samples);
  fft(real, imag);
  return { samples, real, imag };
}

export function matchRecording({ samples, real, imag }, bytes) {
  const probe = floats(bytes);
  const n = real.length, k = probe.length;
  if (!k || k > samples.length) return [0, 0];
  let energy = 0, window = 0;
  for (let i = 0; i < k; i++) {
    energy += probe[i] ** 2;
    window += samples[i] ** 2;
  }
  if (energy <= 1e-5) return [0, 0];
  const re = new Float64Array(n), im = new Float64Array(n);
  for (let i = 0; i < k; i++) re[k - i - 1] = probe[i];
  fft(re, im);
  for (let i = 0; i < n; i++) {
    const r = re[i] * real[i] - im[i] * imag[i];
    im[i] = re[i] * imag[i] + im[i] * real[i];
    re[i] = r;
  }
  fft(re, im, true);
  let best = 0, offset = 0;
  for (let i = 0; i <= samples.length - k; i++) {
    if (window > 1e-5) {
      const score = Math.abs(re[i + k - 1]) / (n * Math.sqrt(energy * window));
      if (score > best) { best = score; offset = i; }
    }
    if (i + k < samples.length) window += samples[i + k] ** 2 - samples[i] ** 2;
  }
  return [Math.min(best, 1), offset];
}
