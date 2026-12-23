/**
 * Download a document's file. See `#lib/server/v2/files.js` for why this
 * exists rather than a link straight at the file's `/media/` path.
 */
import { streamDownload } from '#lib/server/v2/files.js';
import { isUuid } from '#lib/v2/projects.js';
import type { RequestHandler } from './$types';

export const GET: RequestHandler = async (event) => {
  // The id is spliced into the API path, and params arrive URL-decoded.
  if (!isUuid(event.params.id)) return new Response('Not found', { status: 404 });
  return streamDownload(event, `/documents/${event.params.id}/download/`);
};
