import type { ConfigService } from '@nestjs/config';

import type { EnvironmentVariables } from './env.validation';

/**
 * Typed view of the validated environment. `true` tells ConfigService the values were validated,
 * so `config.get('BACKEND_PORT', { infer: true })` is a `number`, never `undefined`.
 */
export type AppConfig = ConfigService<EnvironmentVariables, true>;
