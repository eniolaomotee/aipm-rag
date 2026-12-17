import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createHttpClient } from './api/httpClient';
import { MOCK_DIGESTS } from './api/mock/digests';
import { createMockClient } from './api/mock/mockClient';
import { parseDigests } from './api/parse';
import { AssistantApiError, type AssistantClient } from './api/types';
import { formatWhen } from './lib/format';
import { DigestsPage } from './pages/DigestsPage';
import { Root } from './Root';
import { clearSession } from './session';

async function open(client: AssistantClient, address = '/') {
  window.history.replaceState(null, '', address);
  render(<Root client={client} />);
  await waitFor(() => expect(screen.queryByText('Checking your sign-in…')).not.toBeInTheDocument());
  return userEvent.setup();
}

const nav = () => screen.getAllByRole('navigation', { name: 'Pages' })[0];
const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

beforeEach(() => clearSession());
afterEach(() => vi.restoreAllMocks());

describe('who is offered the Digests page', () => {
  it('offers it to an admin on a server that keeps digests', async () => {
    const user = await open(createMockClient({ delayMs: 0, role: 'admin' }));

    await user.click(await within(nav()).findByRole('link', { name: 'Digests' }));

    expect(await screen.findByRole('heading', { name: 'Digests' })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/digests');
  });

  it('keeps it from a student: no link, and no page at its address', async () => {
    const client = createMockClient({ delayMs: 0 });
    const list = vi.spyOn(client, 'listDigests');
    await open(client, '/digests');

    expect(within(nav()).queryByRole('link', { name: 'Digests' })).not.toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'There is no page at this address' })).toBeInTheDocument();
    expect(list).not.toHaveBeenCalled();
  });

  it('hides it from an admin when the server has digests switched off, or cannot say', async () => {
    await open(createMockClient({ delayMs: 0, role: 'admin', digests: false }), '/digests');
    await screen.findByRole('link', { name: 'Admin' });
    expect(within(nav()).queryByRole('link', { name: 'Digests' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'There is no page at this address' })).toBeInTheDocument();
  });

  it('hides it when asking fails', async () => {
    const client = createMockClient({ delayMs: 0, role: 'admin' });
    vi.spyOn(client, 'listDigests').mockRejectedValue(new AssistantApiError('storage_unavailable', 'x', 503));
    await open(client);
    await screen.findByRole('link', { name: 'Admin' });
    expect(within(nav()).queryByRole('link', { name: 'Digests' })).not.toBeInTheDocument();
  });
});

describe('the Digests page', () => {
  const standups = MOCK_DIGESTS.filter((digest) => digest.kind === 'standup');

  it('opens the newest stand-up draft, with earlier ones listed by time', async () => {
    const client = createMockClient({ delayMs: 0, role: 'admin' });
    const list = vi.spyOn(client, 'listDigests');
    render(<DigestsPage client={client} />);

    const newest = await screen.findByRole('article', { name: 'Stand-up' });
    expect(list).toHaveBeenCalledWith('standup', expect.anything());
    expect(newest).toHaveTextContent('DRAFT — a person reviews this before it is sent.');
    expect(newest).toHaveTextContent('Stand-up, Thursday 17 December');
    expect(within(newest).getByText(formatWhen(standups[0].created_at))).toBeInTheDocument();

    const earlier = within(screen.getByRole('list', { name: 'Earlier drafts' })).getAllByRole('listitem');
    expect(earlier).toHaveLength(1);
    expect(earlier[0]).toHaveTextContent(formatWhen(standups[1].created_at));
    expect(screen.getByText(/Nothing on this page sends anything/)).toBeInTheDocument();
  });

  it('shows the text exactly as stored: line breaks kept, no markup made, no link made', async () => {
    render(<DigestsPage client={createMockClient({ delayMs: 0, role: 'admin' })} />);

    const newest = await screen.findByRole('article', { name: 'Stand-up' });
    const text = newest.querySelector('pre')!;
    expect(text.textContent).toBe(standups[0].text);
    expect(text.textContent).toContain('<b>bold</b>');
    expect(text.textContent).toContain('\nDone yesterday\n- DEMO-12');
    expect(newest.querySelector('b')).toBeNull();
    expect(within(newest).queryByRole('link')).not.toBeInTheDocument();
    expect(text.children).toHaveLength(0);
  });

  it.each([
    ['Overdue and due soon', 'overdue', 'DEMO-9 Project charter sign-off'],
    ['Weekly summary', 'weekly', 'Week of 7 December'],
    ['This week’s critical tasks', 'critical', 'B Build the prototype'],
  ] as const)('shows the %s drafts when that kind is picked', async (label, kind, words) => {
    const client = createMockClient({ delayMs: 0, role: 'admin' });
    const list = vi.spyOn(client, 'listDigests');
    render(<DigestsPage client={client} />);
    const user = userEvent.setup();
    await screen.findByRole('article', { name: 'Stand-up' });

    await user.click(screen.getByRole('button', { name: label }));

    expect(await screen.findByRole('article', { name: label })).toHaveTextContent(words);
    expect(list).toHaveBeenLastCalledWith(kind, expect.anything());
    expect(screen.getByRole('button', { name: label })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('article', { name: 'Stand-up' })).not.toBeInTheDocument();
  });

  it('says when no job has run yet', async () => {
    render(<DigestsPage client={createMockClient({ delayMs: 0, role: 'admin', digests: 'empty' })} />);

    expect(await screen.findByText('No drafts yet. The jobs run on weekday mornings and Friday afternoon.')).toBeInTheDocument();
    expect(screen.queryByRole('article')).not.toBeInTheDocument();
  });

  it('says so and offers another try when the drafts cannot be loaded', async () => {
    const client = createMockClient({ delayMs: 0, role: 'admin' });
    const list = vi.spyOn(client, 'listDigests').mockRejectedValueOnce(new AssistantApiError('storage_unavailable', 'x', 503));
    render(<DigestsPage client={client} />);
    const user = userEvent.setup();

    expect(await screen.findByRole('alert')).toHaveTextContent('The drafts could not be loaded.');
    await user.click(screen.getByRole('button', { name: 'Try again' }));

    expect(await screen.findByRole('article', { name: 'Stand-up' })).toBeInTheDocument();
    expect(list).toHaveBeenCalledTimes(2);
  });

  it('says digests are off if the server switches them off while the page is open', async () => {
    const client = createMockClient({ delayMs: 0, role: 'admin' });
    vi.spyOn(client, 'listDigests').mockResolvedValue(null);
    render(<DigestsPage client={client} />);

    expect(await screen.findByText('Digests are switched off on this server.')).toBeInTheDocument();
  });

  it('has nothing on it that sends, posts or changes anything', async () => {
    render(<DigestsPage client={createMockClient({ delayMs: 0, role: 'admin' })} />);
    await screen.findByRole('article', { name: 'Stand-up' });

    const buttons = screen.getAllByRole('button').map((button) => button.textContent);
    expect(buttons).toEqual(['Stand-up', 'Overdue and due soon', 'Weekly summary', 'This week’s critical tasks']);
    expect(document.querySelector('form')).toBeNull();
  });
});

