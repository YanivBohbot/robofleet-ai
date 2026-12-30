import type { IncomingMessage } from 'node:http';

import { Logger, type INestApplicationContext } from '@nestjs/common';
import { WsAdapter } from '@nestjs/platform-ws';

import { readBearerToken } from '../../../../common/auth/bearer-token';
import { checkRequestSource, type RequestSource } from '../../../../common/http/request-source';
import type { ChannelAccessDecision, RobotChannelAccess } from '../../application/ports';

/** ws's `verifyClient` callback: refuse with an HTTP status, or accept the upgrade. */
type AnswerUpgrade = (
  accepted: boolean,
  status?: number,
  message?: string,
  headers?: Record<string, string>,
) => void;

/**
 * Nest's WsAdapter, plus the access check of the robot channel BEFORE the upgrade is accepted
 * (ADR-0026): first the source of the request, as RequestSourceMiddleware does for HTTP, then the
 * token. It is here and not in the `@WebSocketGateway` options because a decorator cannot
 * inject a service. It applies to every gateway of the application: a second gateway for browsers
 * will need its own check.
 */
export class RobotChannelAdapter extends WsAdapter {
  private readonly accessLogger = new Logger(RobotChannelAdapter.name);

  constructor(
    app: INestApplicationContext,
    private readonly access: RobotChannelAccess,
    private readonly allowedHosts: readonly string[],
  ) {
    super(app);
  }

  override create(port: number, options?: Record<string, unknown>): unknown {
    return super.create(port, {
      ...options,
      // Two parameters on purpose: ws and WsAdapter read `length === 2` as "waits for the callback".
      // If it rejects (database down), WsAdapter logs the error and refuses the upgrade with a 500.
      verifyClient: (info: { req: IncomingMessage }, answer: AnswerUpgrade) =>
        this.checkUpgrade(info.req, answer),
    });
  }

  private async checkUpgrade(request: IncomingMessage, answer: AnswerUpgrade): Promise<void> {
    const decision = await this.decide(request);
    if (decision === 'ALLOWED') {
      answer(true);
      return;
    }
    this.accessLogger.warn({ decision }, 'Robot channel connection refused');
    if (decision === 'UNAUTHENTICATED') {
      answer(false, 401, undefined, { 'WWW-Authenticate': 'Bearer' });
    } else {
      answer(false, 403);
    }
  }

  private async decide(request: IncomingMessage): Promise<ChannelAccessDecision | RequestSource> {
    const source = checkRequestSource(request.headers, this.allowedHosts);
    if (source !== 'ALLOWED') {
      return source;
    }
    // The header only: a token in the URL would end up in logs.
    const token = readBearerToken(request.headers.authorization);
    return token === undefined ? 'UNAUTHENTICATED' : this.access.check(token);
  }
}
