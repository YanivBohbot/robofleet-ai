import type { IncomingHttpHeaders } from 'node:http';
import { isIPv4, isIPv6 } from 'node:net';

export type RequestSource = 'ALLOWED' | 'FOREIGN_HOST' | 'CROSS_SITE';

/** A name or an IPv4 address, or an IPv6 address in brackets; then an optional port. */
const HOST_HEADER = /^(?:([a-z0-9._-]+)|\[([a-f0-9:.]+)\])(?::[0-9]{1,5})?$/i;

/**
 * Protects a backend that listens on 127.0.0.1 from the web pages open in the user's browser
 * (security-architecture.md §2). Three headers that a page cannot change:
 * - `Host`. With DNS rebinding, a page's own domain name resolves to 127.0.0.1, so the browser takes
 *   this backend for the page's own server. The Host header still carries that name. An IP address is
 *   safe: rebinding needs a name.
 * - `Sec-Fetch-Site`. Old browsers do not send it, and no browser sends it to a plain http URL that
 *   it does not trust, such as http://0.0.0.0.
 * - `Origin`, for those cases: browsers send it with every cross-site POST and WebSocket upgrade.
 * Clients that are not browsers send neither of the last two.
 */
export function checkRequestSource(
  headers: Pick<IncomingHttpHeaders, 'host' | 'origin' | 'sec-fetch-site'>,
  allowedNames: readonly string[],
): RequestSource {
  const hostname = hostnameOf(headers.host ?? '');
  if (hostname === undefined || !isAllowedHostname(hostname, allowedNames)) {
    return 'FOREIGN_HOST';
  }
  const site = headers['sec-fetch-site'];
  const isSameSite = site === undefined || site === 'same-origin' || site === 'none';
  return isSameSite && isAllowedOrigin(headers.origin, hostname) ? 'ALLOWED' : 'CROSS_SITE';
}

/** Without port and brackets, or undefined when malformed. */
function hostnameOf(host: string): string | undefined {
  const [, nameOrIpv4, ipv6] = HOST_HEADER.exec(host) ?? [];
  if (ipv6 !== undefined) {
    return isIPv6(ipv6) ? ipv6.toLowerCase() : undefined;
  }
  return nameOrIpv4 === undefined ? undefined : normalized(nameOrIpv4);
}

function isAllowedHostname(hostname: string, allowedNames: readonly string[]): boolean {
  return (
    isIPv4(hostname) ||
    isIPv6(hostname) ||
    ['localhost', ...allowedNames].some((name) => normalized(name) === hostname)
  );
}

/**
 * The page comes from the same host, whatever its port, or from this machine: Vite serves the
 * dashboard on another port and rewrites the Host, not the Origin.
 */
function isAllowedOrigin(origin: string | undefined, hostname: string): boolean {
  if (origin === undefined) {
    return true;
  }
  const url = URL.parse(origin);
  // Differs for `null`, a list, a path or credentials: a browser sends exactly scheme://host[:port].
  if (url?.origin !== origin) {
    return false;
  }
  const originHostname = hostnameOf(url.host);
  return (
    originHostname !== undefined && (originHostname === hostname || isLoopback(originHostname))
  );
}

function isLoopback(hostname: string): boolean {
  return (
    hostname === 'localhost' ||
    hostname === '::1' ||
    (isIPv4(hostname) && hostname.startsWith('127.'))
  );
}

/** Names ignore the case, and one trailing dot (`backend.svc.cluster.local.` is the absolute form). */
function normalized(name: string): string {
  return name.toLowerCase().replace(/\.$/, '');
}