describe('the pieces underneath', () => {
  it('refuses a student and an unknown kind in the mock, as the server does', async () => {
    await expect(createMockClient({ delayMs: 0 }).listDigests()).rejects.toMatchObject({ code: 'forbidden', status: 403 });
    await expect(
      createMockClient({ delayMs: 0, role: 'admin' }).listDigests('monthly' as never),
    ).rejects.toMatchObject({ code: 'invalid_request', status: 422 });
    expect(await createMockClient({ delayMs: 0, digests: false }).listDigests()).toBeNull();
  });

  it('lists newest first across kinds, and one kind when asked', async () => {
    const client = createMockClient({ delayMs: 0, role: 'admin' });
    const all = (await client.listDigests())!;
    expect(all.map((digest) => digest.created_at)).toEqual([...all.map((digest) => digest.created_at)].sort().reverse());
    expect(new Set(all.map((digest) => digest.kind))).toEqual(new Set(['standup', 'overdue', 'weekly', 'critical']));
    expect((await client.listDigests('weekly'))!.every((digest) => digest.kind === 'weekly')).toBe(true);
  });

  it('reads a list from the server and refuses one it cannot use', () => {
    const digest = { id: 'd1', kind: 'standup', text: 'DRAFT — a person reviews this before it is sent.\nx', created_at: '2026-12-17T09:00:04Z' };
    expect(parseDigests({ digests: [digest] })).toEqual([digest]);
    expect(() => parseDigests({ digests: [{ ...digest, kind: 'monthly' }] })).toThrow(AssistantApiError);
    expect(() => parseDigests({ digests: [{ ...digest, text: 5 }] })).toThrow(AssistantApiError);
    expect(() => parseDigests({})).toThrow(AssistantApiError);
  });

  it('asks GET /admin/digests, with the kind when one is named, and treats 404 as off', async () => {
    const digest = { id: 'd1', kind: 'weekly', text: 'DRAFT — a person reviews this before it is sent.', created_at: '2026-12-11T16:00:07Z' };
    const calls: string[] = [];
    let status = 200;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = new URL(String(input));
      calls.push(`${init?.method ?? 'GET'} ${url.pathname}${url.search}`);
      if (status === 404) return json(404, { error: { code: 'not_found', message: 'x' } });
      if (status === 403) return json(403, { error: { code: 'forbidden', message: 'x' } });
      return json(200, { digests: [digest] });
    });
    const client = createHttpClient({ baseUrl: 'http://api.test' });

    expect(await client.listDigests()).toEqual([digest]);
    expect(await client.listDigests('weekly')).toEqual([digest]);
    status = 404;
    expect(await client.listDigests()).toBeNull();
    status = 403;
    await expect(client.listDigests()).rejects.toMatchObject({ code: 'forbidden', status: 403 });

    expect(calls).toEqual(['GET /admin/digests', 'GET /admin/digests?kind=weekly', 'GET /admin/digests', 'GET /admin/digests']);
    expect(calls.some((call) => call.startsWith('POST'))).toBe(false);
  });
});
