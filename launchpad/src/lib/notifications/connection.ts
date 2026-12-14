import type { Signer } from '@aws-sdk/rds-signer';
import type { ClientConfig } from 'pg';
import { parse, toClientConfig } from 'pg-connection-string';
import { databaseUrl, rdsIamAuth } from './settings';

export type Tokens = (host: string, port: number, user: string) => () => Promise<string>;

const shared = globalThis as typeof globalThis & { launchpadDatabaseConfig?: ClientConfig };

// One per process, shared by the pool and the LISTEN connection.
export function databaseConfig(): ClientConfig {
  if (shared.launchpadDatabaseConfig) return shared.launchpadDatabaseConfig;
  const url = databaseUrl();
  if (!url) throw new Error('LAUNCHPAD_DATABASE_URL is not set');
  return (shared.launchpadDatabaseConfig = connectionConfig(url));
}

export function connectionConfig(
  url: string,
  iam: boolean = rdsIamAuth(),
  tokens: Tokens = rdsTokens,
): ClientConfig {
  if (!iam) return { connectionString: url };
  const options = parse(url);
  if (options.sslmode !== 'verify-full') {
    throw new Error('RDS IAM auth needs sslmode=verify-full in LAUNCHPAD_DATABASE_URL');
  }
  if (options.password) {
    throw new Error('LAUNCHPAD_DATABASE_URL has a password, but RDS IAM auth logs in with tokens');
  }
  // Parts, not connectionString: pg would let the URL's empty password override the function.
  const config = toClientConfig(options);
  if (!config.host || !config.user) {
    throw new Error('RDS IAM auth needs a host and user in LAUNCHPAD_DATABASE_URL');
  }
  return { ...config, password: tokens(config.host, config.port ?? 5432, config.user) };
}

function rdsTokens(hostname: string, port: number, username: string): () => Promise<string> {
  let signer: Promise<Signer> | undefined;
  return async () => {
    signer ??= import('@aws-sdk/rds-signer').then(
      ({ Signer }) => new Signer({ hostname, port, username }),
    );
    return (await signer).getAuthToken();
  };
}
