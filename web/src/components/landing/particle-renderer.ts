import type { ParticleData } from "./particle-shapes";
import { levelLines, momentAt, type Layout, type LevelLine } from "./particle-timeline";
import {
  BLUR_FRAGMENT, COMBINE_FRAGMENT, DASH_VERTEX, POINT_FRAGMENT, POINT_VERTEX,
  SCREEN_VERTEX, SHRINK_FRAGMENT,
} from "./particle-shaders";

/** The glow is worked out on a quarter-size copy. */
const GLOW_SHRINK = 4;
const GLOW_CSS_PX = 9;
const MAX_DASHES = 256;

export interface Pointer { readonly x: number; readonly y: number; readonly strength: number }

export interface ParticleRenderer {
  resize(width: number, height: number, ratio: number, layout: Layout): void;
  /** Draws one frame and returns the stop and target lines for their labels. */
  draw(seconds: number, pointer: Pointer): LevelLine[];
  dispose(): void;
}

interface Program {
  readonly id: WebGLProgram;
  readonly uniform: (name: string) => WebGLUniformLocation | null;
  readonly attribute: (name: string) => number;
}

interface Target { readonly texture: WebGLTexture; readonly frame: WebGLFramebuffer }

function compile(gl: WebGLRenderingContext, vertex: string, fragment: string): Program {
  const id = gl.createProgram();
  for (const [type, source] of [
    [gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment],
  ] as const) {
    const shader = gl.createShader(type);
    if (!shader) throw new Error("WebGL shader unavailable");
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(id, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(id);
  if (!gl.getProgramParameter(id, gl.LINK_STATUS)) {
    throw new Error(gl.getProgramInfoLog(id) ?? "WebGL program did not link");
  }
  const uniforms = new Map<string, WebGLUniformLocation | null>();
  return {
    id,
    uniform: (name) => {
      if (!uniforms.has(name)) uniforms.set(name, gl.getUniformLocation(id, name));
      return uniforms.get(name) ?? null;
    },
    attribute: (name) => gl.getAttribLocation(id, name),
  };
}

function makeTarget(gl: WebGLRenderingContext, width: number, height: number): Target {
  const texture = gl.createTexture();
  const frame = gl.createFramebuffer();
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
  for (const [key, value] of [
    [gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR],
    [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE],
  ] as const) gl.texParameteri(gl.TEXTURE_2D, key, value);
  gl.bindFramebuffer(gl.FRAMEBUFFER, frame);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
  return { texture, frame };
}

/** Returns null when the browser has no WebGL: the caller shows plain text. */
export function createParticleRenderer(
  canvas: HTMLCanvasElement,
  data: ParticleData,
): ParticleRenderer | null {
  const gl = canvas.getContext("webgl", {
    alpha: true, antialias: false, depth: false, premultipliedAlpha: true,
  });
  if (!gl) return null;

  const points = compile(gl, POINT_VERTEX, POINT_FRAGMENT);
  const dashes = compile(gl, DASH_VERTEX, POINT_FRAGMENT);
  const shrink = compile(gl, SCREEN_VERTEX, SHRINK_FRAGMENT);
  const blur = compile(gl, SCREEN_VERTEX, BLUR_FRAGMENT);
  const combine = compile(gl, SCREEN_VERTEX, COMBINE_FRAGMENT);

  const buffer = (values: Float32Array, usage: number = gl.STATIC_DRAW) => {
    const id = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, id);
    gl.bufferData(gl.ARRAY_BUFFER, values, usage);
    return id;
  };
  const pointInputs = [
    ["aSentence", 4, buffer(data.sentence)], ["aChart", 4, buffer(data.chart)],
    ["aMark", 4, buffer(data.mark)], ["aCloud", 4, buffer(data.cloud)],
    ["aRandom", 3, buffer(data.random)],
  ] as const;
  const dashValues = new Float32Array(MAX_DASHES * 3);
  const dashBuffer = buffer(dashValues, gl.DYNAMIC_DRAW);
  const corners = buffer(new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]));

  let view = { width: 1, height: 1, ratio: 1 };
  let layout: Layout = { phone: false, centreX: 0, centreY: 0, scale: 1 };
  let targets: { scene: Target; glowA: Target; glowB: Target } | null = null;
  let glowSize: readonly [number, number] = [1, 1];

  const input = (program: Program, name: string, size: number, id: WebGLBuffer | null) => {
    const at = program.attribute(name);
    if (at < 0) return;
    gl.bindBuffer(gl.ARRAY_BUFFER, id);
    gl.enableVertexAttribArray(at);
    gl.vertexAttribPointer(at, size, gl.FLOAT, false, 0, 0);
  };
  const bind = (unit: number, target: Target) => {
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, target.texture);
  };
  const screenPass = (program: Program, to: Target | null, width: number, height: number) => {
    gl.bindFramebuffer(gl.FRAMEBUFFER, to?.frame ?? null);
    gl.viewport(0, 0, width, height);
    input(program, "aCorner", 2, corners);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  };
  const release = () => {
    if (!targets) return;
    for (const t of Object.values(targets)) {
      gl.deleteTexture(t.texture);
      gl.deleteFramebuffer(t.frame);
    }
    targets = null;
  };

  const drawPoints = (seconds: number, pointer: Pointer) => {
    const m = momentAt(seconds);
    gl.useProgram(points.id);
    for (const [name, size, id] of pointInputs) input(points, name, size, id);
    gl.uniform2f(points.uniform("uView"), view.width, view.height);
    gl.uniform2f(points.uniform("uCentre"), layout.centreX, layout.centreY);
    gl.uniform3f(points.uniform("uPointer"), pointer.x, pointer.y, pointer.strength);
    for (const [name, value] of [
      ["uScale", layout.scale], ["uRatio", view.ratio], ["uPoint", layout.phone ? 0.95 : 1.2],
      ["uTime", m.time], ["uStart", m.start], ["uEnd", m.end], ["uProgress", m.progress],
      ["uStartYaw", m.startYaw], ["uEndYaw", m.endYaw],
    ] as const) gl.uniform1f(points.uniform(name), value);
    gl.drawArrays(gl.POINTS, 0, data.count);
    return m;
  };

  const drawDashes = (lines: readonly LevelLine[], light: number) => {
    const all = lines.flatMap((l) => l.dashes).slice(0, MAX_DASHES);
    all.forEach((d, i) => dashValues.set(d, i * 3));
    gl.useProgram(dashes.id);
    input(dashes, "aDash", 3, dashBuffer);
    gl.bufferSubData(gl.ARRAY_BUFFER, 0, dashValues);
    gl.uniform2f(dashes.uniform("uView"), view.width, view.height);
    gl.uniform1f(dashes.uniform("uRatio"), view.ratio);
    gl.uniform1f(dashes.uniform("uLight"), light * 0.95);
    gl.drawArrays(gl.POINTS, 0, all.length);
  };

  const drawGlow = (t: NonNullable<typeof targets>) => {
    const [w, h] = glowSize;
    gl.useProgram(shrink.id);
    bind(0, t.scene);
    gl.uniform1i(shrink.uniform("uImage"), 0);
    gl.uniform2f(shrink.uniform("uTexel"), 1 / canvas.width, 1 / canvas.height);
    screenPass(shrink, t.glowA, w, h);
    gl.useProgram(blur.id);
    gl.uniform1i(blur.uniform("uImage"), 0);
    gl.uniform1f(blur.uniform("uSigma"), (GLOW_CSS_PX * view.ratio) / GLOW_SHRINK);
    bind(0, t.glowA);
    gl.uniform2f(blur.uniform("uStep"), 1 / w, 0);
    screenPass(blur, t.glowB, w, h);
    bind(0, t.glowB);
    gl.uniform2f(blur.uniform("uStep"), 0, 1 / h);
    screenPass(blur, t.glowA, w, h);
  };

  return {
    resize(width, height, ratio, next) {
      view = { width, height, ratio };
      layout = next;
      canvas.width = Math.max(1, Math.round(width * ratio));
      canvas.height = Math.max(1, Math.round(height * ratio));
      glowSize = [
        Math.max(1, Math.round(canvas.width / GLOW_SHRINK)),
        Math.max(1, Math.round(canvas.height / GLOW_SHRINK)),
      ];
      release();
      targets = {
        scene: makeTarget(gl, canvas.width, canvas.height),
        glowA: makeTarget(gl, ...glowSize),
        glowB: makeTarget(gl, ...glowSize),
      };
    },
    draw(seconds, pointer) {
      if (!targets) return [];
      gl.bindFramebuffer(gl.FRAMEBUFFER, targets.scene.frame);
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE);
      const m = drawPoints(seconds, pointer);
      const lines = m.levels > 0 ? levelLines(m, layout) : [];
      if (lines.length > 0) drawDashes(lines, m.levels);
      gl.disable(gl.BLEND);
      drawGlow(targets);
      gl.useProgram(combine.id);
      bind(0, targets.scene);
      bind(1, targets.glowA);
      gl.uniform1i(combine.uniform("uImage"), 0);
      gl.uniform1i(combine.uniform("uGlow"), 1);
      screenPass(combine, null, canvas.width, canvas.height);
      return lines;
    },
    dispose() {
      release();
      for (const p of [points, dashes, shrink, blur, combine]) gl.deleteProgram(p.id);
      for (const [, , id] of pointInputs) gl.deleteBuffer(id);
      gl.deleteBuffer(dashBuffer);
      gl.deleteBuffer(corners);
    },
  };
}
