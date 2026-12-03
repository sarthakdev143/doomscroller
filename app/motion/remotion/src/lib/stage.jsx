// The 3D stage under every template: studio lighting, a gradient sky, a floor, image-based reflections and the post
// chain (depth of field focused on the subject, bloom, then a grade: saturation, warmth, vignette, fine grain).
import React, { useLayoutEffect, useMemo } from 'react';
import { ThreeCanvas } from '@remotion/three';
import { useFrame, useThree } from '@react-three/fiber';
import { useCurrentFrame } from 'remotion';
import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { BokehPass } from 'three/addons/postprocessing/BokehPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { W, H } from './camera.js';

const GRADE = {
  uniforms: { tDiffuse: { value: null }, time: { value: 0 }, sat: { value: 1.08 }, warm: { value: 0 }, vig: { value: .5 }, grain: { value: .016 } },
  vertexShader: 'varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
  fragmentShader: `uniform sampler2D tDiffuse; uniform float time, sat, warm, vig, grain; varying vec2 vUv;
    float h(vec2 p){ return fract(sin(dot(p, vec2(12.9898, 78.233)) + time * 13.7) * 43758.5453); }
    void main(){
      vec3 c = texture2D(tDiffuse, vUv).rgb;
      float l = dot(c, vec3(.2126, .7152, .0722));
      c = mix(vec3(l), c, sat);
      c += vec3(warm, warm * .35, -warm) * (1.0 - l);
      vec2 d = (vUv - .5) * vec2(.5625, 1.0);
      c *= 1.0 - vig * smoothstep(.2, .64, length(d));
      c += (h(vUv * 1024.0) - .5) * grain;
      gl_FragColor = vec4(c, 1.0);
    }`,
};

const KEY_DIR = new THREE.Vector3(.5, 1, .7).normalize();

function World({ P, opt, light }) {
  const { scene, gl } = useThree();
  const rig = useMemo(() => {
    scene.fog = new THREE.Fog(new THREE.Color(P.fog), opt.fogNear ?? 40, opt.fogFar ?? 220);
    const pm = new THREE.PMREMGenerator(gl), room = new RoomEnvironment();
    scene.environment = pm.fromScene(room, .04).texture; scene.environmentIntensity = opt.env ?? .55;
    room.dispose(); pm.dispose();
    const g = new THREE.Group();
    g.add(new THREE.HemisphereLight(new THREE.Color(P.sky[1]), new THREE.Color(P.floor), opt.hemi ?? .8));
    const key = new THREE.DirectionalLight(new THREE.Color(P.key), opt.keyI ?? 2.6);
    key.castShadow = opt.shadows !== false; key.shadow.mapSize.set(2048, 2048); key.shadow.bias = -.0002; key.shadow.normalBias = .02;
    const rim = new THREE.DirectionalLight(new THREE.Color(P.rim), opt.rimI ?? 2.2);
    g.add(key, key.target, rim);
    const sky = new THREE.Mesh(new THREE.SphereGeometry(1500, 32, 16), new THREE.ShaderMaterial({
      side: THREE.BackSide, depthWrite: false, fog: false,
      uniforms: Object.fromEntries(['a', 'b', 'c'].map((u, q) => [u, { value: new THREE.Color((Array.isArray(opt.sky) ? opt.sky : P.sky)[q]) }])),
      vertexShader: 'varying vec3 vP; void main(){ vP = normalize(position); gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
      fragmentShader: `uniform vec3 a, b, c; varying vec3 vP; void main(){ float y = vP.y;
        vec3 col = y > 0.0 ? mix(b, a, pow(smoothstep(0.0, .6, y), .7)) : mix(b, c, smoothstep(0.0, .2, -y));
        gl_FragColor = vec4(col, 1.0); }`,
    }));
    sky.frustumCulled = false;
    if (opt.sky !== false) g.add(sky);
    if (opt.floor !== false) {
      const floor = new THREE.Mesh(new THREE.CircleGeometry(900, 64), new THREE.MeshStandardMaterial({ color: new THREE.Color(P.floor), roughness: .42, metalness: .2 }));
      floor.rotation.x = -Math.PI / 2; floor.receiveShadow = true; g.add(floor);
    }
    return { g, key, rim, sky };
  }, [scene, gl]);
  // Lights travel with the subject so its shadow and rim always land in frame; light.dir aims the key (the globe's sun).
  const c = light?.c || new THREE.Vector3(), r = light?.r || 5, dir = light?.dir || KEY_DIR;
  rig.sky.position.copy(c);
  rig.key.target.position.copy(c);
  rig.key.position.copy(c).addScaledVector(dir, r * 3 + 10);
  rig.rim.position.copy(c).addScaledVector(dir.clone().set(-dir.x, dir.y * .5, -dir.z), r * 3 + 10);
  const sc = rig.key.shadow.camera, sr = r * 1.6 + 2;
  if (sc.right !== sr) { Object.assign(sc, { left: -sr, right: sr, top: sr, bottom: -sr, near: .5, far: r * 8 + 60 }); sc.updateProjectionMatrix(); }
  return <primitive object={rig.g} />;
}

