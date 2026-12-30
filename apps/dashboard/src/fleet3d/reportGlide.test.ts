import { expect, it } from 'vitest';

import type { Pose } from '../api/types';
import { REPORT_GLIDE_MS, poseOnGlide } from './reportGlide';

const pose = (x_m: number, yaw_rad = 0): Pose => ({ frame_id: 'map', x_m, y_m: 5, yaw_rad });
const from = { xM: 10, yM: 5, yawRad: 0 };

it('moves at a steady speed, and is on the report within 150 ms', () => {
  const glide = { report: pose(10.06), from, startedMs: 1000 };
  expect(poseOnGlide(glide, 1000).pose.xM).toBe(10);
  expect(poseOnGlide(glide, 1000 + REPORT_GLIDE_MS / 4).pose.xM).toBeCloseTo(10.015);
  expect(poseOnGlide(glide, 1000 + REPORT_GLIDE_MS / 2).pose.xM).toBeCloseTo(10.03);
  expect(poseOnGlide(glide, 1150)).toEqual({
    pose: { xM: 10.06, yM: 5, yawRad: 0 },
    settled: true,
  });
});

it('turns by the shortest way', () => {
  const glide = { report: pose(10, -3.1), from: { ...from, yawRad: 3.1 }, startedMs: 0 };
  expect(Math.abs(poseOnGlide(glide, REPORT_GLIDE_MS / 2).pose.yawRad)).toBeCloseTo(Math.PI);
});

it('does not slide across the floor after a long jump', () => {
  expect(poseOnGlide({ report: pose(30), from, startedMs: 0 }, 1).settled).toBe(true);
});
