/** GLSL for the hero's points of light (WebGL 1, no extensions). */

export const POINT_VERTEX = `
precision highp float;
attribute vec4 aSentence;
attribute vec4 aChart;
attribute vec4 aMark;
attribute vec4 aCloud;
attribute vec3 aRandom;
uniform vec2 uView;
uniform vec2 uCentre;
uniform float uScale;
uniform float uRatio;
uniform float uPoint;
uniform float uTime;
uniform float uStart;
uniform float uEnd;
uniform float uProgress;
uniform float uStartYaw;
uniform float uEndYaw;
uniform vec3 uPointer;
varying float vLight;

vec4 shape(float id) {
  if (id < 0.5) return vec4(aCloud.xyz, 0.0);
  if (id < 1.5) return aSentence;
  if (id < 2.5) return aChart;
  return aMark;
}
vec3 turn(vec3 p, float a) {
  float c = cos(a);
  float s = sin(a);
  return vec3(p.x * c + p.z * s, p.y, -p.x * s + p.z * c);
}
float easeInOut(float x) {
  x = clamp(x, 0.0, 1.0);
  return x < 0.5 ? 4.0 * x * x * x : 1.0 - pow(-2.0 * x + 2.0, 3.0) / 2.0;
}
void main() {
  vec4 from = shape(uStart);
  vec4 to = shape(uEnd);
  float m = 0.0;
  if (uStart != uEnd) {
    float lag = uEnd < 0.5
      ? aCloud.w * 0.25
      : (to.x + 1.3) / 2.6 * 0.32 + aCloud.w * 0.12;
    m = easeInOut((uProgress - lag) / 0.56);
  }
  vec3 a = turn(from.xyz, uStartYaw);
  vec3 b = turn(to.xyz, uEndYaw);
  float loose = sin(m * 3.14159265);
  vec3 p = mix(a, b, m) + loose * vec3(
    0.34 * sin(aRandom.x * 9.0 + a.y * 3.0 + uTime),
    0.30 * cos(aRandom.y * 9.0 + a.x * 3.0 + uTime),
    (aCloud.w - 0.5) * 1.1);

  float light = mix(uStart < 0.5 ? 0.1 : from.w, to.w, m)
    * (0.74 + 0.26 * sin(uTime * 3.0 + aRandom.x * 40.0));
  if (uStart < 0.5) light *= clamp(uTime / 0.7, 0.0, 1.0);
  if (uStart == uEnd && uStart > 1.5) {
    if (uStart < 2.5) {
      float sweep = (uTime - 6.3) / 2.7 * 1.25;
      light *= 0.62 + 1.1 * exp(-pow(abs((aRandom.z - sweep) * 7.0), 2.0));
    } else {
      float sweep = (uTime - 11.7) / 1.6 * 2.6 - 1.3;
      light *= 0.72 + 0.9 * exp(-pow(abs((from.x + from.y * 0.4 - sweep) * 3.0), 2.0));
    }
  }
  float depth = 2.9 / (2.9 + p.z);
  vec2 at = uCentre + p.xy * uScale * depth;
  vec2 away = at - uPointer.xy;
  float gap = max(length(away), 0.001);
  at += away / gap * 46.0 * exp(-gap * gap / 8100.0) * uPointer.z;

  bool hidden = depth < 0.2 || depth > 5.0;
  gl_Position = hidden
    ? vec4(2.0, 2.0, 0.0, 1.0)
    : vec4(at.x / uView.x * 2.0 - 1.0, 1.0 - at.y / uView.y * 2.0, 0.0, 1.0);
  gl_PointSize = (uPoint + loose * 0.5) * uRatio * pow(max(depth, 0.001), 1.4);
  vLight = clamp(light * 1.15, 0.0, 1.0);
}`;

export const DASH_VERTEX = `
precision highp float;
attribute vec3 aDash;
uniform vec2 uView;
uniform float uRatio;
uniform float uLight;
varying float vLight;
void main() {
  gl_Position = vec4(aDash.x / uView.x * 2.0 - 1.0, 1.0 - aDash.y / uView.y * 2.0, 0.0, 1.0);
  gl_PointSize = aDash.z * uRatio;
  vLight = uLight;
}`;

export const POINT_FRAGMENT = `
precision mediump float;
varying float vLight;
void main() { gl_FragColor = vec4(0.969, 0.965, 0.949, 1.0) * vLight; }`;

export const SCREEN_VERTEX = `
attribute vec2 aCorner;
varying vec2 vUv;
void main() { vUv = aCorner * 0.5 + 0.5; gl_Position = vec4(aCorner, 0.0, 1.0); }`;

/** Averages a 4 by 4 block, so no point is missed when the glow is shrunk. */
export const SHRINK_FRAGMENT = `
precision mediump float;
uniform sampler2D uImage;
uniform vec2 uTexel;
varying vec2 vUv;
void main() {
  gl_FragColor = 0.25 * (
    texture2D(uImage, vUv + uTexel * vec2(-1.0, -1.0)) +
    texture2D(uImage, vUv + uTexel * vec2(1.0, -1.0)) +
    texture2D(uImage, vUv + uTexel * vec2(-1.0, 1.0)) +
    texture2D(uImage, vUv + uTexel * vec2(1.0, 1.0)));
}`;

export const BLUR_FRAGMENT = `
precision highp float;
uniform sampler2D uImage;
uniform vec2 uStep;
uniform float uSigma;
varying vec2 vUv;
void main() {
  vec4 sum = vec4(0.0);
  float total = 0.0;
  for (int i = -12; i <= 12; i++) {
    float x = float(i);
    float w = exp(-0.5 * x * x / (uSigma * uSigma));
    sum += texture2D(uImage, vUv + uStep * x) * w;
    total += w;
  }
  gl_FragColor = sum / total;
}`;

export const COMBINE_FRAGMENT = `
precision mediump float;
uniform sampler2D uImage;
uniform sampler2D uGlow;
varying vec2 vUv;
void main() {
  gl_FragColor = min(texture2D(uImage, vUv) + 0.8 * texture2D(uGlow, vUv), 1.0);
}`;