function Cam({ pose, shift }) {
  const { camera } = useThree();
  useLayoutEffect(() => {
    camera.setViewOffset(W, H, 0, -shift, W, H);
    camera.near = .1; camera.far = 4000; camera.fov = pose.fov;
    camera.position.copy(pose.p); camera.lookAt(pose.l);
    camera.updateProjectionMatrix(); camera.updateMatrixWorld();
    camera.userData.focus = pose.focus ?? pose.p.distanceTo(pose.l);
    camera.userData.dof = pose.dof ?? 1;
  });
  return null;
}

function Post({ P, opt }) {
  const { gl, scene, camera } = useThree();
  const frame = useCurrentFrame();
  const chain = useMemo(() => {
    const target = new THREE.WebGLRenderTarget(W, H, { type: THREE.HalfFloatType, samples: opt.samples ?? 4 });
    const c = new EffectComposer(gl, target);
    c.setPixelRatio(gl.getPixelRatio()); c.setSize(W, H);
    c.addPass(new RenderPass(scene, camera));
    const bokeh = opt.dof === false ? null : new BokehPass(scene, camera, { focus: 10, aperture: 0, maxblur: .006 });
    if (bokeh) c.addPass(bokeh);
    if (opt.bloom !== 0) c.addPass(new UnrealBloomPass(new THREE.Vector2(W, H), opt.bloom ?? .45, .55, opt.bloomThreshold ?? .82));
    c.addPass(new OutputPass());
    const grade = new ShaderPass(GRADE);
    grade.uniforms.sat.value = P.grade[0]; grade.uniforms.warm.value = P.grade[1];
    c.addPass(grade);
    return { c, bokeh, grade };
  }, [gl, scene, camera]);
  useFrame(() => {
    if (chain.bokeh) {
      const f = camera.userData.focus || 10;
      chain.bokeh.uniforms.focus.value = f;
      chain.bokeh.uniforms.aperture.value = (camera.userData.dof ?? 1) * .0045 / Math.max(1, f);
    }
    chain.grade.uniforms.time.value = (frame % 300) / 30;
    chain.c.render();
  }, 1);
  return null;
}

// pose: {p, l, fov, focus?, dof?} from camera.js; light: {c, r}, the subject the key light follows.
export function Stage3D({ lk, scale = .7, pose, light, opt: opt0 = {}, children }) {
  const ov = window.__post || {}, opt = { ...opt0, ...ov };
  if (ov.scale) scale = ov.scale;
  return (
    <ThreeCanvas width={W} height={H} dpr={scale} style={{ position: 'absolute', left: 0, top: 0 }}
      gl={{ antialias: false, preserveDrawingBuffer: true, powerPreference: 'high-performance' }}
      camera={{ fov: 34, near: .1, far: 4000, position: [0, 2, 10] }}
      onCreated={({ gl }) => {
        gl.toneMapping = THREE.NeutralToneMapping; gl.toneMappingExposure = opt.exposure ?? 1.05;
        gl.shadowMap.enabled = opt.shadows !== false; gl.shadowMap.type = THREE.PCFShadowMap;
      }}>
      <World P={lk.P} opt={opt} light={light} />
      {children}
      <Cam pose={pose} shift={opt.shift ?? 110} />
      <Post P={lk.P} opt={opt} />
    </ThreeCanvas>
  );
}
