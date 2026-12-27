import { WebSocketGateway, type OnGatewayConnection } from '@nestjs/websockets';
import type { WebSocket } from 'ws';

import { API_PREFIX } from '../../../../common/http/api-prefix';
import type { RobotConnection } from '../../application/ports';
import { RobotChannelService } from '../../application/robot-channel.service';

/** The global prefix does not apply to gateways, so the path is complete. */
export const ROBOT_CHANNEL_PATH = `/${API_PREFIX}/robot-channel`;
/**
 * ws closes the connection (code 1009) on a larger message, before reading it entirely. The largest
 * valid `hello` (1000 robots with the longest ids) is about 270 KB.
 */
export const MAX_MESSAGE_BYTES = 512 * 1024;

/** RFC 6455 §7.4.1: the robot broke a rule of the channel. */
const POLICY_VIOLATION = 1008;

/**
 * The WebSocket side of the robot command channel (ADR-0026).
 *
 * It reads the socket itself instead of declaring `@SubscribeMessage` handlers, for two reasons:
 * WsAdapter silently drops bad JSON and unknown events, which must close the connection here, and
 * it handles messages in parallel, while a `hello` must be finished before the next message.
 *
 * So the global guards never run on robot messages (they run on `@SubscribeMessage` handlers, and
 * JwtAuthGuard refuses those). The access check is at the upgrade, in RobotChannelAdapter: no
 * connection reaches this class without it. Without that adapter, `verifyClient` below refuses all.
 */
@WebSocketGateway({
  path: ROBOT_CHANNEL_PATH,
  maxPayload: MAX_MESSAGE_BYTES,
  verifyClient: () => false,
})
export class RobotChannelGateway implements OnGatewayConnection<WebSocket> {
  constructor(private readonly channel: RobotChannelService) {}

  handleConnection(socket: WebSocket): void {
    const connection: RobotConnection = {
      send: (message) => {
        socket.send(message);
      },
      close: (reason) => {
        socket.close(POLICY_VIOLATION, reason);
      },
    };
    this.channel.connected(connection);
    socket.on('message', (data) => {
      // A Buffer: ws's default `binaryType` is "nodebuffer".
      this.channel.received(connection, (data as Buffer).toString('utf8'));
    });
    socket.on('close', () => {
      this.channel.disconnected(connection);
    });
  }
}
