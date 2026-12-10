/**
 * Whether this browser can create a WebGL context. Kept out of the 3D chunk (no three.js import),
 * so the dashboard can decide before downloading it. The probe context is released at once.
 */
export function hasWebGL(): boolean {
  try {
    const canvas = document.createElement('canvas');
    const gl = canvas.getContext('webgl2') ?? canvas.getContext('webgl');
    if (gl === null) {
      return false;
    }
    gl.getExtension('WEBGL_lose_context')?.loseContext();
    return true;
  } catch {
    return false;
  }
}
