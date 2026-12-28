import {
  Module,
  type DynamicModule,
  type FactoryProvider,
  type ModuleMetadata,
} from '@nestjs/common';

import { REDIS_CLIENT, RedisModule } from '../../infrastructure/redis/redis.module';
import { LiveStateController } from './adapters/http/live-state.controller';
import {
  LIVE_HASH_PIPELINE,
  RedisLiveStateReader,
  redisHashPipeline,
  type HashPipeline,
} from './adapters/redis-live-state.reader';
import { LiveStateService } from './application/live-state.service';
import {
  LIVE_STATE_CLOCK,
  LIVE_STATE_READER,
  REGISTERED_ROBOTS,
  type Clock,
  type LiveStateReader,
  type RegisteredRobots,
} from './application/ports';

export interface LiveStateModuleOptions {
  /** The modules whose providers `registeredRobots` injects (the fleet module). */
  imports: NonNullable<ModuleMetadata['imports']>;
  /** Builds the RegisteredRobots port. Supplied by the composition root (src/wiring). */
  registeredRobots: Omit<FactoryProvider<RegisteredRobots>, 'provide'>;
}

/**
 * The live robot state API (P1-11): GET /robots/live and GET /robots/{robot_id}/live. It reads the
 * Redis `live:v1:*` read model READ-ONLY (ADR-0007 exception A2; the telemetry worker is the
 * single writer) and owns no store. Which robots exist comes from the fleet registry through the
 * RegisteredRobots port, which the composition root provides: a module never imports another one.
 */
@Module({})
export class LiveStateModule {
  static forRoot(options: LiveStateModuleOptions): DynamicModule {
    return {
      module: LiveStateModule,
      imports: [RedisModule, ...options.imports],
      controllers: [LiveStateController],
      providers: [
        { provide: REGISTERED_ROBOTS, ...options.registeredRobots },
        { provide: LIVE_HASH_PIPELINE, inject: [REDIS_CLIENT], useFactory: redisHashPipeline },
        {
          provide: LIVE_STATE_READER,
          inject: [LIVE_HASH_PIPELINE],
          useFactory: (pipeline: HashPipeline) => new RedisLiveStateReader(pipeline),
        },
        { provide: LIVE_STATE_CLOCK, useValue: (() => new Date()) satisfies Clock },
        {
          provide: LiveStateService,
          inject: [REGISTERED_ROBOTS, LIVE_STATE_READER, LIVE_STATE_CLOCK],
          useFactory: (registered: RegisteredRobots, reader: LiveStateReader, clock: Clock) =>
            new LiveStateService(registered, reader, clock),
        },
      ],
      // Read by the mission module, through the composition root.
      exports: [LiveStateService],
    };
  }
}
