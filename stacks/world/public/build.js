// Resolved asset -> three.js meshes. docs/world.md.
//
// Shared by the world client (main.js, which adds Rapier colliders on top)
// and the preview page (preview.js, which only renders). Keeping the mesh
// code in one place is the point of the preview: the thumbnail Hermes looks
// at is built by exactly the code that builds the asset in the world.

import * as THREE from 'three';

const deg = (d) => (d * Math.PI) / 180;

const materials = new Map();
export function material(color) {
  if (!materials.has(color)) {
    materials.set(color, new THREE.MeshStandardMaterial({ color, flatShading: true, roughness: 0.85, metalness: 0 }));
  }
  return materials.get(color);
}

// Few segments on purpose: this is the low-poly look, and it keeps hulls cheap.
export function geometryFor(part) {
  switch (part.shape) {
    case 'box':
      return new THREE.BoxGeometry(...part.size);
    case 'sphere':
      return new THREE.SphereGeometry(part.radius, 10, 7);
    case 'cylinder':
      return new THREE.CylinderGeometry(part.radius, part.radius, part.height, 10);
    case 'cone':
      return new THREE.ConeGeometry(part.radius, part.height, 10);
  }
}

// One Group per asset, one Mesh per part, children in `parts` order (main.js
// relies on that order to pair each mesh with its collider). The group is
// placed at the asset's origin and turned by rotate_y; callers that want the
// asset at the origin (the preview) just reset group.position/rotation.
export function buildMeshes(a) {
  const group = new THREE.Group();
  group.name = a.name;
  group.position.set(...a.origin);
  group.rotation.y = a.rotateY;
  for (const part of a.parts) {
    const mesh = new THREE.Mesh(geometryFor(part), material(part.color || '#cccccc'));
    mesh.position.set(...part.position);
    if (part.scale) mesh.scale.set(...part.scale);
    if (part.rotation) mesh.rotation.set(deg(part.rotation[0]), deg(part.rotation[1]), deg(part.rotation[2]));
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    group.add(mesh);
  }
  return group;
}
