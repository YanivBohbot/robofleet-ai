import type { PlanarPose } from './sceneGeometry';

/**
 * The order of the work of one frame: the robots move, then the camera, then everything placed on
 * the screen (the default, 0). Never above 0: react-three-fiber would stop drawing by itself.
 */
export const FRAME_ORDER = { robots: -3, followCamera: -2 } as const;

/** Where each robot was drawn last, by robot id. Written by the robots, before the camera reads. */
export type DrawnPoses = Map<string, PlanarPose>;
