// FBX (Microsoft Rocketbox, MIT) -> GLB. Usage: node convert.mjs avatar <fbx> <texdir> <out.glb> | anims <out.glb> <skeleton-avatar.fbx> <name=clip.fbx>...
import fs from 'fs';
import path from 'path';
import * as THREE from 'three';
import { FBXLoader } from 'three/examples/jsm/loaders/FBXLoader.js';
import { GLTFExporter } from 'three/examples/jsm/exporters/GLTFExporter.js';
import { NodeIO } from '@gltf-transform/core';
import { resample, prune, dedup } from '@gltf-transform/functions';
globalThis.FileReader = class { readAsArrayBuffer(b){ b.arrayBuffer().then(r=>{this.result=r; this.onloadend&&this.onloadend();}); }
  readAsDataURL(b){ b.arrayBuffer().then(r=>{this.result='data:application/octet-stream;base64,'+Buffer.from(r).toString('base64'); this.onloadend&&this.onloadend();}); } };
THREE.TextureLoader.prototype.load = function(url){ const t=new THREE.Texture(); t.userData.src=path.basename(url); return t; };
const load = f => { const b=fs.readFileSync(f); return new FBXLoader().parse(b.buffer.slice(b.byteOffset,b.byteOffset+b.byteLength),''); };
const exportGLB = (obj, animations) => new GLTFExporter().parseAsync(obj, {binary:true, animations, onlyVisible:false});
const [mode, ...a] = process.argv.slice(2);
if (mode === 'avatar') {
  const [fbx, texdir, out] = a;
  const obj = load(fbx);
  const texFor = {};
  obj.traverse(o => { if (!o.isMesh) return;
    o.material = [].concat(o.material).map(m => {
      const src = m.map?.userData.src; const n = new THREE.MeshStandardMaterial({name:m.name, roughness:0.78, metalness:0});
      if (src) texFor[m.name] = src.replace('.tga','');
      if (m.alphaMap || /opacity/.test(m.name)) { n.transparent = false; n.alphaTest = 0.4; n.side = THREE.DoubleSide; }
      return n; });
    if (o.material.length === 1) o.material = o.material[0];
  });
  obj.animations = [];
  const glb = await exportGLB(obj, []);
  const io = new NodeIO(); const doc = await io.readBinary(new Uint8Array(glb));
  for (const m of doc.getRoot().listMaterials()) {
    const base = texFor[m.getName()]; if (!base) continue;
    const jpg = path.join(texdir, base + '.jpg'), png = path.join(texdir, base + '.png');
    const file = fs.existsSync(png) ? png : jpg; if (!fs.existsSync(file)) { console.error('no tex', base); continue; }
    const tex = doc.createTexture(base).setImage(fs.readFileSync(file)).setMimeType(file.endsWith('.png') ? 'image/png' : 'image/jpeg');
    m.setBaseColorTexture(tex);
    if (file.endsWith('.png')) { m.setAlphaMode('MASK'); m.setAlphaCutoff(0.4); m.setDoubleSided(true); }
  }
  for (const an of doc.getRoot().listAnimations()) an.dispose();
  fs.writeFileSync(out, await io.writeBinary(doc));
} else {
  const [out, avatarFbx, ...pairs] = a;
  const keep=new Set(); load(avatarFbx).traverse(o=>{ if(o.isBone) keep.add(o.name); });
  let base = null; const clips = [];
  for (const p of pairs) { const [name, f] = p.split('='); const o = load(f);
    if (!base) base = o;
    const c = o.animations[0]; c.name = name;
    // keep rotations for all bones; positions only for the pelvis/root (in-place clips)
    c.tracks = c.tracks.filter(t => keep.has(t.name.slice(0, t.name.lastIndexOf('.'))) && (t.name.endsWith('.quaternion') || /^Bip01(\.| Pelvis\.)/.test(t.name)));
    // in-place: remove the linear travel of the root (keeps the walk's natural bob/sway)
    for (const t of c.tracks) if (/^Bip01\.position$/.test(t.name)) { const v = t.values, n = t.times.length, T = t.times[n - 1] || 1;
      for (let k = 0; k < 3; k++) { const d = v[(n - 1) * 3 + k] - v[k]; for (let i = 0; i < n; i++) v[i * 3 + k] -= d * (t.times[i] / T); } }
    clips.push(c); }
  const glb = await exportGLB(base, clips);
  const io = new NodeIO(); const doc = await io.readBinary(new Uint8Array(glb));
  for (const m of doc.getRoot().listMeshes()) m.dispose();
  await doc.transform(resample({tolerance:5e-4}), dedup(), prune());
  fs.writeFileSync(out, await io.writeBinary(doc));
}
console.log('ok', mode);
