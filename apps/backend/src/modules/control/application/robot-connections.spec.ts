import { FakeRobotConnection } from '../../../../test/fakes/robot-control';
import { RobotConnections } from './robot-connections';

describe('RobotConnections', () => {
  it('gives a robot to the connection whose hello arrived last', () => {
    const connections = new RobotConnections();
    const [first, second] = [new FakeRobotConnection(), new FakeRobotConnection()];

    connections.attach('rbt-1', first, connections.nextHelloNumber());
    connections.attach('rbt-1', second, connections.nextHelloNumber());

    expect(connections.holderOf('rbt-1')).toBe(second);
  });

  it('goes by arrival, not by which hello was processed first', () => {
    const connections = new RobotConnections();
    const [older, newer] = [new FakeRobotConnection(), new FakeRobotConnection()];
    const olderHello = connections.nextHelloNumber();
    const newerHello = connections.nextHelloNumber();

    connections.attach('rbt-1', newer, newerHello);
    connections.attach('rbt-1', older, olderHello);

    expect(connections.holderOf('rbt-1')).toBe(newer);
  });

  it('releases only the robots the closed connection still holds', () => {
    const connections = new RobotConnections();
    const [old, current] = [new FakeRobotConnection(), new FakeRobotConnection()];
    const hello = connections.nextHelloNumber();
    connections.attach('rbt-1', old, hello);
    connections.attach('rbt-2', old, hello);
    connections.attach('rbt-1', current, connections.nextHelloNumber());

    connections.release(old);

    expect(connections.holderOf('rbt-1')).toBe(current);
    expect(connections.holderOf('rbt-2')).toBeUndefined();
  });
});
