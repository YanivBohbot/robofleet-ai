import { InvalidRobotMessageError, parseRobotMessage } from './robot-message';

const MISSION_ID = '0193b0a0-0000-7000-8000-0000000000aa';
const ROBOT = {
  robot_id: 'rbt-sim-amr-0001',
  emergency_stopped: true,
  active_mission_id: MISSION_ID,
  last_mission: { mission_id: MISSION_ID, outcome: 'FAILED', reason: 'low_battery' },
};

const SESSION_ID = '0193b0a0-0000-7000-8000-0000000000bb';
const DRIVING = {
  robot_id: 'rbt-sim-amr-0001',
  session_id: SESSION_ID,
  state: 'DRIVING',
  end_reason: null,
  last_sequence: 12,
  pose: { frame_id: 'map', x_m: 12.4, y_m: 3.25, yaw_rad: 1.5 },
  velocity: { linear_x_mps: 0.8, angular_z_radps: -0.5 },
};

const parse = (event: unknown, data: unknown) => parseRobotMessage(JSON.stringify({ event, data }));

function problemOf(text: string): string {
  try {
    parseRobotMessage(text);
  } catch (error) {
    if (error instanceof InvalidRobotMessageError) {
      return error.message;
    }
    throw error;
  }
  throw new Error('expected parseRobotMessage to throw');
}

describe('parseRobotMessage', () => {
  it('reads a hello', () => {
    expect(parse('hello', { robots: [ROBOT] })).toEqual({
      event: 'hello',
      robots: [
        {
          robotId: 'rbt-sim-amr-0001',
          emergencyStopped: true,
          activeMissionId: MISSION_ID,
          lastMission: { missionId: MISSION_ID, outcome: 'FAILED', reason: 'low_battery' },
        },
      ],
    });
  });

  it('reads a driving state', () => {
    expect(parse('driving_state', DRIVING)).toEqual({
      event: 'driving_state',
      report: {
        robotId: 'rbt-sim-amr-0001',
        sessionId: SESSION_ID,
        state: 'DRIVING',
        endReason: null,
        lastSequence: 12,
        pose: { xM: 12.4, yM: 3.25, yawRad: 1.5 },
        velocity: { linearMps: 0.8, angularRadps: -0.5 },
      },
    });
  });

  it.each([
    ['a robot id that is not one', { robot_id: 'x' }],
    ['a session id that is not a UUID', { session_id: 'x' }],
    ['a sequence with decimals', { last_sequence: 1.5 }],
    ['a position as text', { pose: { ...DRIVING.pose, x_m: '1' } }],
    ['a yaw above pi', { pose: { ...DRIVING.pose, yaw_rad: 3.2 } }],
    ['another frame', { pose: { ...DRIVING.pose, frame_id: 'odom' } }],
    ['no speed', { velocity: {} }],
  ])('rejects a driving state with %s', (_case, change) => {
    expect(() => parse('driving_state', { ...DRIVING, ...change })).toThrow(
      InvalidRobotMessageError,
    );
  });

  it('rejects a number too large for a float (1e999 in JSON)', () => {
    const text = JSON.stringify({ event: 'driving_state', data: DRIVING }).replace('12.4', '1e999');

    expect(problemOf(text)).toBe('pose.x_m is invalid');
  });

  it('ignores unknown fields (tolerant reader)', () => {
    const message = parse('hello', { robots: [{ ...ROBOT, colour: 'red' }], version: 2 });

    expect(JSON.stringify(message)).not.toContain('red');
  });

  it.each([
    ['text that is not JSON', '{'],
    ['a JSON array', '[]'],
    ['null', 'null'],
    ['no data', '{"event":"hello"}'],
    ['data that is an array', '{"event":"hello","data":[]}'],
    ['an unknown event', '{"event":"move","data":{}}'],
    ['the outgoing event', '{"event":"command","data":{}}'],
    ['an event named like an object method', '{"event":"constructor","data":{}}'],
  ])('rejects %s', (_case, text) => {
    expect(() => parseRobotMessage(text)).toThrow(InvalidRobotMessageError);
  });

  it('rejects more than 1000 robots', () => {
    const robots = Array.from({ length: 1001 }, () => ROBOT);

    expect(() => parse('hello', { robots })).toThrow(InvalidRobotMessageError);
    expect(() => parse('hello', { robots: robots.slice(1) })).not.toThrow();
  });

  it('names the failed field but never the received value', () => {
    const bad = JSON.stringify({
      event: 'hello',
      data: { robots: [ROBOT, { ...ROBOT, robot_id: 'secret-value' }] },
    });

    expect(problemOf(bad)).toBe('robots[1].robot_id is invalid');
    expect(problemOf('{"event":"secret-value","data":{}}')).toBe('event is invalid');
    expect(problemOf('secret-value')).toBe('message is not JSON');
  });
});
