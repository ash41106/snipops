"use client";

import { useMemo, useRef } from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import * as THREE from "three";

const SEG = 240;
const ACROSS = 16;

const vert = /* glsl */ `
varying vec3 vN; varying vec3 vP; varying vec2 vUv;
void main(){
  vUv = uv;
  vN = normalize(normalMatrix * normal);
  vec4 mv = modelViewMatrix * vec4(position,1.0);
  vP = mv.xyz;
  gl_Position = projectionMatrix * mv;
}`;

const frag = /* glsl */ `
precision highp float;
varying vec3 vN; varying vec3 vP; varying vec2 vUv;
uniform float uTime;
void main(){
  vec3 N = normalize(vN); if(!gl_FrontFacing) N = -N;
  vec3 V = normalize(-vP);
  float ndv = clamp(dot(N,V),0.0,1.0);
  float fres = pow(1.0-ndv, 2.2);
  vec3 peach = vec3(1.0,0.78,0.70);
  vec3 pink  = vec3(0.97,0.62,0.69);
  vec3 coral = vec3(0.92,0.42,0.44);
  vec3 col = mix(peach, pink, smoothstep(0.1,0.9,ndv*0.8+vUv.y*0.35));
  col = mix(col, coral, clamp((1.0-ndv)*0.9 + 0.12*sin(vUv.x*14.0+uTime*0.25),0.0,1.0));
  // thin-film interference
  vec3 film = 0.5+0.5*cos(6.2831*(ndv*1.15 + vec3(0.0,0.33,0.67) + vUv.x*3.0 + uTime*0.02));
  float e = abs(vUv.y-0.5)*2.0;
  float edge = smoothstep(0.80,1.0,e);
  vec3 gold = vec3(0.98,0.80,0.42);
  vec3 lilac = vec3(0.72,0.64,0.95);
  col = mix(col, film, fres*0.55);
  col = mix(col, mix(gold,lilac,smoothstep(0.88,1.0,e)), edge*0.75);
  col = mix(col, film, smoothstep(0.93,1.0,e)*0.6);
  vec3 L = normalize(vec3(-0.4,0.7,0.6));
  float spec = pow(max(dot(reflect(-L,N),V),0.0),48.0);
  col += vec3(1.0,0.96,0.92)*spec*0.8;
  float a = clamp(0.30 + fres*0.45 + edge*0.35 + spec*0.6, 0.0, 0.93);
  gl_FragColor = vec4(col, a);
}`;

function RibbonMesh({ paused }: { paused: boolean }) {
  const group = useRef<THREE.Group>(null);
  const size = useThree((s) => s.size);

  const { geo, mat, base } = useMemo(() => {
    const curve = new THREE.CatmullRomCurve3(
      [
        [6.2, 3.4, -1.4],
        [3.6, 2.3, 0.8],
        [1.4, 0.9, -0.6],
        [-0.8, -0.3, 1.0],
        [-3.0, -1.4, -0.4],
        [-6.4, -2.8, 0.6],
      ].map((p) => new THREE.Vector3(...p)),
      false,
      "catmullrom",
      0.5,
    );
    const pts: THREE.Vector3[] = [];
    const side: THREE.Vector3[] = [];
    const nrm: THREE.Vector3[] = [];
    const up = new THREE.Vector3(0, 0, 1);
    for (let i = 0; i <= SEG; i++) {
      const t = i / SEG;
      pts.push(curve.getPointAt(t));
      const T = curve.getTangentAt(t);
      const s = new THREE.Vector3().crossVectors(T, up).normalize();
      side.push(s);
      nrm.push(new THREE.Vector3().crossVectors(s, T).normalize());
    }
    const g = new THREE.BufferGeometry();
    const n = (SEG + 1) * (ACROSS + 1);
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(n * 3), 3));
    g.setAttribute("normal", new THREE.BufferAttribute(new Float32Array(n * 3), 3));
    const uv = new Float32Array(n * 2);
    const idx: number[] = [];
    for (let i = 0; i <= SEG; i++)
      for (let j = 0; j <= ACROSS; j++) {
        const k = i * (ACROSS + 1) + j;
        uv[k * 2] = i / SEG;
        uv[k * 2 + 1] = j / ACROSS;
        if (i < SEG && j < ACROSS) {
          const a = k, b = k + 1, c = k + ACROSS + 1, d = c + 1;
          idx.push(a, b, c, b, d, c);
        }
      }
    g.setAttribute("uv", new THREE.BufferAttribute(uv, 2));
    g.setIndex(idx);
    const m = new THREE.ShaderMaterial({
      vertexShader: vert,
      fragmentShader: frag,
      uniforms: { uTime: { value: 0 } },
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      toneMapped: false,
    });
    return { geo: g, mat: m, base: { pts, side, nrm } };
  }, []);

  const update = (time: number) => {
    const pos = geo.getAttribute("position") as THREE.BufferAttribute;
    const { pts, side, nrm } = base;
    const v = new THREE.Vector3();
    for (let i = 0; i <= SEG; i++) {
      const t = i / SEG;
      const phi = 1.05 * Math.sin(t * 6.2 + time * 0.22) + 0.5 * Math.sin(t * 13.0 - time * 0.15) + t * 0.8;
      const w = 0.8 + 0.45 * Math.sin(t * 4.0 + 1.0 + time * 0.1) + 0.35 * Math.sin(t * Math.PI);
      const c = Math.cos(phi), s = Math.sin(phi);
      for (let j = 0; j <= ACROSS; j++) {
        const o = (j / ACROSS - 0.5) * 2 * w;
        v.copy(pts[i])
          .addScaledVector(side[i], o * c)
          .addScaledVector(nrm[i], o * s);
        pos.setXYZ(i * (ACROSS + 1) + j, v.x, v.y, v.z);
      }
    }
    pos.needsUpdate = true;
    geo.computeVertexNormals();
    mat.uniforms.uTime.value = time;
  };

  useFrame((state) => {
    const t = paused ? 0 : state.clock.elapsedTime;
    update(t + 3.0);
    const g = group.current;
    if (g) {
      g.rotation.y += (state.pointer.x * 0.12 - g.rotation.y) * 0.04;
      g.rotation.x += (-state.pointer.y * 0.08 - g.rotation.x) * 0.04;
    }
  });

  const aspect = size.width / Math.max(size.height, 1);
  const k = THREE.MathUtils.clamp(aspect / 1.6, 0.42, 1.0);
  return (
    <group ref={group} scale={k * 1.0} position={[aspect < 1 ? -0.2 : 0, 0, 0]}>
      <mesh geometry={geo} material={mat} frustumCulled={false} />
    </group>
  );
}

export default function Ribbon({ active, onReady }: { active: boolean; onReady: () => void }) {
  return (
    <Canvas
      dpr={[1, 1.75]}
      frameloop={active ? "always" : "never"}
      camera={{ fov: 35, position: [0, 0, 9] }}
      gl={{ alpha: true, antialias: true, powerPreference: "high-performance" }}
      onCreated={({ gl }) => {
        gl.setClearColor(0x000000, 0);
        onReady();
      }}
      aria-hidden
    >
      <RibbonMesh paused={false} />
    </Canvas>
  );
}
