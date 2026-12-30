import { Grid } from '@react-three/drei';
import { useFrame } from '@react-three/fiber';
import { memo, useLayoutEffect, useRef, useState } from 'react';
import { Object3D, type InstancedMesh } from 'three';

import { DOCK_SIZE_M, ROUTE_LOOP, WAREHOUSE } from '../floorMap/mapGeometry';
import { dashLoop, mapToScene, yawToSceneRotationY, type Vec3 } from './sceneGeometry';
import { STATIC_TAGS, placeLabel, type LabelRegistry } from './SceneLabels';
import type { ThemeColors } from './themeColors';
import { concreteTexture } from './WarehouseScenery';

/** The lights and the floor. Memoised, like the scenery: a poll changes nothing here. */

const W = WAREHOUSE.widthM;
const H = WAREHOUSE.heightM;
const FLOOR_CENTRE = mapToScene(W / 2, H / 2);
const FLAT = -Math.PI / 2;
const SHADOW_MAP_SIZE: [number, number] = [2048, 2048];
const LIGHT_POSITION: Vec3 = [FLOOR_CENTRE[0] - 14, 40, FLOOR_CENTRE[2] + 24];
const TAPE_DASHES = dashLoop(
  ROUTE_LOOP.map((name) => WAREHOUSE.waypoints[name]),
  1,
  0.6,
);

/** Soft indoor light: a cool sky / warm floor bounce, plus one warm key light with shadows. */
export const Lights = memo(function Lights({ dark }: { dark: boolean }) {
  const [target] = useState(() => new Object3D());
  return (
    <>
      <hemisphereLight args={['#f3f6ff', '#c2b9a8', dark ? 1.5 : 1.8]} />
      <primitive object={target} position={FLOOR_CENTRE} />
      <directionalLight
        target={target}
        position={LIGHT_POSITION}
        color="#fff4e2"
        intensity={dark ? 1.2 : 1.5}
        castShadow
        shadow-mapSize={SHADOW_MAP_SIZE}
        shadow-bias={-0.0004}
        shadow-normalBias={0.03}
        shadow-radius={4}
        shadow-camera-left={-30}
        shadow-camera-right={30}
        shadow-camera-top={24}
        shadow-camera-bottom={-24}
        shadow-camera-near={5}
        shadow-camera-far={110}
      />
    </>
  );
});

function FloorTape({ color }: { color: string }) {
  const mesh = useRef<InstancedMesh>(null);
  useLayoutEffect(() => {
    const instances = mesh.current;
    if (instances === null) {
      return;
    }
    const dummy = new Object3D();
    TAPE_DASHES.forEach((dash, index) => {
      dummy.position.set(...mapToScene(dash.xM, dash.yM, 0.006));
      dummy.rotation.set(0, yawToSceneRotationY(dash.yawRad), 0);
      dummy.scale.set(dash.lengthM, 1, 1);
      dummy.updateMatrix();
      instances.setMatrixAt(index, dummy.matrix);
    });
    instances.instanceMatrix.needsUpdate = true;
    instances.computeBoundingSphere();
  }, []);
  return (
    <instancedMesh ref={mesh} args={[undefined, undefined, TAPE_DASHES.length]} receiveShadow>
      <boxGeometry args={[1, 0.012, 0.16]} />
      <meshLambertMaterial color={color} />
    </instancedMesh>
  );
}

export const Floor = memo(function Floor({
  colors,
  labels,
}: {
  colors: ThemeColors;
  labels: LabelRegistry;
}) {
  useFrame(({ camera, size }) => {
    for (const tag of STATIC_TAGS) {
      placeLabel(labels.get(tag.key), tag.anchor, camera, size);
    }
  });
  return (
    <group>
      <mesh rotation-x={FLAT} position={FLOOR_CENTRE} receiveShadow>
        <planeGeometry args={[W, H]} />
        {/* Concrete: a generated mottling texture multiplied with the theme's floor colour. */}
        <meshLambertMaterial color={colors.floor} map={concreteTexture()} />
      </mesh>
      <Grid
        args={[W, H]}
        position={[FLOOR_CENTRE[0], 0.003, FLOOR_CENTRE[2]]}
        cellSize={1}
        sectionSize={5}
        cellThickness={0.7}
        sectionThickness={1.2}
        cellColor={colors.grid}
        sectionColor={colors.gridMajor}
        fadeDistance={1000}
        fadeStrength={0}
      />
      <FloorTape color={colors.tape} />
      {WAREHOUSE.docks.map(([x, y], index) => (
        <mesh key={`dock${String(index)}`} position={mapToScene(x, y, 0.015)} receiveShadow>
          <boxGeometry args={[DOCK_SIZE_M, 0.03, DOCK_SIZE_M]} />
          <meshLambertMaterial color={colors.mark} />
        </mesh>
      ))}
      {Object.entries(WAREHOUSE.waypoints).map(([name, [x, y]]) => (
        <mesh key={name} rotation-x={FLAT} position={mapToScene(x, y, 0.012)}>
          <circleGeometry args={[0.42, 4]} />
          <meshBasicMaterial color={colors.mark} />
        </mesh>
      ))}
    </group>
  );
});
