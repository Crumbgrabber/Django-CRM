/**
 * Both download routes splice the URL id into an API path fetched with the
 * caller's token, so anything but a UUID must be refused before that fetch.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';

vi.mock('$app/env/public', () => ({ PUBLIC_DJANGO_API_URL: 'http://api.test' }));

const documents = await import('../../../routes/api/documents/[id]/download/+server.js');
const attachments = await import('../../../routes/api/attachments/[id]/download/+server.js');

const ID = '11111111-2222-3333-4444-555555555555';

type Handler = (event: any) => ReturnType<typeof documents.GET>;

function call(get: Handler, id: string) {
  return get({
    params: { id },
    cookies: { get: () => 'tok' },
    request: new Request('http://x/')
  });
}

describe.each([
  ['documents', documents.GET as Handler],
  ['attachments', attachments.GET as Handler]
])('GET /api/%s/[id]/download', (kind, get) => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('fetches the file for a UUID', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('bytes'));
    const res = await call(get, ID);
    expect(res.status).toBe(200);
    expect(fetchSpy.mock.calls[0][0]).toBe(`http://api.test/api/${kind}/${ID}/download/`);
  });

  it.each(['../org/api-key/?', `${ID}/../../org/api-key`, `${ID}?x=1`, '1', ''])(
    'refuses %j without calling the API',
    async (id) => {
      const fetchSpy = vi.spyOn(globalThis, 'fetch');
      const res = await call(get, id);
      expect(res.status).toBe(404);
      expect(fetchSpy).not.toHaveBeenCalled();
    }
  );
});
