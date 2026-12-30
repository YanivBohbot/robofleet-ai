import { checkRequestSource } from './request-source';

const ALLOWED_NAMES = ['backend.robofleet.svc.cluster.local', 'Other.Internal.'];

describe('checkRequestSource: the Host', () => {
  it.each([
    '127.0.0.1',
    '127.0.0.1:3000',
    '10.244.0.12:3000', // the kubelet probes call the pod's IP
    '[::1]',
    '[::1]:3000',
    '[::ffff:127.0.0.1]:3000',
    '[FD00::A]:3000',
    'localhost',
    'localhost:5173',
    'LocalHost:3000',
    'localhost.',
    'localhost.:3000',
    'backend.robofleet.svc.cluster.local:3000',
    'backend.robofleet.svc.cluster.local.:3000',
    'BACKEND.RoboFleet.svc.cluster.local',
    'other.internal',
  ])('accepts %s', (host) => {
    expect(checkRequestSource({ host }, ALLOWED_NAMES)).toBe('ALLOWED');
  });

  it.each([
    'evil.example',
    'evil.example:3000',
    '127.0.0.1.evil.example',
    'localhost.evil.example',
    'evil-localhost',
    'app.localhost',
    'backend',
    'backend.robofleet.svc.cluster.local.evil.example',
    'x.backend.robofleet.svc.cluster.local',
    'localhost..',
    // Not the dotted form: a browser never sends these, it rewrites them first.
    '127.1',
    '2130706433',
    '0x7f.0.0.1',
    '256.0.0.1',
    // Malformed
    '',
    '.',
    ':3000',
    ' localhost',
    'localhost:',
    'localhost:port',
    'localhost:3000:3000',
    'evil.example@localhost',
    'localhost@evil.example',
    'localhost/evil.example',
    'localhost,evil.example',
    '::1',
    '[::1',
    '[::1].evil.example',
    '[evil.example]',
    '[127.0.0.1]',
    '[]',
  ])('refuses "%s"', (host) => {
    expect(checkRequestSource({ host }, ALLOWED_NAMES)).toBe('FOREIGN_HOST');
  });

  it('refuses a request without a Host', () => {
    expect(checkRequestSource({}, ALLOWED_NAMES)).toBe('FOREIGN_HOST');
  });

  it('accepts no name but localhost when none is configured', () => {
    expect(checkRequestSource({ host: 'localhost' }, [])).toBe('ALLOWED');
    expect(checkRequestSource({ host: 'backend.robofleet.svc.cluster.local' }, [])).toBe(
      'FOREIGN_HOST',
    );
  });
});

describe('checkRequestSource: Sec-Fetch-Site', () => {
  const host = '127.0.0.1:3000';

  it.each(['same-origin', 'none', undefined])('accepts %s', (site) => {
    expect(checkRequestSource({ host, 'sec-fetch-site': site }, [])).toBe('ALLOWED');
  });

  it.each(['cross-site', 'same-site', '', 'same-origin, cross-site', 'Same-Origin'])(
    'refuses "%s"',
    (site) => {
      expect(checkRequestSource({ host, 'sec-fetch-site': site }, [])).toBe('CROSS_SITE');
    },
  );

  it('does not let same-origin excuse a foreign Host: that is what DNS rebinding sends', () => {
    expect(checkRequestSource({ host: 'evil.example', 'sec-fetch-site': 'same-origin' }, [])).toBe(
      'FOREIGN_HOST',
    );
  });
});

describe('checkRequestSource: the Origin, for browsers that send no Sec-Fetch-Site', () => {
  it.each([
    ['127.0.0.1:3000', undefined], // the simulator, the fleet agent, curl
    ['127.0.0.1:3000', 'http://127.0.0.1:3000'],
    ['127.0.0.1:3000', 'http://127.0.0.1:5173'], // the dashboard: Vite rewrites the Host only
    ['127.0.0.1:3000', 'http://localhost:5173'],
    ['127.0.0.1:3000', 'http://[::1]:5173'],
    ['127.0.0.1:3000', 'http://127.0.0.2:5173'],
    ['127.0.0.1:8080', 'http://127.0.0.1:8080'], // the dashboard through the Gateway
    ['192.168.1.20:3000', 'http://192.168.1.20:8080'],
    ['[fd00::a]:3000', 'http://[fd00::a]:8080'],
    ['other.internal.:3000', 'https://other.internal'],
  ])('accepts, for the Host %s, the Origin %s', (host, origin) => {
    expect(checkRequestSource({ host, origin }, ALLOWED_NAMES)).toBe('ALLOWED');
  });

  it.each([
    'http://evil.example',
    'http://127.0.0.1.evil.example',
    'http://localhost.evil.example',
    'http://192.168.1.20',
    'http://0.0.0.0:3000',
    // An allowed name is not enough: it must be the one of the Host.
    'http://other.internal',
    'null',
    '',
    '127.0.0.1',
    'http://127.0.0.1/path',
    'http://evil.example@127.0.0.1',
    'http://127.0.0.1, http://evil.example',
    'http://127.0.0.1,http://evil.example',
    'http://127.0.0.1 http://evil.example',
    'file://',
    'chrome-extension://abcdef',
  ])('refuses the Origin "%s"', (origin) => {
    expect(checkRequestSource({ host: '127.0.0.1:3000', origin }, ALLOWED_NAMES)).toBe(
      'CROSS_SITE',
    );
  });

  it('checks both headers when both are present', () => {
    const host = '127.0.0.1:3000';
    const local = 'http://127.0.0.1:3000';

    expect(checkRequestSource({ host, origin: local, 'sec-fetch-site': 'cross-site' }, [])).toBe(
      'CROSS_SITE',
    );
    expect(
      checkRequestSource(
        { host, origin: 'http://evil.example', 'sec-fetch-site': 'same-origin' },
        [],
      ),
    ).toBe('CROSS_SITE');
  });
});
