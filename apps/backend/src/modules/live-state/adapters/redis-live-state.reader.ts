import { Logger, type LoggerService } from '@nestjs/common';
import { ErrorReply } from 'redis';

import type { RedisClient } from '../../../infrastructure/redis/redis.module';
import type { LiveStateReader } from '../application/ports';
import { LiveStateUnavailableError } from '../domain/errors';
import { validateLiveHash, type LiveHashV1 } from '../domain/live-hash';

/** data-architecture.md, "Redis key contract live:v1". */
export function liveRobotKey(robotId: string): string {
  return `live:v1:robot:${robotId}`;
}

/** Upper bound for one read, so the live routes answer quickly (503) when Redis hangs. */
export const LIVE_READ_TIMEOUT_MS = 1_000;

/**
 * HGETALL of every key, in one round trip. One reply per key, in order: the hash as an object
 * (empty when the key does not exist), or an Error when Redis refused that one command.
 * Rejects when the batch as a whole failed (offline, timeout, connection lost).
 */
export type HashPipeline = (keys: readonly string[]) => Promise<readonly unknown[]>;

/** Injection token of the HashPipeline (the e2e tests replace it to play Redis). */
export const LIVE_HASH_PIPELINE = Symbol('LIVE_HASH_PIPELINE');

/**
 * The node-redis 6 implementation, through its automatic pipelining: every HGETALL is issued in
 * the same tick, and the client writes all the queued commands in one socket write (one round
 * trip). No MULTI/EXEC: no transaction, so a read never blocks the worker. Read commands only.
 *
 * Not `multi().execAsPipeline()`: in node-redis 6.4 it rejects the whole batch with the first
 * error reply, so one key of the wrong type would hide every other robot (seen in the Testcontainers
 * test). Here each key settles on its own: a refused command (ErrorReply, e.g. WRONGTYPE) is
 * returned in place; anything else (offline, timeout, closed) rejects the whole read.
 * `rejectInFlight` makes the timeout cover the wait for the replies too, not only the send.
 */
export function redisHashPipeline(client: RedisClient): HashPipeline {
  return async (keys) => {
    if (keys.length === 0) {
      return [];
    }
    const reader = client.withCommandOptions({
      timeout: LIVE_READ_TIMEOUT_MS,
      rejectInFlight: true,
    });
    const settled = await Promise.allSettled(keys.map((key) => reader.hGetAll(key)));
    return settled.map((result) => {
      if (result.status === 'fulfilled') {
        return result.value;
      }
      if (result.reason instanceof ErrorReply) {
        return result.reason;
      }
      throw result.reason;
    });
  };
}

/** Redis' error code for HGETALL on a key that is not a hash. */
const WRONG_TYPE = /^WRONGTYPE\b/;

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Reads the live:v1 hashes READ-ONLY (ADR-0007 exception A2) and validates each one against the
 * live.v1 contract. Robot payloads are untrusted, and so is what the worker derived from them:
 * one bad hash makes only that robot UNKNOWN (null) and logs a warning with the robot_id and the
 * failed rules, never the values.
 */
export class RedisLiveStateReader implements LiveStateReader {
  constructor(
    private readonly pipeline: HashPipeline,
    private readonly logger: Pick<LoggerService, 'warn'> = new Logger('LiveStateReader'),
  ) {}

  async readMany(robotIds: readonly string[]): Promise<Map<string, LiveHashV1 | null>> {
    if (robotIds.length === 0) {
      return new Map();
    }
    let replies: readonly unknown[];
    try {
      replies = await this.pipeline(robotIds.map(liveRobotKey));
    } catch (error) {
      throw this.unavailable(error);
    }
    if (replies.length !== robotIds.length) {
      throw this.unavailable(
        new Error(`${String(replies.length)} replies for ${String(robotIds.length)} keys`),
      );
    }
    const result = new Map<string, LiveHashV1 | null>();
    robotIds.forEach((robotId, index) => {
      result.set(robotId, this.toHash(robotId, replies[index]));
    });
    return result;
  }

  private toHash(robotId: string, reply: unknown): LiveHashV1 | null {
    if (reply instanceof Error) {
      if (WRONG_TYPE.test(reply.message)) {
        this.invalid(robotId, ['(key): WRONGTYPE']);
        return null;
      }
      // Anything else (LOADING, NOAUTH, OOM...) is about Redis, not about this robot's data.
      throw this.unavailable(reply);
    }
    // HGETALL of a missing key: the robot never sent anything yet. Not an error.
    if (isObject(reply) && Object.keys(reply).length === 0) {
      return null;
    }
    const validation = validateLiveHash(reply);
    if (!validation.valid) {
      this.invalid(robotId, validation.problems);
      return null;
    }
    return validation.hash;
  }

  private invalid(robotId: string, problems: readonly string[]): void {
    this.logger.warn(
      { robot_id: robotId, problems },
      'Invalid live:v1 hash ignored; the robot is reported as UNKNOWN',
    );
  }

  /** Logged server-side (with the request's correlation id); the client only gets a 503. */
  private unavailable(error: unknown): LiveStateUnavailableError {
    this.logger.warn(
      {
        error_type: error instanceof Error ? error.name : typeof error,
        reason: error instanceof Error ? error.message : String(error),
      },
      'Live state store unavailable',
    );
    return new LiveStateUnavailableError();
  }
}
